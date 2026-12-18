from __future__ import annotations

from datetime import time
from pathlib import Path

from call_analytics.bootstrap import ApplicationFactory, AppSettings, build_application
from call_analytics.infra.adapters.archive import FilesystemRecordingArchive
from call_analytics.infra.adapters.queue import RabbitMQProcessingQueue
from call_analytics.infra.adapters.sqlite import (
    SqliteCallRepository,
    SqliteDashboardRepository,
    SqliteFinalReportRepository,
    SqliteSyncRunRepository,
)
from call_analytics.infra.adapters.transient import FilesystemRecordingWorkspace
from call_analytics.infra.inkling_guard import InklingContextGuard
from call_analytics.service import (
    CallProcessingService,
    DashboardService,
    GrandstreamSyncService,
    ProcessingWorker,
    RecoveringRecordingSource,
)


def test_build_application_wires_sqlite_workspace_worker_and_sync(tmp_path: Path) -> None:
    settings = AppSettings(
        db_path=tmp_path / "data" / "calls.sqlite3",
        staging_dir=tmp_path / "staging",
        archive_dir=tmp_path / "archive",
        asr_url="http://asr:8100",
        diarization_url="http://diarization:8100",
        emotion_url="http://emotion:8100",
        inkling_base_url="http://inkling-api:8080/v1",
        inkling_model="inkling",
        container_staging_dir="/data/staging",
        rabbitmq_url="amqp://guest:guest@rabbitmq/",
        grandstream_url="https://ucm.example/api",
        grandstream_user="api-user",
        grandstream_password="secret",
        grandstream_queue="6500",
        grandstream_queue_name="Call_center",
        grandstream_ca_file=tmp_path / "ca.crt",
    )

    app = build_application(settings)

    assert isinstance(app.pipeline, CallProcessingService)
    assert isinstance(app.worker, ProcessingWorker)
    assert isinstance(app.sync, GrandstreamSyncService)
    assert isinstance(app.dashboard, DashboardService)
    assert isinstance(app.source, RecoveringRecordingSource)
    assert isinstance(app.artifacts, FilesystemRecordingWorkspace)
    assert isinstance(app.jobs, SqliteCallRepository)
    assert isinstance(app.calls, SqliteCallRepository)
    assert isinstance(app.final_reports, SqliteFinalReportRepository)
    assert isinstance(app.dashboard_repository, SqliteDashboardRepository)
    assert isinstance(app.sync_runs, SqliteSyncRunRepository)
    assert isinstance(app.queue, RabbitMQProcessingQueue)
    assert isinstance(app.recording_archive, FilesystemRecordingArchive)
    assert settings.db_path.is_file()


def test_settings_from_env_reads_grandstream_and_sqlite(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("VOICE_DB_PATH", str(tmp_path / "calls.sqlite3"))
    monkeypatch.setenv("VOICE_STAGING_DIR", str(tmp_path / "stage"))
    monkeypatch.setenv("VOICE_ARCHIVE_DIR", str(tmp_path / "archive"))
    monkeypatch.setenv("VOICE_ARCHIVE_BITRATE", "32k")
    monkeypatch.setenv("VOICE_ARCHIVE_RESERVE_BYTES", "4096")
    monkeypatch.setenv("VOICE_GRANDSTREAM_URL", "https://ucm.example/api")
    monkeypatch.setenv("VOICE_GRANDSTREAM_USER", "api-user")
    monkeypatch.setenv("VOICE_GRANDSTREAM_PASSWORD", "secret")
    monkeypatch.setenv("VOICE_GRANDSTREAM_QUEUE", "6500")
    monkeypatch.setenv("VOICE_SYNC_TIME", "02:00")
    monkeypatch.setenv("VOICE_SYNC_BATCH_LIMIT", "750")
    monkeypatch.setenv("VOICE_SYNC_ENABLED", "yes")

    settings = AppSettings.from_env()

    assert settings.db_path == tmp_path / "calls.sqlite3"
    assert settings.staging_dir == tmp_path / "stage"
    assert settings.archive_dir == tmp_path / "archive"
    assert settings.archive_bitrate == "32k"
    assert settings.archive_reserve_bytes == 4096
    assert settings.grandstream_url == "https://ucm.example/api"
    assert settings.grandstream_user == "api-user"
    assert settings.grandstream_password == "secret"
    assert settings.grandstream_queue == "6500"
    assert settings.sync_time == time(2, 0)
    assert settings.sync_batch_limit == 750
    assert settings.sync_enabled is True


def test_settings_default_sync_batch_limit_is_3000(monkeypatch) -> None:
    monkeypatch.delenv("VOICE_SYNC_BATCH_LIMIT", raising=False)

    settings = AppSettings.from_env()

    assert settings.sync_batch_limit == 3000


def test_worker_factory_shares_single_inkling_guard_between_stereo_and_mono(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("VOICE_INKLING_SLOTS", "4")
    monkeypatch.setenv("VOICE_INKLING_KV_POOL_TOKENS", "131072")
    monkeypatch.setenv("VOICE_INKLING_SLOT_CONTEXT_TOKENS", "81920")
    monkeypatch.setenv("VOICE_WORKER_REPORT_BATCH_SIZE", "2")
    base = AppSettings.from_env()
    settings = AppSettings(
        db_path=tmp_path / "data" / "calls.sqlite3",
        staging_dir=tmp_path / "staging",
        archive_dir=tmp_path / "archive",
        inkling_slots=base.inkling_slots,
        inkling_kv_pool_tokens=base.inkling_kv_pool_tokens,
        inkling_slot_context_tokens=base.inkling_slot_context_tokens,
        worker_report_batch_size=base.worker_report_batch_size,
    )

    factory = ApplicationFactory(settings)
    worker_app = factory.worker()

    assert isinstance(factory.inkling_guard, InklingContextGuard)
    assert worker_app.worker.report_batch_size == 2
    mono_gen = worker_app.pipeline._report_generator
    stereo_ports = worker_app.pipeline._stereo
    assert stereo_ports is not None
    stereo_gen = stereo_ports.report_generator
    assert getattr(mono_gen, "_post_json", None) is factory.inkling_guard
    assert getattr(stereo_gen, "_post_json", None) is factory.inkling_guard
