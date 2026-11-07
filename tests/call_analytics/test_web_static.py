from __future__ import annotations

from pathlib import Path


def _read(relative: str) -> str:
    return (Path("src/call_analytics/web_static") / relative).read_text(encoding="utf-8")


def test_dashboard_has_approved_structure_without_recording_controls() -> None:
    html = _read("index.html")
    script = _read("assets/app.js")

    for element_id in (
        "dateFrom",
        "dateTo",
        "operatorSelect",
        "satisfactionSelect",
        "resolutionSelect",
        "reviewSelect",
        "reviewControl",
        "countUnknown",
        "criteriaDialog",
        "openCriteria",
        "sortSelect",
        "callSearch",
        "qualityRibbon",
        "resolutionYes",
        "resolutionPartial",
        "resolutionNo",
        "resolutionUnknown",
        "summaryMetrics",
        "operatorBoard",
        "callJournal",
        "reportDialog",
        "syncStatus",
    ):
        assert f'id="{element_id}"' in html
    assert 'class="quality-legend"' in html
    assert html.index('id="operatorBoard"') < html.index('id="filterForm"')
    assert html.index('id="filterForm"') < html.index('id="callJournal"')
    assert "Применить фильтры" in html
    assert "Эмоциональный окрас" in html
    assert "Вопрос решён" in html
    assert 'colspan="9"' in html
    assert "Общая уверенность" not in html
    assert "Уверенность акустической модели" not in html
    assert (
        "«Нет акустических данных» означает отсутствие доступных данных "
        "или надёжной роли, а не спокойствие."
    ) in html
    assert "<audio" not in html.lower()
    assert "upload" not in html.lower()
    assert "прослуш" not in html.lower()
    assert "/api/dashboard/summary" in script
    assert "/api/operators" in script
    assert "/api/calls" in script
    assert "/api/sync/status" in script


def test_dashboard_keeps_four_summary_cards_and_review_filter() -> None:
    html = _read("index.html")
    script = _read("assets/app.js")
    css = _read("assets/app.css")
    metrics = html.split('id="summaryMetrics"', 1)[1].split("</section>", 1)[0]
    assert metrics.count("<article") == 4
    for label in ("Готовых отчётов", "Вопрос решён", "Средняя длительность", "Негативный фон"):
        assert label in metrics
    assert "metricReview" not in html
    assert "metricReview" not in script
    assert (
        ".metrics {\n  display: grid;\n  grid-template-columns: repeat(4, minmax(0, 1fr));"
    ) in css
    review = html.split('id="reviewControl"', 1)[1].split("</div>\n            </div>", 1)[0]
    for value, label in (
        ("", "Все отчёты"),
        ("true", "Требует проверки"),
        ("false", "Без флага проверки"),
    ):
        assert f'data-select-value="{value}"' in review
        assert label in review


def test_profile_has_both_cards_and_only_temporary_password_copy_blocks_access() -> None:
    html = _read("index.html")
    script = _read("assets/access.js")
    for element_id in (
        "navProfile",
        "profileView",
        "profileForm",
        "profileFirstName",
        "profileLastName",
        "profileUsername",
        "profileRole",
        "profilePasswordDate",
        "profilePasswordForm",
        "profileCurrentPassword",
        "profileNewPassword",
        "profileConfirmPassword",
        "passwordAgeNotice",
        "profilePasswordWarning",
    ):
        assert f'id="{element_id}"' in html
    assert "Отличается от текущего" in html
    assert "Ограничений на частоту смены нет" in html
    assert "Следующая смена потребуется" not in html
    assert "Срок действия пароля истёк" not in script
    assert "Пароль нужно менять каждые 60 дней" not in script


def test_frontend_uses_server_filters_pagination_and_cancellable_requests() -> None:
    script = _read("assets/app.js")

    assert "pageSize: 50" in script
    assert "URLSearchParams" in script
    assert "AbortController" in script
    assert "Promise.all" in script
    assert "showModal()" in script
    assert "report.pdf" in script
    assert "processing.pending" in script
    assert "Очередь:" in script
    assert "setInterval(pollSyncStatus, 10000)" in script
    assert 'params.set("operator_extension"' in script
    assert 'params.set("sort"' in script
    assert "Эмоциональный окрас" in script
    assert "renderKeyPoints(analysis.key_points)" in script
    assert 'reportList("Риски"' not in script
    assert 'reportList("Рекомендации"' not in script
    assert "new WebSocket(" not in script


def test_criteria_is_a_modal_help_action_not_a_page_destination() -> None:
    html = _read("index.html")
    css = _read("assets/interactions.css")

    assert 'id="openCriteria" class="navigation-help"' in html
    assert 'aria-haspopup="dialog" aria-controls="criteriaDialog"' in html
    assert ".navigation-panel > .navigation-help" in css
    assert 'id="navCalls" type="button"' in html
    assert 'id="navUsers" type="button"' in html


def test_filter_dropdowns_share_aligned_full_width_custom_control() -> None:
    html = _read("index.html")
    script = _read("assets/app.js")
    css = _read("assets/app.css")

    for name in ("operator", "satisfaction", "resolution", "review", "sort"):
        assert f'id="{name}Select" type="hidden"' in html
        assert f'id="{name}Trigger"' in html
        assert f'id="{name}Menu" role="listbox"' in html
        assert f'<select id="{name}Select"' not in html
    assert html.count("data-custom-select") == 5
    assert "setupCustomSelect" in script
    assert "openCustomSelect" in script
    assert "closeCustomSelect" in script
    assert "setCustomSelectValue" in script
    assert "setCustomSelectOptions(nodes.operator" in script
    assert "openSortMenu" not in script
    assert ".custom-select-trigger" in css
    assert ".custom-select-menu" in css
    assert "top: calc(100% + 0.35rem)" in css
    assert "right: auto" in css
    assert "width: max-content" in css
    assert "min-width: 100%" in css
    assert "max-width: min(32rem, calc(100vw - 2rem))" in css
    assert "padding: 0 0.8rem 0 2rem" in css
    assert "top: 50%" in css


def test_operator_card_shows_only_individual_resolved_percent() -> None:
    html = _read("index.html")
    script = _read("assets/app.js")

    assert "Доля обращений, где вопрос решён полностью" in html
    assert "позитивной эмоцией" not in html
    assert "operator.satisfied_percent" not in script
    assert "operator.resolved_percent" in script
    assert "<small>решено</small>" not in script
    assert "нагрузка" not in html.lower()


def test_partial_resolution_card_uses_white_text_on_amber() -> None:
    css = _read("assets/app.css")

    assert ".resolution-grid .partial {\n  color: white;\n  background: var(--amber);\n}" in css


def test_partial_criteria_covers_answered_questions_in_multi_request_calls() -> None:
    html = _read("index.html").split('id="criteriaDialog"', 1)[1]
    frontend_partial = html.split("<dt>Частично</dt><dd>", 1)[1].split("</dd>", 1)[0]
    docs = Path("docs/model-assessment-criteria.md").read_text(encoding="utf-8")
    documented_partial = docs.split("- `partial`", 1)[1].split("- `unknown`", 1)[0]

    for text in (frontend_partial, documented_partial):
        text = " ".join(text.split())
        for rule in (
            "несколькими вопросами или запросами",
            "ответ или консультацию хотя бы по одному из них",
            "не все цели обращения достигнуты",
            "«Частично» (partial), а не «Нет» (no)",
            "отсутствия талонов",
            "живую очередь",
            "перечень документов",
            "конкретном отделении",
        ):
            assert rule in text


def test_audio_player_exists_only_in_report_renderer() -> None:
    html = _read("index.html")
    script = _read("assets/app.js")
    css = _read("assets/app.css")
    journal_renderer = script[
        script.index("function renderCalls") : script.index("function renderPagination")
    ]

    assert "renderAudioPlayer" in script
    assert '<audio preload="metadata"' in script
    assert "initializeAudioPlayer" in script
    assert 'class="audio-controls"' in script
    assert "data-audio-toggle" in script
    assert "data-audio-progress" in script
    assert "data-audio-volume" in script
    assert "audio.currentTime" in script
    assert "audio.volume" in script
    assert "Запись разговора" in script
    assert "Запись готовится" in script
    assert "<audio" not in html.lower()
    assert "<audio" not in journal_renderer
    assert '.querySelector("audio")?.pause()' in script
    assert ".recording-player" in css
    assert ".recording-player audio" in css
    assert ".audio-controls" in css
    assert ".audio-toggle" in css
    assert ".audio-progress" in css
    player_block = css[css.index(".recording-player {") : css.index(".recording-player h3,")]
    assert "background: var(--teal-soft)" in player_block


def test_report_header_switches_versions_and_downloads_the_visible_pdf() -> None:
    html = _read("index.html")
    script = _read("assets/app.js")
    css = _read("assets/app.css")
    header = html.split('id="reportDialog"', 1)[1].split("</header>", 1)[0]
    assert 'id="reportVersionControl"' in header
    assert 'aria-label="Версия отчёта" hidden' in header
    assert 'id="reportCurrent" type="button" aria-pressed="true">Текущий' in header
    assert 'id="reportLegacy" type="button" aria-pressed="false">Старый' in header
    assert 'id="downloadPdf"' in html
    assert "report_versions?.has_legacy === true" in script
    assert "?version=legacy" in script
    assert "preserveAudio" in script
    assert "[data-report-body]" in script
    assert '.report-version-control button[aria-pressed="true"]' in css


def test_sync_tooltip_describes_recording_storage() -> None:
    script = _read("assets/app.js")

    assert "Архив записей" in script
    assert "storage.free_bytes" in script
    assert "Критически мало места" in script


def test_styles_use_approved_tokens_fonts_and_breakpoints() -> None:
    css = _read("assets/app.css").lower()

    for color in ("#e8eef1", "#f9fbfb", "#10212b", "#143c4a", "#0b7d83"):
        assert color in css
    assert "@font-face" in css
    assert "onest-variable.ttf" in css
    assert "ibmplexmono-regular.ttf" in css
    assert "fonts.googleapis" not in css
    assert "@media (max-width: 1200px)" in css
    assert "@media (max-width: 1024px)" in css
    assert "@media (max-width: 767px)" in css
    assert "prefers-reduced-motion" in css
    assert "linear-gradient(rgba(20, 60, 74" not in css
    assert ".dashboard-grid" in css
    assert "grid-template-columns: repeat(4, minmax(0, 1fr))" in css
    assert "grid-column: span 2" in css
    assert "align-items: stretch" in css


def test_font_assets_and_licenses_are_bundled() -> None:
    fonts = Path("src/call_analytics/web_static/assets/fonts")

    for name in (
        "Onest-Variable.ttf",
        "IBMPlexMono-Regular.ttf",
        "OFL-Onest.txt",
        "OFL-IBMPlex.txt",
    ):
        assert (fonts / name).is_file()
