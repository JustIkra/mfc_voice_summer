from __future__ import annotations

import argparse
import tempfile
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx2 as httpx
import uvicorn

from auth.bootstrap import AuthSettings, build_auth_application
from auth.passwords import PasswordHasher
from call_analytics.dev_web import create_dev_app
from call_analytics.infra.adapters.in_memory import (
    InMemoryDashboardRepository,
    InMemorySyncRunRepository,
)
from call_analytics.infra.adapters.reporting import ReportLabReportRenderer
from call_analytics.report_view import render_legacy_report_pdf
from call_analytics.service import DashboardService
from call_analytics.service.dashboard import (
    CallListItem,
    DashboardSummary,
    OperatorSummary,
)
from call_analytics.web import create_app
from domain import RecordingId
from tests.call_analytics.test_web import (
    CALL_ID,
    NOW,
    REPORT_PAYLOAD,
    FakeFinalReportRepository,
    FakeRecordingArchive,
)

offset = [timedelta(0)]
SECOND_CALL_ID = "cdr:group-002"


def clock() -> datetime:
    return datetime.now(ZoneInfo("Europe/Moscow")) + offset[0]


class PreviewReportRepository(FakeFinalReportRepository):
    async def load_payload(self, recording_id: RecordingId) -> dict[str, object] | None:
        if recording_id.value == CALL_ID:
            current = deepcopy(REPORT_PAYLOAD)
            current["analysis"] = {
                "satisfaction": "positive",
                "overall_confidence": 0.91,
                "needs_review": False,
                "question_resolved": {
                    "value": "yes",
                    "confidence": 0.93,
                    "evidence": [
                        "[00:18-00:34] Оператор проверила статус заявления "
                        "и назвала точную дату готовности документов."
                    ],
                },
                "summary": (
                    "Заявитель уточнила готовность документов по недвижимости; "
                    "оператор сообщила дату выдачи и перечень для получения."
                ),
                "key_points": [
                    "Проверен статус заявления по номеру обращения",
                    "Назван срок выдачи готовых документов и режим работы окна выдачи",
                ],
                "emotional_assessment": {
                    "value": "positive",
                    "confidence": 0.91,
                    "overall": (
                        "Доброжелательный и спокойный диалог, "
                        "заявитель поблагодарила за консультацию."
                    ),
                    "client_emotions": [
                        {"emotion": "neutral", "share": 0.65},
                        {"emotion": "positive", "share": 0.35},
                    ],
                    "operator_emotions": [
                        {"emotion": "neutral", "share": 0.75},
                        {"emotion": "positive", "share": 0.25},
                    ],
                    "evidence": [
                        "[00:41-00:48] Заявитель спокойно благодарит оператора за точный ответ."
                    ],
                },
                "risks": [],
                "recommendations": [],
            }
            current["transcript"] = {
                "language": "ru",
                "segments": [
                    {
                        "start_seconds": 0.0,
                        "end_seconds": 6.4,
                        "speaker": "operator",
                        "text": "Добрый день, МФЦ, оператор Наталья, чем могу помочь?",
                        "confidence": 0.97,
                    },
                    {
                        "start_seconds": 6.5,
                        "end_seconds": 17.8,
                        "speaker": "client",
                        "text": "Здравствуйте! Подскажите, готовы ли документы по заявлению 901?",
                        "confidence": 0.95,
                    },
                    {
                        "start_seconds": 18.0,
                        "end_seconds": 34.2,
                        "speaker": "operator",
                        "text": (
                            "Документы готовы к выдаче, можете получить завтра "
                            "с 9:00 с паспортом и распиской."
                        ),
                        "confidence": 0.96,
                    },
                    {
                        "start_seconds": 73.4,
                        "end_seconds": 79.0,
                        "speaker": "client",
                        "text": "Спасибо большое, всё понятно, до свидания!",
                        "confidence": 0.96,
                    },
                ],
            }
            return current
        if recording_id.value == SECOND_CALL_ID:
            second = deepcopy(REPORT_PAYLOAD)
            second["call"] = {
                "id": SECOND_CALL_ID,
                "acct_id": "902",
                "recording_filenames": ["2026-08/call-002.wav"],
                "started_at": (NOW - timedelta(minutes=25)).isoformat(),
                "duration_seconds": 158.0,
                "queue": {"extension": "6500", "name": "Call_center"},
            }
            second["caller"] = {
                "id": "79000000002",
                "name": "Сергей",
                "name_source": "transcript",
                "name_confidence": 0.84,
            }
            second["analysis"] = {
                "satisfaction": "neutral",
                "overall_confidence": 0.56,
                "needs_review": True,
                "question_resolved": {
                    "value": "partial",
                    "confidence": 0.56,
                    "evidence": [
                        "[00:32-00:55] Свободных талонов предварительной записи "
                        "на ближайшую неделю не оказалось.",
                        "[02:07-02:33] По второму вопросу оператор подтвердила "
                        "приём документов на недвижимость в Славяносербске.",
                    ],
                },
                "summary": (
                    "Предварительная запись не выполнена из-за отсутствия талонов, "
                    "но оператор ответила на вопрос о приёме документов в Славяносербске."
                ),
                "key_points": [
                    "Свободных слотов предварительной записи нет",
                    "Дана консультация о подаче документов на недвижимость в Славяносербске",
                ],
                "emotional_assessment": {
                    "value": "neutral",
                    "confidence": 0.78,
                    "overall": "Разговор прошёл в рабочем нейтральном тоне без конфликта.",
                    "client_emotions": [{"emotion": "neutral", "share": 0.88}],
                    "operator_emotions": [{"emotion": "neutral", "share": 0.92}],
                    "evidence": [
                        "[02:07-02:33] Спокойный обмен вопросом и ответом по работе отделения."
                    ],
                },
                "risks": ["Отсутствие свободных талонов предварительной записи"],
                "recommendations": ["Проверить оценку вручную (уверенность модели ниже 60%)"],
            }
            return second
        return None

    async def load_legacy_payload(self, recording_id: RecordingId) -> dict[str, object] | None:
        if recording_id.value != CALL_ID:
            return None
        legacy = deepcopy(REPORT_PAYLOAD)
        legacy["schema_version"] = 1
        legacy["generated_at"] = "2026-08-01T10:15:00+03:00"
        legacy["analysis"] = {
            "satisfaction": "positive",
            "question_resolved": {"value": "yes", "confidence": 0.88, "evidence": []},
            "summary": (
                "Исторический отчёт (Schema v1 до переобработки): "
                "заявитель узнала статус готовности документов."
            ),
            "key_points": ["Статус заявления проверен", "Названо время выдачи"],
            "client_satisfaction": {
                "score_1_5": 5,
                "evidence": ["Клиент поблагодарил оператора в конце разговора"],
            },
            "evidence": ["Исходная историческая выдержка Schema v1"],
            "risks": [],
            "recommendations": [],
        }
        return legacy


def build_preview_backend():
    summary = DashboardSummary(
        total_calls=4,
        resolved_calls=2,
        average_duration_seconds=169.0,
        attention_calls=1,
        satisfaction={"positive": 1, "neutral": 1, "negative": 1, "unknown": 1},
        resolution={"yes": 1, "partial": 1, "no": 1, "unknown": 1},
        needs_review_calls=1,
    )
    operators = [
        OperatorSummary(
            id=14,
            extension="11198",
            name="Наталья Соколова",
            total_calls=4,
            positive_percent=50,
            resolved_percent=50,
            attention_calls=1,
        )
    ]
    calls = [
        CallListItem(
            call_id=CALL_ID,
            recording_filenames=("2026-08/call.wav",),
            started_at=NOW,
            duration_seconds=180.0,
            caller_id="79000000001",
            caller_name="Анна",
            operator_id=14,
            operator_extension="11198",
            operator_name="Наталья Соколова",
            summary=(
                "Заявитель уточнила готовность документов по недвижимости; "
                "доступны версии отчёта «Текущий / Старый»."
            ),
            satisfaction="positive",
            question_resolved="yes",
            needs_review=False,
        ),
        CallListItem(
            call_id=SECOND_CALL_ID,
            recording_filenames=("2026-08/call-002.wav",),
            started_at=NOW - timedelta(minutes=25),
            duration_seconds=158.0,
            caller_id="79000000002",
            caller_name="Сергей",
            operator_id=14,
            operator_extension="11198",
            operator_name="Наталья Соколова",
            summary=(
                "Многоцелевой звонок: талонов записи нет, но дана консультация "
                "по Славяносербску (Частично · Требует проверки)."
            ),
            satisfaction="neutral",
            question_resolved="partial",
            needs_review=True,
        ),
    ]
    service = DashboardService(
        dashboard=InMemoryDashboardRepository(
            summary,
            operators,
            calls,
            processing={"pending": 3, "running": 1, "done": 4, "failed": 0},
        ),
        reports=PreviewReportRepository(),
        sync_runs=InMemorySyncRunRepository(),
        archive=FakeRecordingArchive(),
        render_current_pdf=ReportLabReportRenderer().render_payload,
        render_legacy_pdf=render_legacy_report_pdf,
    )
    return create_app(lambda: service, clock=lambda: NOW, require_auth=False)


def create_preview():
    db = Path(tempfile.mkdtemp()) / "auth.sqlite3"
    settings = AuthSettings(db_path=db, admin_initial_password="PreviewAdministrator!42")
    auth = build_auth_application(settings, clock=clock, hasher=PasswordHasher(1000))
    admin_session = auth.service.login("admin", "PreviewAdministrator!42")
    auth.service.update_profile(
        admin_session.token,
        {"first_name": "Максим", "last_name": "Администратор"},
    )
    auth.service.create_user(
        admin_session.token,
        "operator_ivanova",
        first_name="Елена",
        last_name="Иванова",
    )
    app = create_dev_app(
        transport=httpx.ASGITransport(app=build_preview_backend()),
        auth_service=auth.service,
        require_auth=True,
    )

    @app.get("/__clock")
    async def shift(days: int = 0) -> dict[str, int]:
        offset[0] = timedelta(days=days)
        return {"days": days}

    app.router.routes.insert(0, app.router.routes.pop())
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Fixture frontend with isolated local auth")
    parser.add_argument("--port", type=int, default=3027)
    args = parser.parse_args()
    uvicorn.run(create_preview(), host="127.0.0.1", port=args.port, proxy_headers=False)
