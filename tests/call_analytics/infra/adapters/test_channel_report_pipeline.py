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
    async def run_call(self, samples, *, invalid_tone=False, http_400_tone=False):
        requests = []
        requests_lock = threading.Lock()

        class ModelApi(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send_json(self, result, status=200):
                payload = json.dumps(result).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                if self.path == "/inkling/props":
                    self._send_json(
                        {
                            "total_slots": 4,
                            "default_generation_settings": {"n_ctx": 81920},
                        }
                    )
                elif self.path == "/inkling/slots":
                    self._send_json([{"id": idx, "n_ctx": 81920} for idx in range(4)])
                elif self.path == "/inkling/health":
                    self._send_json({"status": "ok"})
                else:
                    self._send_json({"error": "not found"}, status=404)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                with requests_lock:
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
                elif self.path == "/inkling/apply-template":
                    rendered = "\n".join(str(m.get("content", "")) for m in body["messages"])
                    result = {"prompt": rendered}
                elif self.path == "/inkling/tokenize":
                    text = str(body.get("content", ""))
                    result = {"tokens": [1] * max(1, len(text.encode("utf-8")) // 4)}
                else:
                    facts = {
                        "caller_name": {"value": "unknown", "confidence": 0.0},
                        "question_resolved": {
                            "value": "partial",
                            "confidence": 0.9,
                            "evidence": [{"source_id": "Р01", "fact": "Дано разъяснение."}],
                        },
                        "summary": "Консультация без записи.",
                    }
                    tone = {
                        "emotional_assessment": {
                            "value": "negative",
                            "confidence": 0.85,
                            "overall": "Адресная претензия.",
                            "evidence": [
                                {
                                    "source_id": "Р01",
                                    "fact": "Упрёк.",
                                }
                            ],
                        }
                    }
                    tone_src = "Р02" if len(samples) == 2 and samples[0] else "Р01"
                    tone["emotional_assessment"]["evidence"][0]["source_id"] = tone_src
                    name = body["response_format"]["json_schema"]["name"]
                    if name == "call_summary":
                        content = {key: facts[key] for key in ("caller_name", "summary")}
                    elif name == "call_roles_summary":
                        content = {
                            "caller_name": facts["caller_name"],
                            "summary": "Консультация без записи.",
                            "client_speaker": "SPEAKER_00",
                            "operator_speaker": "unknown",
                        }
                    elif name == "question_resolution":
                        content = {"question_resolved": facts["question_resolved"]}
                    elif name == "dialogue_background":
                        if http_400_tone:
                            self._send_json({"error": {"message": "bad schema"}}, status=400)
                            return
                        if invalid_tone:
                            tone["emotional_assessment"]["overall"] = " "
                        content = tone
                    else:
                        raise AssertionError(f"unexpected schema name: {name}")
                    result = {
                        "choices": [
                            {"message": {"content": json.dumps(content)}, "finish_reason": "stop"}
                        ]
                    }
                self._send_json(result)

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
            report = await app.final_reports.load_payload(rid)
        return completed, report, requests

    async def test_stereo_split_publishes_one_final_report(self):
        completed, report, requests = await self.run_call([1, 2])
        self.assertEqual(completed.status, JobStatus.DONE, completed)
        names = [
            body["response_format"]["json_schema"]["name"]
            for path, body in requests
            if path == "/inkling/chat/completions"
        ]
        self.assertCountEqual(names, ["call_summary", "question_resolution", "dialogue_background"])
        self.assertNotIn("/diarize", [path for path, _ in requests])
        self.assertEqual(report["schema_version"], 2)
        segments = report["transcript"]["segments"]
        self.assertEqual(
            [(s["text"], s["speaker"]) for s in segments],
            [("Реплика 1", "operator"), ("Реплика 2", "client")],
        )
        analysis = report["analysis"]
        self.assertEqual(analysis["summary"], "Консультация без записи.")
        self.assertEqual(analysis["question_resolved"]["value"], "partial")
        self.assertEqual(
            analysis["question_resolved"]["evidence"], ["[00:00-00:00] Оператор: Дано разъяснение."]
        )
        self.assertEqual(analysis["emotional_assessment"]["value"], "negative")
        self.assertEqual(
            analysis["emotional_assessment"]["evidence"], ["[00:00-00:00] Клиент: Упрёк."]
        )

    async def test_invalid_tone_degrades_branch_and_marks_needs_review(self):
        completed, report, requests = await self.run_call([1, 2], invalid_tone=True)
        self.assertEqual(completed.status, JobStatus.DONE, completed)
        self.assertIsNotNone(report)
        names = [
            body["response_format"]["json_schema"]["name"]
            for path, body in requests
            if path == "/inkling/chat/completions"
        ]
        self.assertEqual(names.count("call_summary"), 1)
        self.assertEqual(names.count("question_resolution"), 1)
        self.assertEqual(names.count("dialogue_background"), 3)
        analysis = report["analysis"]
        self.assertTrue(analysis["needs_review"])
        self.assertEqual(analysis["summary"], "Консультация без записи.")
        self.assertEqual(analysis["question_resolved"]["value"], "partial")
        self.assertEqual(analysis["emotional_assessment"]["value"], "unknown")

    async def test_http_400_tone_error_does_not_finalize_stereo_job(self):
        completed, report, _ = await self.run_call([1, 2], http_400_tone=True)
        self.assertEqual(completed.status, JobStatus.FAILED, completed)
        self.assertIsNone(report)

    async def test_silent_first_channel_does_not_turn_client_into_operator(self):
        completed, report, _ = await self.run_call([0, 2])
        self.assertEqual(completed.status, JobStatus.DONE, completed)
        self.assertEqual([s["speaker"] for s in report["transcript"]["segments"]], ["client"])

    async def test_mono_uses_split_inkling_contract_with_guard(self):
        completed, report, requests = await self.run_call([1])
        self.assertEqual(completed.status, JobStatus.DONE, completed)
        self.assertEqual([s["speaker"] for s in report["transcript"]["segments"]], ["client"])
        self.assertIn("/diarize", [path for path, _ in requests])
        completions = [body for path, body in requests if path == "/inkling/chat/completions"]
        names = [body["response_format"]["json_schema"]["name"] for body in completions]
        self.assertEqual(names[0], "call_roles_summary")
        self.assertCountEqual(names[1:], ["question_resolution", "dialogue_background"])
        first = completions[0]
        self.assertEqual(first["model"], "inkling")
        self.assertEqual(first["chat_template_kwargs"], {"reasoning_effort": "medium"})
        self.assertIs(first["cache_prompt"], True)
        self.assertEqual((first["temperature"], first["top_p"], first["top_k"]), (1, 0.95, 20))
        schema = first["response_format"]["json_schema"]["schema"]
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
