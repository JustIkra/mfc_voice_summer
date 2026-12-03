from __future__ import annotations

import math
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

ASR_MODEL = "v3_e2e_rnnt"
EMOTION_MODEL = "emo"
SAMPLE_RATE = 16_000
CHUNK_SIZE = 24 * SAMPLE_RATE


def transcribe_segments(
    audio: Any,
    speech_spans: list[dict[str, int]],
    decode: Callable[[Any], Any],
) -> list[dict[str, Any]]:
    segments = []
    for span in speech_spans:
        for start in range(span["start"], span["end"], CHUNK_SIZE):
            end = min(start + CHUNK_SIZE, span["end"])
            result = decode(audio[start:end])
            text = result.text.strip()
            if not text:
                continue
            offset = start / SAMPLE_RATE
            stop = end / SAMPLE_RATE
            if stop <= offset:
                continue
            min_span = min(0.02, stop - offset)
            words = []
            for word in result.words or []:
                if not str(word.text).strip():
                    continue
                w_start = max(offset, min(stop, offset + word.start))
                w_end = max(w_start, min(stop, offset + word.end))
                if w_start >= stop:
                    w_start = max(offset, stop - min_span)
                if w_end <= w_start:
                    w_end = min(stop, w_start + min_span)
                words.append({"start": w_start, "end": w_end, "word": word.text})
            covers_text = bool(words) and (
                " ".join(str(w["word"]).strip() for w in words).split() == text.split()
            )
            seg_start = words[0]["start"] if covers_text else offset
            seg_end = max(seg_start, words[-1]["end"]) if covers_text else stop
            segments.append(
                {
                    "start": seg_start,
                    "end": seg_end,
                    "text": text,
                    "words": words,
                }
            )
    return segments


def _read_prepared_mono(path: str):
    import soundfile as sf
    import torch

    pcm, rate = sf.read(path, dtype="float32")
    if pcm.ndim != 1 or rate != SAMPLE_RATE:
        raise ValueError("GigaAM expects prepared 16 kHz mono audio")
    return torch.from_numpy(pcm)


class GigaAMBackend:
    def __init__(self, model: str, device: str, weights: Path) -> None:
        import gigaam
        import gigaam.model

        required = [weights / f"{model}.ckpt"]
        if model == ASR_MODEL:
            required.append(weights / f"{model}_tokenizer.model")
        for path in required:
            if not path.is_file():
                raise FileNotFoundError(path)

        # GigaAM's file API normally decodes with ffmpeg. The tested runtime feeds
        # prepared PCM through libsndfile, which is already installed in this image.
        gigaam.model.load_audio = _read_prepared_mono
        self.model = gigaam.load_model(
            model, device=device, use_flash=False, download_root=str(weights)
        )

    @staticmethod
    def read_audio(path: Path):
        import soundfile as sf
        from scipy.signal import resample_poly

        audio, rate = sf.read(path, dtype="float32")
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        if rate != SAMPLE_RATE:
            divisor = math.gcd(rate, SAMPLE_RATE)
            audio = resample_poly(audio, SAMPLE_RATE // divisor, rate // divisor)
        return audio

    def transcribe(self, path: Path) -> list[dict[str, Any]]:
        import soundfile as sf
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        audio = self.read_audio(path)
        if not audio.size:
            return []
        spans = get_speech_timestamps(audio, VadOptions(max_speech_duration_s=22))
        with TemporaryDirectory() as directory:
            clip = str(Path(directory) / "clip.wav")

            def decode(samples):
                sf.write(clip, samples, SAMPLE_RATE)
                return self.model.transcribe(clip, word_timestamps=True)

            return transcribe_segments(audio, spans, decode)

    def emotion(self, path: Path, spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
        import soundfile as sf
        import torch

        audio = self.read_audio(path)
        result = []
        with TemporaryDirectory() as directory, torch.inference_mode():
            clip = str(Path(directory) / "clip.wav")
            for span in spans:
                start = float(span["start"])
                end = float(span["end"])
                samples = audio[max(0, int(start * SAMPLE_RATE)) : max(0, int(end * SAMPLE_RATE))]
                if len(samples) < SAMPLE_RATE // 4:
                    continue
                sf.write(clip, samples, SAMPLE_RATE)
                distribution = self.model.get_probs(clip)
                label, score = max(distribution.items(), key=lambda item: item[1])
                result.append(
                    {
                        "start": start,
                        "end": end,
                        "speaker": str(span["speaker"]),
                        "label": label,
                        "score": score,
                        "distribution": distribution,
                    }
                )
        return result
