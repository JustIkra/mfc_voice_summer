from __future__ import annotations

from pathlib import Path

import yaml

COMPOSE = Path("compose.yaml").read_text(encoding="utf-8")
SERVICES = yaml.safe_load(COMPOSE)["services"]


def test_single_compose_file() -> None:
    files = {
        path.name
        for pattern in ("compose*.y*ml", "docker-compose*.y*ml")
        for path in Path(".").glob(pattern)
    }
    assert files == {"compose.yaml"}


def test_queue_worker_connects_to_broker() -> None:
    worker = SERVICES["worker"]
    assert worker["command"] == "python -m call_analytics.worker_app"
    assert worker["environment"]["VOICE_RABBITMQ_URL"].endswith("@rabbitmq/")
    assert worker["depends_on"]["rabbitmq"]["condition"] == "service_healthy"


def test_voice_models_use_existing_offline_images() -> None:
    for model in ("asr", "diarization", "emotion"):
        service = SERVICES[f"{model}-api"]
        assert service["image"].startswith("${VOICE_" + model.upper() + "_IMAGE:?")
        assert service["pull_policy"] == "never"
        assert service["environment"]["HF_HUB_OFFLINE"] == "1"


def test_report_model_healthcheck_uses_local_server() -> None:
    healthcheck = SERVICES["inkling-api"]["healthcheck"]["test"]
    assert healthcheck[:3] == ["CMD", "python3", "-c"]
    assert "http://127.0.0.1:8080/health" in healthcheck[3]


def test_runtime_mounts_recording_archive_with_least_privilege() -> None:
    for name in ("web", "worker", "grandstream-sync", "audio-backfill"):
        service = SERVICES[name]
        volumes = {volume["target"]: volume for volume in service["volumes"]}
        assert volumes["/data/db"]["source"] == "./.data"
        if name != "web":
            assert volumes["/data/staging"]["source"] == "./.staging"
        archive = volumes["/data/recordings"]
        assert archive["source"] == "/var/recordings-voice-summer"
        assert archive.get("read_only", False) is (name in {"web", "worker"})
        assert service["environment"]["VOICE_ARCHIVE_DIR"] == archive["target"]

    for obsolete in ("/media/audio", "VOICE_UPLOADS_DIR", "uploads", ".reports"):
        assert obsolete not in COMPOSE


def test_grandstream_sync_is_disabled_by_default() -> None:
    service = SERVICES["grandstream-sync"]
    assert service["command"] == "python -m call_analytics.sync_app"
    assert service["environment"]["VOICE_DB_PATH"] == "/data/db/call-analytics.sqlite3"
    assert service["environment"]["VOICE_SYNC_ENABLED"] == "${VOICE_SYNC_ENABLED:-no}"
    assert service["environment"]["VOICE_SYNC_RUN_ON_START"] == "${VOICE_SYNC_RUN_ON_START:-no}"
    assert service["environment"]["VOICE_GRANDSTREAM_QUEUE"] == "${VOICE_GRANDSTREAM_QUEUE:-6500}"


def test_compose_starts_final_backfill_after_processing_queue() -> None:
    service = SERVICES["audio-backfill"]
    assert service["command"] == "python -m call_analytics.backfill_after_queue_app"
    assert service["restart"] == "unless-stopped"
    assert service["environment"]["VOICE_BACKFILL_LIMIT"] == "${VOICE_BACKFILL_LIMIT:-10000}"
    assert service["environment"]["VOICE_BACKFILL_POLL_SECONDS"] == (
        "${VOICE_BACKFILL_POLL_SECONDS:-60}"
    )


def test_web_image_installs_ffmpeg_and_internal_ca() -> None:
    dockerfile = Path("docker/web/Dockerfile").read_text(encoding="utf-8")

    assert "ffmpeg" in dockerfile
    assert "ca-certificates" in dockerfile
    assert "mfcRootCA.crt" in dockerfile
    assert "update-ca-certificates" in dockerfile


def _parse_mib(value: str) -> float:
    normalized = value.strip().lower()
    if normalized.endswith("g"):
        return float(normalized[:-1]) * 1024.0
    if normalized.endswith("m"):
        return float(normalized[:-1])
    raise AssertionError(f"unexpected memory unit: {value!r}")


def test_steady_state_resource_limits_fit_62gib_host_and_bound_speech_threads() -> None:
    bounded_services = (
        "asr-api",
        "diarization-api",
        "emotion-api",
        "inkling-api",
        "worker",
        "web",
        "grandstream-sync",
        "audio-backfill",
        "auth-api",
        "proxy",
    )
    total_limit_mib = 0.0
    for name in bounded_services:
        service = SERVICES[name]
        assert float(service["cpus"]) > 0
        assert int(service["pids_limit"]) >= 64
        limit_mib = _parse_mib(str(service["mem_limit"]))
        reservation_mib = _parse_mib(str(service["mem_reservation"]))
        assert 0 < reservation_mib <= limit_mib
        total_limit_mib += limit_mib

    assert total_limit_mib <= 55 * 1024

    for model in ("asr-api", "diarization-api", "emotion-api"):
        env = SERVICES[model]["environment"]
        assert env["OMP_NUM_THREADS"] == "2"
        assert env["TORCH_NUM_THREADS"] == "2"
        assert "expandable_segments:True" in env["PYTORCH_CUDA_ALLOC_CONF"]
