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
    assert "Акустические метки голоса" not in html
    assert "Нет акустических данных" not in html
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


def test_brand_and_login_match_the_deployed_product() -> None:
    html = _read("index.html")
    assert "<title>МФЦ Голос</title>" in html
    assert '<meta name="application-name" content="МФЦ Голос"' in html
    assert '<meta name="apple-mobile-web-app-title" content="МФЦ Голос"' in html
    assert '<div class="brand-copy"><strong>МФЦ Голос</strong>' in html
    assert '<title id="title">МФЦ Голос</title>' in _read("assets/brand/logo-horizontal.svg")
    login = html.split('id="loginForm"', 1)[1].split("</form>", 1)[0]
    assert 'id="loginRemember" type="checkbox"' in login
    assert "Запомнить меня" in login
    assert "Статистика по старым отчётам" not in html


def test_profile_keeps_both_cards_and_requires_password_rotation() -> None:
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
        "currentPasswordField",
        "currentPassword",
    ):
        assert f'id="{element_id}"' in html
    assert "Отличается от текущего" in html
    assert "Без пробелов" in html
    assert "Хотя бы один спецсимвол" in html
    assert "Минимум один спецсимвол" not in html
    for removed in ("любое время", "Ограничений на частоту смены нет", "не ограничение доступа"):
        assert removed not in html
        assert removed not in script
    assert 'id="passwordAgeNotice"' not in html
    assert 'id="profilePasswordWarning"' not in html
    assert "Пароль необходимо менять каждые 60 дней." in html


def test_admin_actions_are_compact_and_journal_fits_desktop_container() -> None:
    access_css = _read("assets/access.css")
    app_css = _read("assets/app.css")
    actions = access_css.split(".user-actions {", 1)[1].split("}", 1)[0]
    assert "display: flex" in actions
    assert "min-height: 2rem" in access_css.split(".user-actions .button {", 1)[1].split("}", 1)[0]
    assert ".button.text-danger" in access_css
    table = app_css.split("\ntable {", 1)[1].split("}", 1)[0]
    min_width = float(table.split("min-width:", 1)[1].split("rem", 1)[0])
    assert min_width * 16 <= 1194
    filter_button = app_css.split(".filter-actions .button {", 1)[1].split("}", 1)[0]
    assert "white-space: nowrap" in filter_button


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
    docs = Path("README.md").read_text(encoding="utf-8")
    documented_partial = docs.split("- `partial`", 1)[1].split("- `unknown`", 1)[0]

    for text in (frontend_partial, documented_partial):
        text = " ".join(text.split())
        for rule in (
            "несколькими вопросами или запросами",
            "ответ или консультацию хотя бы по одному из них",
            "не все цели обращения достигнуты",
            "отсутствия талонов",
            "живую очередь",
            "перечень документов",
            "конкретном отделении",
        ):
            assert rule in text


def test_shared_criteria_describe_only_the_callers_tone() -> None:
    dialog = _read("index.html").split('id="criteriaDialog"', 1)[1].split("</dialog>", 1)[0]
    assert "стереоотчёте" not in dialog
    tone = dialog.split("<h3>Эмоциональный окрас диалога</h3>", 1)[1].split("</section>", 1)[0]
    assert "только со стороны клиента" in tone
    assert "Спокойный конструктивный рабочий разговор" in tone
    assert "Благодарность не обязательна" in tone
    assert "без выраженно конструктивного фона" in tone
    assert "краткая досада" in tone
    assert "принятие отказа" in tone
    assert "с человеком рядом" in tone


def test_shared_criteria_distinguish_out_of_scope_from_no_slots() -> None:
    html = _read("index.html").split("<h3>Вопрос решён</h3>", 1)[1]
    docs = Path("README.md").read_text(encoding="utf-8")
    for source, yes, partial, no in (
        (html, "<dt>Да</dt>", "<dt>Частично</dt>", "<dt>Нет</dt>"),
        (docs, "- `yes`", "- `partial`", "- `no`"),
    ):
        resolved, rest = source.split(yes, 1)[1].split(partial, 1)
        incomplete = rest.split(no, 1)[0]
        assert "МФЦ не предоставляет" in resolved
        assert "открытых вопросов не осталось" in resolved
        assert "МФЦ не предоставляет" not in incomplete
        assert "нет свободных талонов" in incomplete


def test_shared_criteria_distinguish_a_misdial_from_a_request_for_directions() -> None:
    html = _read("index.html").split("<h3>Вопрос решён</h3>", 1)[1]
    docs = Path("README.md").read_text(encoding="utf-8")
    for source, yes, partial, unknown in (
        (html, "<dt>Да</dt>", "<dt>Частично</dt>", "<dt>Не определено</dt>"),
        (docs, "- `yes`", "- `partial`", "- `unknown`"),
    ):
        resolved = source.split(yes, 1)[1].split(partial, 1)[0]
        undefined = source.split(unknown, 1)[1].splitlines()[0]
        assert "понял, куда обратиться" in resolved
        assert "случайно набрал номер" in undefined
        assert "без вопроса или просьбы" in undefined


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


def test_modal_dialogs_lock_background_page_scroll() -> None:
    css = _read("assets/app.css")
    html = _read("index.html")
    script = _read("assets/app.js")

    assert "html {\n  scrollbar-gutter: stable;\n}" in css
    assert "html:has(dialog:modal),\nbody:has(dialog:modal) {\n  overflow: hidden;\n}" in css
    dialog_block = css.split("\ndialog {", 1)[1].split("}", 1)[0]
    assert "overscroll-behavior: contain;" in dialog_block
    content_block = css.split(".dialog-content {", 1)[1].split("}", 1)[0]
    assert "overscroll-behavior: contain;" in content_block
    assert "/assets/app.css?v=quote-only-20261221" in html
    assert "/assets/app.js?v=quote-only-20261221" in html
    assert "Почему так:" not in script
    criteria = html.split('id="criteriaDialog"', 1)[1].split("</dialog>", 1)[0]
    how_to_verify = criteria.split("<h3>Как проверить оценку</h3>", 1)[1].split("</section>", 1)[0]
    assert "Под ними модель поясняет" not in how_to_verify
    assert "вместо цитаты показывается пояснение модели без ссылки" in how_to_verify
