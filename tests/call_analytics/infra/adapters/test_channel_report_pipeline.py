import json
import tempfile
import threading
import unittest
import wave
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path

from call_analytics.bootstrap import AppSettings, build_worker_application
from call_analytics.infra.adapters.local_dir.artifact_store import LocalArtifactStore
from domain import (
    CallProcessingJob,
    CallRecording,
    ChannelLayout,
    DiarizedTranscript,
    JobStatus,
    RecordingId,
)


class ChannelReportPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def run_call(self, samples):
        requests = []

        class ModelApi(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, body))
                if self.path == "/transcribe":
                    with wave.open(body["path"]) as audio:
                        assert audio.getnchannels() == 1
                        sample = int.from_bytes(audio.readframes(1), "little")
                    segments = [{"start": 0, "end": 0.1, "text": f"Реплика {sample}"}]
                    result = {"segments": segments if sample else []}
                elif self.path == "/diarize":
                    result = {"segments": [{"start": 0, "end": 0.1, "speaker": "SPEAKER_00"}]}
                elif self.path == "/emotion":
                    result = {"segments": []}
                else:
                    # Deliberately return the opposite mapping, even on the channel path.
                    result = {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {
                                            "summary": "Консультация",
                                            "client_speaker": "SPEAKER_00",
                                            "operator_speaker": "SPEAKER_01",
                                        }
                                    )
                                }
                            }
                        ]
                    }
                payload = json.dumps(result).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        server = ThreadingHTTPServer(("127.0.0.1", 0), ModelApi)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = build_worker_application(
                AppSettings(
                    db_path=root / "calls.db",
                    staging_dir=root,
                    container_staging_dir=tmp,
                    asr_url=url,
                    emotion_url=url,
                    diarization_url=url,
                    inkling_base_url=url + "/inkling",
                )
            )
            audio = BytesIO()
            with wave.open(audio, "wb") as output:
                output.setparams((len(samples), 2, 16000, 0, "NONE", ""))
                output.writeframes(b"".join(s.to_bytes(2, "little") for s in samples) * 1600)
            rid = RecordingId("test")
            prepared = await app.recording_workspace.prepare(rid, [audio.getvalue()])
            layout = ChannelLayout.STEREO if len(samples) == 2 else ChannelLayout.MONO
            self.assertEqual(prepared.layout, layout)
            now = datetime.now(UTC)
            call = CallRecording(rid, now, prepared.duration, layout)
            job = CallProcessingJob.create(rid.value, rid, now)
            await app.calls.register(call, job)
            completed = await app.pipeline.process(rid)
            self.assertEqual(completed.status, JobStatus.DONE, completed)
            report = await app.final_reports.load_payload(rid)
        return report["transcript"]["segments"], requests

    async def test_overlapping_stereo_uses_channels_and_inkling_j(self):
        segments, requests = await self.run_call([1, 2])
        self.assertEqual(
            [(s["text"], s["speaker"]) for s in segments],
            [("Реплика 1", "operator"), ("Реплика 2", "client")],
        )
        self.assertNotIn("/diarize", [path for path, _ in requests])
        path, body = requests[-1]
        self.assertEqual(path, "/inkling/chat/completions")
        self.assertNotIn("не гарантированная запись", body["messages"][0]["content"])
        self.assertNotIn("speaker_attribution_uncertain", body["messages"][1]["content"])
        self.assertEqual(body["chat_template_kwargs"], {"reasoning_effort": "low"})
        self.assertEqual((body["temperature"], body["top_p"], body["top_k"]), (1, 0.95, 20))
        schema = body["response_format"]["json_schema"]["schema"]
        for field in ("operator_speaker", "client_speaker"):
            self.assertNotIn(field, schema["properties"])
            self.assertNotIn(field, schema["required"])

    async def test_silent_first_channel_does_not_turn_client_into_operator(self):
        segments, _ = await self.run_call([0, 2])
        self.assertEqual([s["speaker"] for s in segments], ["client"])

    async def test_mono_uses_inkling_j_and_legacy_roles(self):
        segments, requests = await self.run_call([1])
        self.assertEqual([s["speaker"] for s in segments], ["client"])
        self.assertIn("/diarize", [path for path, _ in requests])
        path, body = requests[-1]
        self.assertEqual(path, "/inkling/chat/completions")
        self.assertEqual(body["model"], "inkling")
        self.assertEqual(body["chat_template_kwargs"], {"reasoning_effort": "low"})
        self.assertEqual((body["temperature"], body["top_p"], body["top_k"]), (1, 0.95, 20))
        schema = body["response_format"]["json_schema"]["schema"]
        self.assertIn("operator_speaker", schema["required"])
        self.assertIn("client_speaker", schema["required"])

    async def test_stored_channel_origin_survives_reload_and_defaults_to_legacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = LocalArtifactStore(root)
            rid = RecordingId("stored")
            await store.save_diarization(DiarizedTranscript(rid, (), roles_from_channels=True))
            self.assertTrue((await store.load_diarization(rid)).roles_from_channels)
            (path,) = root.rglob("*.diarization.json")
            payload = json.loads(path.read_text())
            del payload["roles_from_channels"]
            path.write_text(json.dumps(payload))
            self.assertFalse((await store.load_diarization(rid)).roles_from_channels)
