from __future__ import annotations

import pytest

from call_analytics import bootstrap


@pytest.mark.parametrize(
    "builder,forbidden",
    [
        (
            "build_web_application",
            (
                "RabbitMQProcessingQueue",
                "GrandstreamClient",
                "InklingReportGenerator",
                "VoiceModelTranscriber",
                "ProcessingWorker",
                "GrandstreamSyncService",
            ),
        ),
        (
            "build_worker_application",
            ("DashboardService", "GrandstreamSyncService", "HttpAuthGateway"),
        ),
        (
            "build_sync_application",
            (
                "InklingReportGenerator",
                "VoiceModelTranscriber",
                "ProcessingWorker",
                "DashboardService",
                "HttpAuthGateway",
            ),
        ),
        (
            "build_backfill_application",
            (
                "RabbitMQProcessingQueue",
                "InklingReportGenerator",
                "VoiceModelTranscriber",
                "ProcessingWorker",
                "GrandstreamSyncService",
                "HttpAuthGateway",
            ),
        ),
    ],
)
def test_targeted_builders_do_not_initialize_unrelated_contours(
    tmp_path, monkeypatch, builder, forbidden
) -> None:
    def fail(*args, **kwargs):
        pytest.fail("Unrelated dependency constructed")

    for name in forbidden:
        monkeypatch.setattr(bootstrap, name, fail, raising=False)
    build = getattr(bootstrap, builder, None)
    assert callable(build), f"Missing targeted builder: {builder}"
    app = build(
        bootstrap.AppSettings(
            db_path=tmp_path / "calls.sqlite3",
            staging_dir=tmp_path / "stage",
            archive_dir=tmp_path / "archive",
        )
    )
    assert app.settings.db_path.is_file()


def test_factory_reuses_components_for_legacy_aggregate(tmp_path) -> None:
    factory_type = getattr(bootstrap, "ApplicationFactory", None)
    assert factory_type is not None
    factory = factory_type(
        bootstrap.AppSettings(
            db_path=tmp_path / "calls.sqlite3",
            staging_dir=tmp_path / "stage",
            archive_dir=tmp_path / "archive",
        )
    )
    assert factory.web().dashboard is factory.web().dashboard
    assert factory.worker().queue is factory.sync().queue
