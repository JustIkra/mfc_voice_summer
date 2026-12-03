import builtins
import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

API = Path(__file__).resolve().parents[1] / "docker" / "voice-model-api"


def test_gigaam_segments_trim_bounds_to_words_and_limit_chunk_duration(monkeypatch):
    monkeypatch.syspath_prepend(str(API))
    from gigaam_backend import transcribe_segments

    lengths = []

    def decode(samples):
        lengths.append(len(samples))
        return SimpleNamespace(
            text=" талон ",
            words=[SimpleNamespace(text="талон", start=0.1, end=0.25)],
        )

    segments = transcribe_segments(
        range(27 * 16000), [{"start": 2 * 16000, "end": 27 * 16000}], decode
    )
    assert lengths == [24 * 16000, 16000]
    assert [(item["start"], item["end"]) for item in segments] == [(2.1, 2.25), (26.1, 26.25)]
    assert [item["text"] for item in segments] == ["талон", "талон"]
    assert segments[1]["words"] == [{"start": 26.1, "end": 26.25, "word": "талон"}]


def test_gigaam_segments_fall_back_to_chunk_bounds_when_words_empty(monkeypatch):
    monkeypatch.syspath_prepend(str(API))
    from gigaam_backend import transcribe_segments

    def decode(_samples):
        return SimpleNamespace(text=" алло ", words=[])

    segments = transcribe_segments(
        range(5 * 16000), [{"start": 1 * 16000, "end": 3 * 16000}], decode
    )
    assert [(item["start"], item["end"]) for item in segments] == [(1.0, 3.0)]
    assert segments[0]["words"] == []


def test_gigaam_segments_keep_chunk_bounds_when_word_alignment_is_partial(monkeypatch):
    monkeypatch.syspath_prepend(str(API))
    from gigaam_backend import transcribe_segments

    def decode(_samples):
        return SimpleNamespace(
            text="П-5 ваш талон",
            words=[SimpleNamespace(text="талон", start=1.2, end=1.6)],
        )

    segments = transcribe_segments(
        range(4 * 16000), [{"start": 1 * 16000, "end": 3 * 16000}], decode
    )
    assert [(item["start"], item["end"]) for item in segments] == [(1.0, 3.0)]
    assert segments[0]["text"] == "П-5 ваш талон"


def test_gigaam_segments_preserve_zero_width_and_clamped_words_and_skip_blank_tokens(
    monkeypatch,
):
    monkeypatch.syspath_prepend(str(API))
    from gigaam_backend import transcribe_segments

    responses = iter(
        [
            SimpleNamespace(
                text="Да",
                words=[
                    SimpleNamespace(text="   ", start=0.1, end=0.2),
                    SimpleNamespace(text="Да", start=0.4, end=0.4),
                ],
            ),
            SimpleNamespace(
                text="Алло",
                words=[SimpleNamespace(text="Алло", start=2.0, end=2.05)],
            ),
        ]
    )

    segments = transcribe_segments(
        range(5 * 16000),
        [
            {"start": 0, "end": 2 * 16000},
            {"start": 2 * 16000, "end": 4 * 16000},
        ],
        lambda _samples: next(responses),
    )
    assert len(segments) == 2
    assert segments[0]["start"] == pytest.approx(0.4)
    assert segments[0]["end"] == pytest.approx(0.42)
    assert segments[0]["words"] == [
        {"start": pytest.approx(0.4), "end": pytest.approx(0.42), "word": "Да"}
    ]
    assert segments[1]["start"] == pytest.approx(3.98)
    assert segments[1]["end"] == pytest.approx(4.0)
    assert segments[1]["words"] == [
        {"start": pytest.approx(3.98), "end": pytest.approx(4.0), "word": "Алло"}
    ]


def test_voice_model_api_app_does_not_import_pyannote_for_asr_service(monkeypatch):
    monkeypatch.syspath_prepend(str(API))
    monkeypatch.setenv("MODEL_SERVICE", "asr")
    monkeypatch.setenv("ASR_MODEL", "large-v3-turbo")
    monkeypatch.setenv("MODEL_DEVICE", "cpu")

    for mod_name, attrs in {
        "librosa": {"resample": lambda x, **_k: x},
        "numpy": {"ndarray": object, "float32": float},
        "soundfile": {"read": lambda *_a, **_k: ([], 16000)},
        "torch": {
            "cuda": SimpleNamespace(
                is_available=lambda: False,
                device_count=lambda: 0,
                empty_cache=lambda: None,
                ipc_collect=lambda: None,
            ),
            "inference_mode": lambda: SimpleNamespace(
                __enter__=lambda s: None, __exit__=lambda *a: None
            ),
            "from_numpy": lambda x: x,
            "device": lambda x: x,
            "softmax": lambda x, dim=-1: x,
        },
        "faster_whisper": {"WhisperModel": object},
        "transformers": {
            "AutoFeatureExtractor": object,
            "AutoModelForAudioClassification": object,
        },
    }.items():
        if mod_name not in sys.modules:
            fake = ModuleType(mod_name)
            for k, v in attrs.items():
                setattr(fake, k, v)
            monkeypatch.setitem(sys.modules, mod_name, fake)

    real_import = builtins.__import__

    def forbid_pyannote(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "pyannote" or name.startswith("pyannote."):
            raise AssertionError("pyannote must not be imported when loading ASR/Emotion service")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", forbid_pyannote)
    spec = importlib.util.spec_from_file_location("voice_model_api_app_check", API / "app.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.SERVICE == "asr"
