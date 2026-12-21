from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from functools import cached_property
from pathlib import Path

from auth.gateway import AuthVerifier, HttpAuthGateway
from call_analytics.infra.adapters.archive import FilesystemRecordingArchive
from call_analytics.infra.adapters.grandstream import GrandstreamClient
from call_analytics.infra.adapters.model_api import (
    InklingReportGenerator,
    MountedDirectoryAudioStager,
    VoiceModelDiarizer,
    VoiceModelEmotionRecognizer,
    VoiceModelTranscriber,
)
from call_analytics.infra.adapters.model_api.stereo import (
    StereoEmotionRecognizer,
    StereoSpeakerDiarizer,
    StereoTranscriber,
)
from call_analytics.infra.adapters.model_api.stereo_report import (
    StereoInklingReportGenerator,
)
from call_analytics.infra.adapters.queue import RabbitMQProcessingQueue
from call_analytics.infra.adapters.reporting import ReportLabReportRenderer
from call_analytics.infra.adapters.sqlite import (
    SqliteCallRepository,
    SqliteDashboardRepository,
    SqliteDatabase,
    SqliteFinalReportRepository,
    SqliteSyncRunRepository,
)
from call_analytics.infra.adapters.transient import FilesystemRecordingWorkspace
from call_analytics.infra.http import http_post_json
from call_analytics.infra.inkling_guard import InklingContextGuard
from call_analytics.report_view import render_legacy_report_pdf
from call_analytics.service import (
    CallProcessingService,
    DashboardService,
    DialogueAssembler,
    GrandstreamSyncService,
    PipelineWorkspace,
    ProcessingWorker,
    RecoveringRecordingSource,
)
from call_analytics.service.backfill import AudioBackfillService
from call_analytics.service.ports import (
    ArtifactStore,
    CallRecordingSource,
    CallRepository,
    DashboardRepository,
    FinalReportRepository,
    JobRepository,
    ProcessingQueue,
    RecordingArchive,
    RecordingWorkspace,
    SyncRunRepository,
)
from call_analytics.service.ports.stereo import StereoProcessingPorts
from domain.stereo_dialogue import StereoDialogueAssembler

MSK = timezone(timedelta(hours=3))


@dataclass(frozen=True, slots=True)
class AppSettings:
    db_path: Path = Path(".data/call-analytics.sqlite3")
    auth_url: str = "http://127.0.0.1:8104"
    auth_required: bool = True
    staging_dir: Path = Path(".staging")
    archive_dir: Path = Path("/data/recordings")
    archive_bitrate: str = "24k"
    archive_reserve_bytes: int = 2 * 1024**3
    asr_url: str = "http://127.0.0.1:8101"
    diarization_url: str = "http://127.0.0.1:8102"
    emotion_url: str = "http://127.0.0.1:8103"
    inkling_base_url: str = "http://127.0.0.1:8080/v1"
    inkling_model: str = "inkling"
    inkling_report_timeout_seconds: int = 600
    inkling_report_max_tokens: int = 16384
    inkling_slots: int = 6
    inkling_kv_pool_tokens: int = 294912
    inkling_slot_context_tokens: int = 81920
    inkling_pool_reserve_tokens: int = 4096
    inkling_context_margin_tokens: int = 256
    inkling_min_output_tokens: int = 2048
    inkling_cache_prompt: bool = True
    inkling_unavailable_wait_seconds: float = 15.0
    container_staging_dir: str = "/data/staging"
    rabbitmq_url: str | None = None
    rabbitmq_queue_name: str = "voice.recordings"
    rabbitmq_priority_enabled: bool = False
    grandstream_url: str = "https://ucm.example.invalid/api"
    grandstream_user: str = "api-user"
    grandstream_password: str = ""
    grandstream_queue: str = "6500"
    grandstream_queue_name: str = "Call_center"
    grandstream_ca_file: Path = Path("docker/certs/mfcRootCA.crt")
    grandstream_api_timeout_seconds: int = 120
    grandstream_download_timeout_seconds: int = 900
    sync_time: time = time(2, 0)
    sync_batch_limit: int = 3000
    worker_processing_timeout_seconds: float = 1800.0
    worker_max_stage_attempts: int = 8
    worker_report_batch_size: int = 6
    sync_enabled: bool = False
    sync_run_on_start: bool = False

    @classmethod
    def from_env(cls) -> AppSettings:
        return cls(
            db_path=Path(os.getenv("VOICE_DB_PATH", ".data/call-analytics.sqlite3")),
            auth_url=os.getenv("VOICE_AUTH_URL", "http://127.0.0.1:8104"),
            auth_required=_env_bool("VOICE_AUTH_REQUIRED", True),
            staging_dir=Path(os.getenv("VOICE_STAGING_DIR", ".staging")),
            archive_dir=Path(os.getenv("VOICE_ARCHIVE_DIR", "/data/recordings")),
            archive_bitrate=os.getenv("VOICE_ARCHIVE_BITRATE", "24k"),
            archive_reserve_bytes=_positive_int(
                "VOICE_ARCHIVE_RESERVE_BYTES",
                2 * 1024**3,
            ),
            asr_url=os.getenv("VOICE_ASR_URL", "http://127.0.0.1:8101"),
            diarization_url=os.getenv("VOICE_DIARIZATION_URL", "http://127.0.0.1:8102"),
            emotion_url=os.getenv("VOICE_EMOTION_URL", "http://127.0.0.1:8103"),
            inkling_base_url=os.getenv("VOICE_INKLING_BASE_URL") or "http://127.0.0.1:8080/v1",
            inkling_model=os.getenv("VOICE_INKLING_MODEL", "inkling"),
            inkling_report_timeout_seconds=int(
                os.getenv("VOICE_INKLING_REPORT_TIMEOUT_SECONDS", "600")
            ),
            inkling_report_max_tokens=int(os.getenv("VOICE_INKLING_REPORT_MAX_TOKENS", "16384")),
            inkling_slots=_positive_int("VOICE_INKLING_SLOTS", 6),
            inkling_kv_pool_tokens=_positive_int("VOICE_INKLING_KV_POOL_TOKENS", 294912),
            inkling_slot_context_tokens=_positive_int("VOICE_INKLING_SLOT_CONTEXT_TOKENS", 81920),
            inkling_pool_reserve_tokens=_non_negative_int(
                "VOICE_INKLING_POOL_RESERVE_TOKENS", 4096
            ),
            inkling_context_margin_tokens=_non_negative_int(
                "VOICE_INKLING_CONTEXT_MARGIN_TOKENS", 256
            ),
            inkling_min_output_tokens=_positive_int("VOICE_INKLING_MIN_OUTPUT_TOKENS", 2048),
            inkling_cache_prompt=_env_bool("VOICE_INKLING_CACHE_PROMPT", True),
            inkling_unavailable_wait_seconds=float(
                os.getenv("VOICE_INKLING_UNAVAILABLE_WAIT_SECONDS", "15")
            ),
            container_staging_dir=os.getenv(
                "VOICE_CONTAINER_STAGING_DIR",
                "/data/staging",
            ),
            rabbitmq_url=os.getenv("VOICE_RABBITMQ_URL") or None,
            rabbitmq_queue_name=os.getenv("VOICE_RABBITMQ_QUEUE", "voice.recordings"),
            rabbitmq_priority_enabled=_env_bool("VOICE_RABBITMQ_PRIORITY_ENABLED", False),
            grandstream_url=os.getenv(
                "VOICE_GRANDSTREAM_URL",
                "https://ucm.example.invalid/api",
            ),
            grandstream_user=os.getenv("VOICE_GRANDSTREAM_USER", "api-user"),
            grandstream_password=os.getenv("VOICE_GRANDSTREAM_PASSWORD", ""),
            grandstream_queue=os.getenv("VOICE_GRANDSTREAM_QUEUE", "6500"),
            grandstream_queue_name=os.getenv(
                "VOICE_GRANDSTREAM_QUEUE_NAME",
                "Call_center",
            ),
            grandstream_ca_file=Path(
                os.getenv(
                    "VOICE_GRANDSTREAM_CA_FILE",
                    "docker/certs/mfcRootCA.crt",
                )
            ),
            grandstream_api_timeout_seconds=int(
                os.getenv("VOICE_GRANDSTREAM_API_TIMEOUT_SECONDS", "120")
            ),
            grandstream_download_timeout_seconds=int(
                os.getenv("VOICE_GRANDSTREAM_DOWNLOAD_TIMEOUT_SECONDS", "900")
            ),
            sync_time=_parse_time(os.getenv("VOICE_SYNC_TIME", "02:00")),
            sync_batch_limit=_positive_int("VOICE_SYNC_BATCH_LIMIT", 3000),
            worker_processing_timeout_seconds=float(
                os.getenv("VOICE_WORKER_PROCESSING_TIMEOUT_SECONDS", "1800")
            ),
            worker_max_stage_attempts=_positive_int("VOICE_WORKER_STALE_MAX_ATTEMPTS", 8),
            worker_report_batch_size=_positive_int("VOICE_WORKER_REPORT_BATCH_SIZE", 6),
            sync_enabled=_env_bool("VOICE_SYNC_ENABLED", False),
            sync_run_on_start=_env_bool("VOICE_SYNC_RUN_ON_START", False),
        )


@dataclass(frozen=True, slots=True)
class Application:
    settings: AppSettings
    source: CallRecordingSource
    jobs: JobRepository
    artifacts: ArtifactStore
    calls: CallRepository
    final_reports: FinalReportRepository
    dashboard_repository: DashboardRepository
    sync_runs: SyncRunRepository
    recording_workspace: RecordingWorkspace
    recording_archive: RecordingArchive
    queue: ProcessingQueue
    pipeline: CallProcessingService
    workspace: PipelineWorkspace
    worker: ProcessingWorker
    dashboard: DashboardService
    sync: GrandstreamSyncService


@dataclass(frozen=True, slots=True)
class WebApplication:
    settings: AppSettings
    dashboard: DashboardService
    auth_verifier: AuthVerifier


@dataclass(frozen=True, slots=True)
class WorkerApplication:
    settings: AppSettings
    source: CallRecordingSource
    jobs: JobRepository
    artifacts: ArtifactStore
    calls: CallRepository
    final_reports: FinalReportRepository
    recording_workspace: RecordingWorkspace
    queue: ProcessingQueue
    pipeline: CallProcessingService
    workspace: PipelineWorkspace
    worker: ProcessingWorker


@dataclass(frozen=True, slots=True)
class SyncApplication:
    settings: AppSettings
    sync: GrandstreamSyncService
    queue: ProcessingQueue


@dataclass(frozen=True, slots=True)
class BackfillApplication:
    settings: AppSettings
    sync: AudioBackfillService
    dashboard: DashboardService


class ApplicationFactory:
    def __init__(self, settings: AppSettings | None = None) -> None:
        self.settings = settings or AppSettings.from_env()

    @cached_property
    def database(self) -> SqliteDatabase:
        database = SqliteDatabase(self.settings.db_path)
        database.migrate()
        return database

    @cached_property
    def calls(self) -> SqliteCallRepository:
        return SqliteCallRepository(self.database)

    @cached_property
    def final_reports(self) -> SqliteFinalReportRepository:
        return SqliteFinalReportRepository(self.database)

    @cached_property
    def dashboard_repository(self) -> SqliteDashboardRepository:
        return SqliteDashboardRepository(self.database)

    @cached_property
    def sync_runs(self) -> SqliteSyncRunRepository:
        return SqliteSyncRunRepository(self.database)

    @cached_property
    def recording_workspace(self) -> FilesystemRecordingWorkspace:
        return FilesystemRecordingWorkspace(
            self.settings.staging_dir, self.settings.container_staging_dir
        )

    @cached_property
    def recording_archive(self) -> FilesystemRecordingArchive:
        return FilesystemRecordingArchive(
            self.settings.archive_dir,
            bitrate=self.settings.archive_bitrate,
            reserve_bytes=self.settings.archive_reserve_bytes,
        )

    @cached_property
    def queue(self) -> RabbitMQProcessingQueue:
        return RabbitMQProcessingQueue(
            self.settings.rabbitmq_url or "amqp://guest:guest@localhost/",
            queue_name=self.settings.rabbitmq_queue_name,
            priority_enabled=self.settings.rabbitmq_priority_enabled,
        )

    @cached_property
    def gateway(self) -> GrandstreamClient:
        settings = self.settings
        return GrandstreamClient(
            base_url=settings.grandstream_url,
            username=settings.grandstream_user,
            password=settings.grandstream_password,
            queue_extension=settings.grandstream_queue,
            queue_name=settings.grandstream_queue_name,
            ca_file=settings.grandstream_ca_file,
            api_timeout_seconds=settings.grandstream_api_timeout_seconds,
            download_timeout_seconds=settings.grandstream_download_timeout_seconds,
        )

    @cached_property
    def dashboard(self) -> DashboardService:
        return DashboardService(
            dashboard=self.dashboard_repository,
            reports=self.final_reports,
            sync_runs=self.sync_runs,
            archive=self.recording_archive,
            render_current_pdf=ReportLabReportRenderer().render_payload,
            render_legacy_pdf=render_legacy_report_pdf,
        )

    @cached_property
    def auth_verifier(self) -> HttpAuthGateway:
        return HttpAuthGateway(self.settings.auth_url)

    @cached_property
    def _web(self) -> WebApplication:
        return WebApplication(self.settings, self.dashboard, self.auth_verifier)

    def web(self) -> WebApplication:
        return self._web

    @cached_property
    def inkling_guard(self) -> InklingContextGuard:
        settings = self.settings
        return InklingContextGuard(
            base_url=settings.inkling_base_url,
            slots=settings.inkling_slots,
            kv_pool_tokens=settings.inkling_kv_pool_tokens,
            slot_context_tokens=settings.inkling_slot_context_tokens,
            pool_reserve_tokens=settings.inkling_pool_reserve_tokens,
            margin_tokens=settings.inkling_context_margin_tokens,
            min_output_tokens=settings.inkling_min_output_tokens,
            default_max_tokens=settings.inkling_report_max_tokens,
            cache_prompt=settings.inkling_cache_prompt,
            force_cache_prompt=True,
            unavailable_wait_seconds=settings.inkling_unavailable_wait_seconds,
        )

    @cached_property
    def _worker(self) -> WorkerApplication:
        settings = self.settings
        source = RecoveringRecordingSource(
            primary=self.recording_workspace,
            workspace=self.recording_workspace,
            calls=self.calls,
            gateway=self.gateway,
            archive=self.recording_archive,
        )
        stager = MountedDirectoryAudioStager(
            host_directory=settings.staging_dir, model_directory=settings.container_staging_dir
        )
        asr = VoiceModelTranscriber(
            base_url=settings.asr_url,
            audio_stager=stager,
            post_json=http_post_json,
        )
        diarizer = VoiceModelDiarizer(
            base_url=settings.diarization_url,
            audio_stager=stager,
            post_json=http_post_json,
        )
        ser = VoiceModelEmotionRecognizer(
            base_url=settings.emotion_url,
            audio_stager=stager,
            post_json=http_post_json,
        )
        guard = self.inkling_guard
        pipeline = CallProcessingService(
            source=source,
            transcriber=asr,
            diarizer=diarizer,
            emotion_recognizer=ser,
            stereo=StereoProcessingPorts(
                StereoTranscriber(asr),
                StereoSpeakerDiarizer(),
                StereoEmotionRecognizer(ser),
                StereoInklingReportGenerator(
                    base_url=settings.inkling_base_url,
                    model=settings.inkling_model,
                    clock=lambda: datetime.now(MSK),
                    assembler=StereoDialogueAssembler(),
                    post_json=guard,
                    timeout_seconds=settings.inkling_report_timeout_seconds,
                    max_tokens=settings.inkling_report_max_tokens,
                ),
            ),
            report_generator=InklingReportGenerator(
                base_url=settings.inkling_base_url,
                model=settings.inkling_model,
                clock=lambda: datetime.now(MSK),
                assembler=DialogueAssembler(),
                post_json=guard,
                timeout_seconds=settings.inkling_report_timeout_seconds,
                max_tokens=settings.inkling_report_max_tokens,
            ),
            jobs=self.calls,
            artifacts=self.recording_workspace,
            calls=self.calls,
            final_reports=self.final_reports,
            workspace=self.recording_workspace,
            clock=lambda: datetime.now(MSK),
        )
        workspace = PipelineWorkspace(
            source=self.recording_workspace,
            jobs=self.calls,
            artifacts=self.recording_workspace,
            queue=self.queue,
            pipeline=pipeline,
            clock=lambda: datetime.now(MSK),
        )
        worker = ProcessingWorker(
            queue=self.queue,
            pipeline=pipeline,
            jobs=self.calls,
            requeue_failed=False,
            workspace=self.recording_workspace,
            processing_timeout_seconds=settings.worker_processing_timeout_seconds,
            max_stage_attempts=settings.worker_max_stage_attempts,
            report_batch_size=settings.worker_report_batch_size,
        )
        return WorkerApplication(
            settings,
            source,
            self.calls,
            self.recording_workspace,
            self.calls,
            self.final_reports,
            self.recording_workspace,
            self.queue,
            pipeline,
            workspace,
            worker,
        )

    def worker(self) -> WorkerApplication:
        return self._worker

    @cached_property
    def _sync(self) -> SyncApplication:
        sync = GrandstreamSyncService(
            gateway=self.gateway,
            workspace=self.recording_workspace,
            archive=self.recording_archive,
            calls=self.calls,
            jobs=self.calls,
            sync_runs=self.sync_runs,
            queue=self.queue,
            queue_extension=self.settings.grandstream_queue,
        )
        return SyncApplication(self.settings, sync, self.queue)

    def sync(self) -> SyncApplication:
        return self._sync

    @cached_property
    def _backfill(self) -> BackfillApplication:
        return BackfillApplication(
            self.settings,
            AudioBackfillService(
                self.gateway, self.recording_workspace, self.recording_archive, self.calls
            ),
            self.dashboard,
        )

    def backfill(self) -> BackfillApplication:
        return self._backfill

    def all(self) -> Application:
        worker = self.worker()
        return Application(
            self.settings,
            worker.source,
            worker.jobs,
            worker.artifacts,
            self.calls,
            self.final_reports,
            self.dashboard_repository,
            self.sync_runs,
            self.recording_workspace,
            self.recording_archive,
            self.queue,
            worker.pipeline,
            worker.workspace,
            worker.worker,
            self.dashboard,
            self.sync().sync,
        )


def build_web_application(settings: AppSettings | None = None) -> WebApplication:
    return ApplicationFactory(settings).web()


def build_worker_application(settings: AppSettings | None = None) -> WorkerApplication:
    return ApplicationFactory(settings).worker()


def build_sync_application(settings: AppSettings | None = None) -> SyncApplication:
    return ApplicationFactory(settings).sync()


def build_backfill_application(settings: AppSettings | None = None) -> BackfillApplication:
    return ApplicationFactory(settings).backfill()


def build_application(settings: AppSettings | None = None) -> Application:
    return ApplicationFactory(settings).all()


def _parse_time(value: str) -> time:
    try:
        return time.fromisoformat(value)
    except ValueError as error:
        raise ValueError(f"VOICE_SYNC_TIME must be HH:MM, got {value!r}") from error


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be yes/no, got {value!r}")


def _positive_int(name: str, default: int) -> int:
    value = int(os.getenv(name, str(default)))
    if value < 1:
        raise ValueError(f"{name} must be positive, got {value!r}")
    return value


def _non_negative_int(name: str, default: int) -> int:
    value = int(os.getenv(name, str(default)))
    if value < 0:
        raise ValueError(f"{name} must be >= 0, got {value!r}")
    return value


__all__ = [
    "MSK",
    "AppSettings",
    "Application",
    "ApplicationFactory",
    "BackfillApplication",
    "SyncApplication",
    "WebApplication",
    "WorkerApplication",
    "build_application",
    "build_backfill_application",
    "build_sync_application",
    "build_web_application",
    "build_worker_application",
]
