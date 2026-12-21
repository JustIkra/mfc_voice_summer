import { createAccessUI, plural } from "./access.js?v=current-stereo-20261202-1";
import { createNavigation } from "./navigation.js?v=current-stereo-20261202-1";
import { createDatePicker } from "./calendar.js";

const state = {
  reportVersion: "current",
  filters: { dateFrom: "", dateTo: "", operatorExtension: "", satisfaction: "", resolution: "", needsReview: "", sort: "asc", query: "" },
  page: 1,
  pageSize: 50,
  summary: null,
  operators: [],
  calls: [],
  totalItems: 0,
  selectedCallId: null,
  controller: null,
};

const reportView = { active: state.reportVersion, metadata: null, hasLegacy: false, embeddedLegacy: null, audio: null, loaded: false, loading: false, requestId: 0, controller: null };

const labels = {
  positive: "Позитивно",
  neutral: "Нейтрально",
  negative: "Негативно",
  yes: "Да",
  no: "Нет",
  partial: "Частично",
  unknown: "Не определено",
  operator: "Оператор",
  client: "Клиент",
};

const legacyAssessmentLabels = { positive: "Доволен", neutral: "Нейтрально", negative: "Недоволен", unknown: "Не определено" };

const CALLS = ["звонок", "звонка", "звонков"];
const REPORTS = ["отчёт", "отчёта", "отчётов"];
const CONVERSATIONS = ["разговор", "разговора", "разговоров"];
const PEOPLE = ["человек", "человека", "человек"];

const evidenceRoles = new Map([
  ["operator", labels.operator],
  ["client", labels.client],
  ["unknown", "Говорящий"],
]);

const legacyEmotionLabels = {
  neutral: "Спокойствие",
  happy: "Позитив",
  positive: "Позитив",
  other: "Другая категория",
  angry: "Раздражение",
  sad: "Грусть",
  fearful: "Тревога",
  disgusted: "Недовольство",
  surprised: "Удивление",
};

const nodes = {
  form: document.querySelector("#filterForm"),
  dateFrom: document.querySelector("#dateFrom"),
  dateTo: document.querySelector("#dateTo"),
  operator: document.querySelector("#operatorSelect"),
  satisfaction: document.querySelector("#satisfactionSelect"),
  resolution: document.querySelector("#resolutionSelect"),
  review: document.querySelector("#reviewSelect"),
  sort: document.querySelector("#sortSelect"),
  search: document.querySelector("#callSearch"),
  journal: document.querySelector("#callJournal"),
  operators: document.querySelector("#operatorBoard"),
  pagination: document.querySelector("#pagination"),
  dialog: document.querySelector("#reportDialog"),
  reportContent: document.querySelector("#reportContent"),
  downloadPdf: document.querySelector("#downloadPdf"),
  toast: document.querySelector("#toast"),
};

const customSelects = [...document.querySelectorAll("[data-custom-select]")].map(setupCustomSelect);
let dashboardEnabled = false;
let dashboardEpoch = 0;
let eventSource = null;
let liveConnected = false;
let liveDirty = false;
let liveTimer = null;

initializeDates();
const navigation = createNavigation({ document, window });
const datePickers = [...document.querySelectorAll("[data-date-picker]")].map((control) => createDatePicker(control, { document, window }));

nodes.form.addEventListener("submit", (event) => {
  event.preventDefault();
  readFilters();
  state.page = 1;
  refresh();
});

document.querySelector("#resetFilters").addEventListener("click", () => {
  initializeDates();
  datePickers.forEach((picker) => { picker.close(); picker.sync(); });
  setCustomSelectValue(nodes.operator, "");
  setCustomSelectValue(nodes.satisfaction, "");
  setCustomSelectValue(nodes.resolution, "");
  setCustomSelectValue(nodes.review, "");
  setCustomSelectValue(nodes.sort, "asc");
  nodes.search.value = "";
  readFilters();
  state.page = 1;
  refresh();
});

const criteriaDialog = document.querySelector("#criteriaDialog");
let criteriaReturnFocus = document.querySelector("#menuToggle");
criteriaDialog.addEventListener("close", () => criteriaReturnFocus.focus());
for (const id of ["openCriteria", "openDashboardCriteria"]) {
  document.querySelector(`#${id}`).addEventListener("click", () => {
    criteriaReturnFocus = document.querySelector(id === "openCriteria" ? "#menuToggle" : `#${id}`);
    criteriaDialog.showModal();
  });
}
for (const id of ["closeCriteria", "closeCriteriaBottom"]) {
  document.querySelector(`#${id}`).addEventListener("click", () => criteriaDialog.close());
}
criteriaDialog.addEventListener("click", (event) => {
  if (event.target === criteriaDialog) criteriaDialog.close();
});

document.querySelector("#closeReport").addEventListener("click", closeReport);
document.querySelector("#closeReportBottom").addEventListener("click", closeReport);
nodes.dialog.addEventListener("close", () => {
  if (!nodes.dialog.open) resetReportView();
});
document.querySelector("#reportCurrent").addEventListener("click", () => selectReportVersion("current"));
document.querySelector("#reportLegacy").addEventListener("click", () => selectReportVersion("legacy"));
nodes.reportContent.addEventListener("click", navigateToEvidence);
nodes.dialog.addEventListener("click", (event) => {
  if (event.target === nodes.dialog) closeReport();
});

nodes.journal.addEventListener("click", (event) => {
  const button = event.target.closest("[data-call-id]");
  if (button) openReport(button.dataset.callId);
});

nodes.pagination.addEventListener("click", (event) => {
  const button = event.target.closest("[data-page]");
  if (!button) return;
  state.page = Number(button.dataset.page);
  refresh({ keepOperators: true });
});

document.addEventListener("click", (event) => {
  customSelects.forEach((select) => {
    if (!select.control.contains(event.target)) closeCustomSelect(select);
  });
});

document.querySelector("#syncStatus").addEventListener("click", () => {
  showToast(document.querySelector("#syncStatus").title || "Синхронизация ещё не запускалась");
});

window.setInterval(pollSyncStatus, 10000);
document.addEventListener("visibilitychange", () => {
  if (document.hidden) stopLiveUpdates();
  else {
    startLiveUpdates();
    scheduleLiveRefresh();
  }
});
window.addEventListener("pagehide", stopLiveUpdates);
window.addEventListener("pageshow", () => {
  startLiveUpdates();
});

function startLiveUpdates() {
  if (!dashboardEnabled || document.hidden || eventSource || !window.EventSource) return;
  eventSource = new EventSource("/api/dashboard/events");
  eventSource.addEventListener("open", () => {
    liveConnected = true;
  });
  eventSource.addEventListener("error", () => {
    liveConnected = false;
    if (dashboardEnabled) access.verifySession();
  });
  eventSource.addEventListener("dashboard-changed", () => scheduleLiveRefresh());
}

function stopLiveUpdates() {
  eventSource?.close();
  eventSource = null;
  liveConnected = false;
  window.clearTimeout(liveTimer);
  liveTimer = null;
}

function scheduleLiveRefresh(delay = 250) {
  if (!dashboardEnabled) return;
  liveDirty = true;
  if (document.hidden || liveTimer !== null) return;
  liveTimer = window.setTimeout(() => {
    liveTimer = null;
    if (document.hidden || !liveDirty || state.controller) return;
    liveDirty = false;
    refresh({ background: true });
  }, delay);
}

function setupCustomSelect(control) {
  const select = {
    control,
    input: control.querySelector('input[type="hidden"]'),
    trigger: control.querySelector("[aria-haspopup='listbox']"),
    menu: control.querySelector("[role='listbox']"),
    value: control.querySelector(".custom-select-trigger > span:first-child"),
  };
  select.trigger.addEventListener("click", () => {
    if (select.menu.hidden) openCustomSelect(select);
    else closeCustomSelect(select);
  });
  select.trigger.addEventListener("keydown", (event) => {
    if (!["Enter", " ", "ArrowDown", "ArrowUp"].includes(event.key)) return;
    event.preventDefault();
    openCustomSelect(select, event.key === "ArrowUp" ? -1 : 1);
  });
  select.menu.addEventListener("click", (event) => {
    const option = event.target.closest("[data-select-value]");
    if (!option) return;
    setCustomSelectValue(select.input, option.dataset.selectValue);
    closeCustomSelect(select, { restoreFocus: true });
  });
  select.menu.addEventListener("keydown", (event) => {
    const options = customSelectOptions(select);
    const current = Math.max(options.indexOf(document.activeElement), 0);
    if (event.key === "Escape") {
      event.preventDefault();
      closeCustomSelect(select, { restoreFocus: true });
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const direction = event.key === "ArrowDown" ? 1 : -1;
      options[(current + direction + options.length) % options.length].focus();
    } else if (event.key === "Home" || event.key === "End") {
      event.preventDefault();
      options[event.key === "Home" ? 0 : options.length - 1].focus();
    }
  });
  control.addEventListener("focusout", (event) => {
    if (!control.contains(event.relatedTarget)) closeCustomSelect(select);
  });
  return select;
}

function openCustomSelect(select, focusDirection = 0) {
  customSelects.forEach((item) => {
    if (item !== select) closeCustomSelect(item);
  });
  select.menu.hidden = false;
  select.trigger.setAttribute("aria-expanded", "true");
  select.control.classList.add("is-open");
  if (focusDirection === 0) return;
  const options = customSelectOptions(select);
  const selectedIndex = Math.max(
    options.findIndex((option) => option.dataset.selectValue === select.input.value),
    0,
  );
  options[focusDirection < 0 ? options.length - 1 : selectedIndex].focus();
}

function closeCustomSelect(select, { restoreFocus = false } = {}) {
  select.menu.hidden = true;
  select.trigger.setAttribute("aria-expanded", "false");
  select.control.classList.remove("is-open");
  if (restoreFocus) select.trigger.focus();
}

function setCustomSelectValue(input, value) {
  const select = customSelects.find((item) => item.input === input);
  if (!select) return;
  const options = customSelectOptions(select);
  const selected = options.find((option) => option.dataset.selectValue === value) || options[0];
  if (!selected) return;
  input.value = selected.dataset.selectValue;
  select.value.textContent = selected.textContent;
  options.forEach((option) => option.setAttribute("aria-selected", String(option === selected)));
}

function setCustomSelectOptions(input, options, selectedValue) {
  const select = customSelects.find((item) => item.input === input);
  if (!select) return;
  select.menu.innerHTML = options
    .map(
      (option) =>
        `<button type="button" role="option" data-select-value="${escapeHtml(option.value)}" aria-selected="false">${escapeHtml(option.label)}</button>`,
    )
    .join("");
  setCustomSelectValue(input, selectedValue);
}

function customSelectOptions(select) {
  return [...select.menu.querySelectorAll("[data-select-value]")];
}

async function pollSyncStatus() {
  if (!dashboardEnabled || document.hidden) return;
  const epoch = dashboardEpoch;
  if (!liveConnected) {
    scheduleLiveRefresh();
    return;
  }
  try {
    const sync = await requestJson("/api/sync/status");
    if (dashboardEnabled && epoch === dashboardEpoch) renderSync(sync);
  } catch {
    return;
  }
}

async function refresh({ keepOperators = false, background = false } = {}) {
  if (!dashboardEnabled) return;
  if (background && state.controller) {
    scheduleLiveRefresh();
    return;
  }
  if (state.controller) state.controller.abort();
  const controller = new AbortController();
  state.controller = controller;
  if (!background) renderLoading();
  let retryDelay = 250;
  try {
    const filterParams = buildParams();
    const callParams = buildParams({ includePage: true });
    const operatorParams = buildParams({ includeOperator: false });
    const requests = [
      requestJson(`/api/dashboard/summary?${filterParams}`, controller.signal),
      keepOperators
        ? Promise.resolve(state.operators)
        : requestJson(`/api/operators?${operatorParams}`, controller.signal),
      requestJson(`/api/calls?${callParams}`, controller.signal),
      requestJson("/api/sync/status", controller.signal),
    ];
    const [summary, operators, calls, sync] = await Promise.all(requests);
    if (controller.signal.aborted) return;
    if (state.reportVersion === "legacy" && summary.report_version !== "legacy") throw new Error("Сервер не подтвердил источник старых отчётов. Обновите страницу или обратитесь к администратору.");
    state.summary = summary;
    state.operators = operators;
    state.calls = calls.items;
    state.totalItems = calls.total_items;
    renderSummary();
    renderOperators();
    renderCalls();
    renderPagination();
    renderSync(sync);
  } catch (error) {
    if (["AbortError", "AccessChanged"].includes(error.name)) return;
    if (background) {
      liveDirty = true;
      retryDelay = 5000;
    } else {
      renderError(error.message);
      showToast(error.message);
    }
  } finally {
    if (state.controller === controller) {
      state.controller = null;
      if (liveDirty) scheduleLiveRefresh(retryDelay);
    }
  }
}

function buildParams({ includePage = false, includeOperator = true } = {}) {
  const params = new URLSearchParams();
  params.set("report_version", state.reportVersion);
  if (state.filters.dateFrom) params.set("date_from", state.filters.dateFrom);
  if (state.filters.dateTo) params.set("date_to", state.filters.dateTo);
  if (includeOperator && state.filters.operatorExtension) {
    params.set("operator_extension", state.filters.operatorExtension);
  }
  if (state.filters.satisfaction) params.set("satisfaction", state.filters.satisfaction);
  if (state.filters.resolution) params.set("question_resolved", state.filters.resolution);
  if (state.filters.needsReview) params.set("needs_review", state.filters.needsReview);
  if (state.filters.query) params.set("query", state.filters.query);
  if (includePage) {
    params.set("page", String(state.page));
    params.set("page_size", String(state.pageSize));
    params.set("sort", state.filters.sort);
  }
  return params.toString();
}

function readFilters() {
  state.filters = {
    dateFrom: nodes.dateFrom.value,
    dateTo: nodes.dateTo.value,
    operatorExtension: nodes.operator.value,
    satisfaction: nodes.satisfaction.value,
    resolution: nodes.resolution.value,
    needsReview: nodes.review.value,
    sort: nodes.sort.value,
    query: nodes.search.value.trim(),
  };
}

function initializeDates() {
  const today = new Date();
  const start = new Date(today);
  start.setDate(start.getDate() - 29);
  nodes.dateFrom.value = toDateInput(start);
  nodes.dateTo.value = toDateInput(today);
  readFilters();
}

function renderSummary() {
  const summary = state.summary;
  const total = summary.total_calls;
  const satisfaction = summary.satisfaction || {};
  const compatible = ["positive", "neutral", "negative", "unknown"].every((key) => Number.isFinite(satisfaction[key]))
    && Number.isFinite(summary.needs_review_calls);
  const resolution = summary.resolution || { yes: 0, partial: 0, no: 0, unknown: 0 };
  document.querySelector("#contractNotice").hidden = compatible;
  for (const id of ["satisfactionTrigger", "reviewTrigger"]) {
    const trigger = document.querySelector(`#${id}`);
    trigger.disabled = !compatible;
    trigger.title = compatible ? "" : "Фильтр появится после обновления формата отчётов на сервере";
  }
  setText("heroTotal", total);
  setText("metricTotal", total);
  setText("metricResolved", `${percent(summary.resolved_calls, total)}%`);
  setText("metricResolvedCount", plural(summary.resolved_calls || 0, CONVERSATIONS));
  setText("metricDuration", formatDuration(summary.average_duration_seconds));
  setText("metricAttention", compatible ? summary.attention_calls : "—");
  setText("qualityCount", plural(total, REPORTS));
  for (const [key, suffix, description] of [
    ["positive", "Good", state.reportVersion === "legacy" ? "клиент доволен" : "позитивный фон"],
    ["neutral", "Neutral", state.reportVersion === "legacy" ? "нейтральная оценка" : "нейтральный фон"],
    ["negative", "Bad", state.reportVersion === "legacy" ? "клиент недоволен" : "негативный фон"],
    ["unknown", "Unknown", "не определено"],
  ]) {
    setText(`count${suffix}`, compatible ? satisfaction[key] : "—");
    setText(`percent${suffix}`, compatible ? `${percent(satisfaction[key], total)}%` : "—");
    setText(`quality${suffix}`, compatible ? `${percent(satisfaction[key], total)}% ${description}` : `— ${description}`);
  }
  setText("resolutionCount", plural(total, REPORTS));
  for (const key of ["yes", "partial", "no", "unknown"]) {
    const suffix = key[0].toUpperCase() + key.slice(1);
    setText(`resolution${suffix}`, resolution[key]);
    setText(`resolution${suffix}Percent`, `${percent(resolution[key], total)}%`);
  }
  document.querySelectorAll(".quality-ribbon:not(.compact)").forEach((ribbon) => {
    ribbon.hidden = !compatible || total === 0;
    for (const [key, share] of [["positive", "good"], ["neutral", "neutral"], ["negative", "bad"], ["unknown", "unknown"]]) {
      ribbon.style.setProperty(`--${share}-share`, `${compatible ? satisfaction[key] : 0}fr`);
    }
  });
  setText("activePeriod", `${formatDate(state.filters.dateFrom)} — ${formatDate(state.filters.dateTo)}`);
}

function renderOperators() {
  setText("operatorCount", plural(state.operators.length, PEOPLE));
  const selected = nodes.operator.value;
  const options = [
    { value: "", label: "Все операторы" },
    ...state.operators.map((operator) => ({
      value: operator.operator_extension,
      label: `${operator.operator_name} · ${operator.operator_extension}`,
    })),
  ];
  if (selected && !state.operators.some((operator) => operator.operator_extension === selected)) {
    options.push({ value: selected, label: `Выбранный оператор · ${selected}` });
  }
  setCustomSelectOptions(nodes.operator, options, selected);
  if (!state.operators.length) {
    nodes.operators.innerHTML = '<div class="empty">Нет данных за выбранный период.</div>';
    return;
  }
  nodes.operators.innerHTML = state.operators
    .map(
      (operator, index) => `
        <button class="operator" type="button" data-operator-extension="${escapeHtml(operator.operator_extension)}">
          <span class="operator-rank">${String(index + 1).padStart(2, "0")}</span>
          <span><strong>${escapeHtml(operator.operator_name)}</strong><small>Внутренний ${escapeHtml(operator.operator_extension)}</small></span>
          <span class="operator-score resolved" title="Доля обращений этого оператора с результатом «Да»">${operator.resolved_percent}%</span>
        </button>`,
    )
    .join("");
  nodes.operators.querySelectorAll("[data-operator-extension]").forEach((button) => {
    button.addEventListener("click", () => {
      setCustomSelectValue(nodes.operator, button.dataset.operatorExtension);
      readFilters();
      state.page = 1;
      refresh({ keepOperators: true });
    });
  });
}

function renderCalls() {
  setText("journalCount", plural(state.totalItems, CALLS));
  if (!state.calls.length) {
    nodes.journal.innerHTML = '<tr><td colspan="9"><div class="empty">За выбранный период готовых отчётов нет.</div></td></tr>';
    return;
  }
  nodes.journal.innerHTML = state.calls
    .map(
      (call) => `
        <tr>
          <td>${formatDateTime(call.started_at)}</td>
          <td class="id">${escapeHtml(call.call_id)}</td>
          <td class="person"><strong>${escapeHtml(call.operator_name || "—")}</strong><small>Внутренний ${escapeHtml(call.operator_extension || "—")}</small></td>
          <td class="person"><strong>${escapeHtml(callerName(call.caller_name))}</strong></td>
          <td>${escapeHtml(call.summary || "")}</td>
          <td class="id">${formatDuration(call.duration_seconds)}</td>
          <td>${renderCallAssessment(call)}</td>
          <td><span class="pill resolution ${resolutionValue(call.question_resolved)}">${labels[resolutionValue(call.question_resolved)]}</span></td>
          <td><button class="report-link" type="button" data-call-id="${escapeHtml(call.call_id)}">Открыть →</button></td>
        </tr>`,
    )
    .join("");
}

function renderPagination() {
  const pages = Math.ceil(state.totalItems / state.pageSize);
  nodes.pagination.hidden = pages <= 1;
  if (pages <= 1) return;
  nodes.pagination.innerHTML = `
    <button class="button ghost" type="button" data-page="${state.page - 1}" ${state.page === 1 ? "disabled" : ""}>Назад</button>
    <span>Страница ${state.page} из ${pages}</span>
    <button class="button ghost" type="button" data-page="${state.page + 1}" ${state.page === pages ? "disabled" : ""}>Далее</button>`;
}

function renderSync(sync) {
  const button = document.querySelector("#syncStatus");
  const processing = sync.processing || {};
  const storage = sync.storage || {};
  const pending = Number(processing.pending || 0);
  const running = Number(processing.running || 0);
  const active = pending + running;
  const processingText = `Готово: ${processing.done || 0}; ожидают: ${pending}; обрабатываются: ${running}; ошибок: ${processing.failed || 0}`;
  const storageText = renderStorageStatus(storage);
  if (sync.status === "never") {
    button.textContent = active ? `Очередь: ${active}` : "Синхронизация не запускалась";
    button.title = `${processingText}. ${storageText}`;
    button.classList.toggle("failed", ["critical", "full"].includes(storage.state));
    return;
  }
  const stamp = sync.finished_at || sync.started_at;
  if (active) {
    button.textContent = `Очередь: ${active}`;
  } else if (sync.status === "running") {
    button.textContent = "Получение звонков";
  } else if (sync.status === "failed") {
    button.textContent = "Синхронизация прервана";
  } else {
    button.textContent = `Обновлено ${formatDateTime(stamp)}`;
  }
  const runText = `Последний запуск: найдено ${sync.discovered}; загружено ${sync.queued}; пропущено ${sync.skipped}; ошибок ${sync.failed}`;
  button.title = `${processingText}. ${runText}. ${storageText}`;
  button.classList.toggle(
    "failed",
    sync.status === "failed" || ["critical", "full"].includes(storage.state),
  );
}

function renderStorageStatus(storage = {}) {
  const free = formatGiB(storage.free_bytes);
  const total = formatGiB(storage.total_bytes);
  if (storage.state === "full") return `Архив записей заполнен: свободно ${free} из ${total}`;
  if (storage.state === "critical") return `Критически мало места в архиве: ${free} из ${total}`;
  if (storage.state === "warning") return `Мало места в архиве записей: ${free} из ${total}`;
  return `Архив записей: свободно ${free} из ${total}`;
}

async function openReport(callId) {
  if (!dashboardEnabled) return;
  resetReportView();
  state.selectedCallId = callId;
  nodes.reportContent.innerHTML = '<div class="empty">Загрузка отчёта…</div>';
  nodes.dialog.showModal();
  await loadReportVersion(state.reportVersion, { initial: true });
}

function renderReportVersionStatus(message) {
  document.querySelector("#reportVersionControl").hidden = !reportView.hasLegacy;
  document.querySelector("#reportCurrent").setAttribute("aria-pressed", String(reportView.active === "current"));
  document.querySelector("#reportLegacy").setAttribute("aria-pressed", String(reportView.active === "legacy"));
  nodes.reportContent.setAttribute("aria-busy", String(reportView.loading));
  const stamp = reportView.metadata?.[`${reportView.active}_generated_at`];
  document.querySelector("#reportVersionStatus").textContent = message ?? (reportView.hasLegacy
    ? `${reportView.active === "current" ? "Текущий отчёт" : "Старый отчёт"}${stamp ? ` · ${formatDateTime(stamp)}` : ""}` : "");
  if (reportView.loaded && !reportView.loading && state.selectedCallId) {
    nodes.downloadPdf.href = `/api/calls/${encodeURIComponent(state.selectedCallId)}/report.pdf${reportView.active === "legacy" ? "?version=legacy" : "?version=current"}`;
    nodes.downloadPdf.removeAttribute("aria-disabled");
    nodes.downloadPdf.removeAttribute("tabindex");
  } else {
    nodes.downloadPdf.removeAttribute("href");
    nodes.downloadPdf.setAttribute("aria-disabled", "true");
    nodes.downloadPdf.setAttribute("tabindex", "-1");
  }
}

async function selectReportVersion(version) {
  if (!dashboardEnabled || !nodes.dialog.open || !state.selectedCallId || !reportView.hasLegacy || !["current", "legacy"].includes(version)) return;
  if (version === reportView.active && reportView.loaded) {
    reportView.controller?.abort();
    reportView.requestId++;
    reportView.loading = false;
    document.querySelector("#reportVersionStatus").classList.remove("is-error");
    renderReportVersionStatus();
    return;
  }
  await loadReportVersion(version);
}

async function loadReportVersion(version, { initial = false } = {}) {
  reportView.controller?.abort();
  const controller = new AbortController();
  reportView.controller = controller;
  const ticket = ++reportView.requestId;
  const callId = state.selectedCallId;
  const epoch = dashboardEpoch;
  const relevant = () => dashboardEnabled && nodes.dialog.open && epoch === dashboardEpoch && state.selectedCallId === callId && ticket === reportView.requestId;
  reportView.loading = true;
  document.querySelector("#reportVersionStatus").classList.remove("is-error");
  renderReportVersionStatus(`Загрузка ${version === "legacy" ? "старого" : "текущего"} отчёта…`);
  try {
    const report = version === "legacy" && reportView.embeddedLegacy
      ? reportView.embeddedLegacy
      : await requestJson(`/api/calls/${encodeURIComponent(callId)}/report${initial && version === "current" ? "" : `?version=${version}`}`, controller.signal);
    if (!relevant()) return;
    if (!report || typeof report !== "object" || Array.isArray(report)) throw new Error("Не удалось прочитать отчёт.");
    const activeVersion = report.report_versions?.active_version || report.report_versions?.active;
    if (activeVersion && activeVersion !== version) throw new Error("Сервер вернул другую версию отчёта. Повторите попытку.");
    if (initial) {
      reportView.hasLegacy = report.report_versions?.has_legacy === true;
      reportView.metadata = report.report_versions || null;
      reportView.embeddedLegacy = report.legacy_report && typeof report.legacy_report === "object" && !Array.isArray(report.legacy_report) ? report.legacy_report : null;
    } else if (report.report_versions) {
      reportView.metadata = { ...reportView.metadata, ...report.report_versions };
      if (Object.hasOwn(report.report_versions, "has_legacy")) reportView.hasLegacy = report.report_versions.has_legacy === true;
    }
    renderReport(report, { preserveAudio: reportView.loaded, legacy: version === "legacy" });
    reportView.active = version;
    reportView.loaded = true;
    reportView.loading = false;
    renderReportVersionStatus();
  } catch (error) {
    if (!relevant() || ["AccessChanged", "AbortError"].includes(error.name)) return;
    reportView.loading = false;
    document.querySelector("#reportVersionStatus").classList.add("is-error");
    if (!reportView.loaded) nodes.reportContent.innerHTML = `<div class="error">${escapeHtml(error.message)}</div>`;
    renderReportVersionStatus(error.message);
  }
}

function renderReport(report, { preserveAudio = false, legacy = false } = {}) {
  const call = report.call || {};
  const caller = report.caller || {};
  const operator = report.operator || {};
  const analysis = report.analysis || {};
  const compatible = report.schema_version === 2;
  const emotional = analysis.emotional_assessment || {};
  const tone = emotionalValue(emotional.value);
  const legacyTone = legacySatisfactionValue(analysis);
  const resolution = resolutionValue(analysis.question_resolved?.value);
  const review = reviewStatus(analysis.question_resolved?.confidence, emotional.confidence);
  const transcript = Array.isArray(report.transcript?.segments) ? report.transcript.segments : [];
  const evidenceSegments = !legacy && compatible ? transcript : [];
  const toneEvidence = reportEvidenceItems(emotional.evidence, evidenceSegments, { callerOnly: true });
  const factEvidence = reportEvidenceItems(analysis.question_resolved?.evidence, evidenceSegments, { callerOnly: false });
  const linkedTurns = new Set([...toneEvidence, ...factEvidence].map((item) => item.segmentIndex).filter(Number.isInteger));
  document.querySelector("#reportTitle").textContent = `Звонок ${call.id || ""}`;
  const current = compatible && !legacy;
  const metadata = `<section class="report-meta">
      ${meta("Оператор", `${operator.name || "—"} · ID ${operator.id || "—"} · ${operator.extension || "—"}`)}
      ${meta("Заявитель / владелец записи", callerName(caller.name))}
      ${meta("Дата", formatDateTime(call.started_at))}
      ${meta("Длительность", formatDuration(call.duration_seconds))}
      ${current ? "" : meta("Файл", (call.recording_filenames || []).join(", ") || "—")}
      ${current ? "" : meta("Очередь", `${call.queue?.name || "—"} · ${call.queue?.extension || "—"}`)}
    </section>`;
  const assessments = compatible ? `<section class="outcome-grid" aria-label="Результат и эмоциональная оценка">
    ${outcome("Эмоциональный окрас диалога", labels[tone], tone, toneEvidence, emotional.overall)}
    ${outcome("Вопрос решён", labels[resolution], `resolution ${resolution}`, factEvidence)}
  </section>` : renderHistoricalAssessments(legacyTone, resolution);
  const reviewTag = compatible ? renderReview(review) : "";
  const intro = current ? reviewTag + assessments : "";
  const html = `
    ${current ? "" : reviewTag + metadata + assessments}
    <section class="report-section"><h3>Итог разговора</h3><p>${escapeHtml(analysis.summary || "Нет данных")}</p></section>
    ${compatible ? renderKeyPoints(analysis.key_points) : ""}
    ${current ? metadata : ""}
    ${!compatible ? `<section class="report-section emotion-section">
      <h3>Эмоциональный окрас</h3>
      <p class="emotion-overall">${escapeHtml(emotional.overall || "Эмоциональный окрас не определён")}</p>
      <div class="emotion-grid">
        ${renderLegacyEmotionRole("Клиент", emotional.client_emotions)}
        ${renderLegacyEmotionRole("Оператор", emotional.operator_emotions)}
      </div>
    </section>` : ""}
    <section class="report-section"><h3>Расшифровка</h3>${renderTranscript(transcript, linkedTurns)}</section>`;
  const player = nodes.reportContent.querySelector(".recording-player");
  const audio = player?.querySelector("audio");
  const body = nodes.reportContent.querySelector("[data-report-body]");
  const sameAudio = !report.audio || (audio ? report.audio.available && audio.getAttribute("src") === report.audio.url : !report.audio.available);
  if (preserveAudio && player && body && sameAudio) {
    const introNode = nodes.reportContent.querySelector("[data-report-intro]");
    if (introNode) introNode.innerHTML = intro;
    body.innerHTML = html;
  } else {
    audio?.pause();
    nodes.reportContent.innerHTML = `<div data-report-intro>${intro}</div>${renderAudioPlayer(report.audio ?? reportView.audio ?? {})}<div data-report-body>${html}</div>`;
    initializeAudioPlayer();
  }
  nodes.reportContent.scrollTop = 0;
  if (report.audio) reportView.audio = report.audio;
}

function renderKeyPoints(points) {
  return Array.isArray(points) && points.length
    ? `<section class="report-section"><h3>Ключевые моменты</h3><ul>${points.map((point) => `<li>${escapeHtml(point)}</li>`).join("")}</ul></section>` : "";
}

function renderHistoricalAssessments(satisfactionTone, resolution) {
  return `<section class="outcome-grid" aria-label="Результат и оценка клиента">
    ${legacyOutcome("Оценка клиента", legacyAssessmentLabels[satisfactionTone] || "Не определено", satisfactionTone)}
    ${legacyOutcome("Вопрос решён", labels[resolution] || "Не определено", `resolution ${resolution}`)}
  </section>`;
}

function legacySatisfactionValue(analysis) {
  const raw = analysis.client_satisfaction?.value || analysis.satisfaction || "unknown";
  if (raw === "satisfied" || raw === "positive") return "positive";
  if (raw === "dissatisfied" || raw === "negative") return "negative";
  if (raw === "neutral") return "neutral";
  return "unknown";
}

function legacyOutcome(label, value, className) {
  return `<article class="outcome-card"><span>${label}</span><strong class="pill ${className}">${escapeHtml(value)}</strong></article>`;
}

function renderAudioPlayer(audio = {}) {
  if (!audio.available) {
    return '<section class="recording-player unavailable"><div><h3>Запись разговора</h3><p>Запись готовится. Она появится после архивирования.</p></div></section>';
  }
  return `<section class="recording-player">
    <div><h3>Запись разговора</h3><p>Архивная запись звонка</p></div>
    <div class="audio-player" data-audio-player>
      <audio preload="metadata" src="${escapeHtml(audio.url)}"></audio>
      <div class="audio-controls">
        <button class="audio-toggle" type="button" data-audio-toggle aria-label="Воспроизвести"><span data-audio-icon aria-hidden="true">▶</span></button>
        <input class="audio-progress" type="range" min="0" max="0" step="0.1" value="0" data-audio-progress aria-label="Позиция записи" />
        <span class="audio-time"><span data-audio-current>0:00</span><span aria-hidden="true">/</span><span data-audio-duration>0:00</span></span>
        <label class="audio-volume"><span>Громкость</span><input type="range" min="0" max="1" step="0.05" value="1" data-audio-volume /></label>
      </div>
    </div>
  </section>`;
}

function initializeAudioPlayer() {
  const player = nodes.reportContent.querySelector("[data-audio-player]");
  if (!player) return;
  const audio = player.querySelector("audio");
  const toggle = player.querySelector("[data-audio-toggle]");
  const icon = player.querySelector("[data-audio-icon]");
  const progress = player.querySelector("[data-audio-progress]");
  const current = player.querySelector("[data-audio-current]");
  const duration = player.querySelector("[data-audio-duration]");
  const volume = player.querySelector("[data-audio-volume]");
  audio.addEventListener("error", () => access.verifySession());

  const renderState = () => {
    const length = Number.isFinite(audio.duration) ? audio.duration : 0;
    progress.max = String(length);
    progress.value = String(Math.min(audio.currentTime, length));
    current.textContent = formatMediaTime(audio.currentTime);
    duration.textContent = formatMediaTime(length);
    const playing = !audio.paused && !audio.ended;
    icon.textContent = playing ? "Ⅱ" : "▶";
    toggle.setAttribute("aria-label", playing ? "Пауза" : "Воспроизвести");
    player.classList.toggle("is-playing", playing);
  };

  toggle.addEventListener("click", async () => {
    if (audio.paused || audio.ended) {
      await audio.play().catch(() => showToast("Не удалось воспроизвести запись"));
    } else {
      audio.pause();
    }
  });
  progress.addEventListener("input", () => {
    audio.currentTime = Number(progress.value);
  });
  volume.addEventListener("input", () => {
    audio.volume = Number(volume.value);
  });
  for (const eventName of ["loadedmetadata", "durationchange", "timeupdate", "play", "pause", "ended"]) {
    audio.addEventListener(eventName, renderState);
  }
  renderState();
}

function utteranceTime(value) {
  return Number.isFinite(value) && value >= 0 ? formatDuration(Math.floor(value)) : "—";
}

function reportEvidenceItems(evidence, segments, { callerOnly }) {
  if (!Array.isArray(evidence) || !evidence.length) return [];
  const sources = new Map();
  for (const [segmentIndex, segment] of segments.entries()) {
    if (!segment) continue;
    const { speaker, start_seconds: start, end_seconds: end } = segment;
    const role = evidenceRoles.get(speaker);
    if (!role || (callerOnly && speaker !== "client")) continue;
    if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || end < start) continue;
    const left = utteranceTime(start);
    const right = utteranceTime(end);
    const key = `[${left}-${right}] ${role}`;
    sources.set(key, sources.has(key) ? null : { segmentIndex, role, interval: `${left}–${right}`, quote: segment.text });
  }
  const items = [];
  const seenSegments = new Set();
  for (const item of evidence) {
    const text = String(item);
    const delimiter = text.indexOf(": ");
    if (delimiter < 0) {
      items.push({ fact: text });
      continue;
    }
    const source = sources.get(text.slice(0, delimiter));
    const fact = text.slice(delimiter + 2);
    if (source && fact.trim() && typeof source.quote === "string" && source.quote.trim()) {
      if (seenSegments.has(source.segmentIndex)) continue;
      seenSegments.add(source.segmentIndex);
      items.push({ ...source, fact });
    } else {
      items.push({ fact: text });
    }
  }
  return items;
}

function navigateToEvidence(event) {
  if (!nodes.dialog.open || event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  const link = event.target.closest("a.evidence-link");
  const row = link?.hash && nodes.reportContent.querySelector(link.hash);
  if (!row) return;
  event.preventDefault();
  nodes.reportContent.querySelector(".is-evidence-target")?.classList.remove("is-evidence-target");
  row.classList.add("is-evidence-target");
  row.focus({ preventScroll: true });
  row.scrollIntoView({ block: "center" });
  const audio = nodes.reportContent.querySelector("audio");
  if (audio) {
    audio.pause();
    audio.currentTime = Number(row.dataset.startSeconds);
  }
}

function renderTranscript(segments, linkedTurns = new Set()) {
  const ends = { operator: -Infinity, client: -Infinity };
  const rows = segments.map((segment, index) => ({ segment, index }))
    .filter(({ segment }) => segment && typeof segment === "object")
    .sort((a, b) => a.segment.start_seconds - b.segment.start_seconds)
    .map(({ segment, index }) => {
      const { speaker, start_seconds: start, end_seconds: end } = segment;
      const known = speaker === "operator" || speaker === "client";
      let note = known ? "" : "Роль не определена";
      if (known && Number.isFinite(start) && Number.isFinite(end) && end > start) {
        if (start < ends[speaker === "client" ? "operator" : "client"]) note = "Интервалы пересекаются";
        ends[speaker] = Math.max(ends[speaker], end);
      }
      const content = `<span class="utterance-time">${utteranceTime(start)}–${utteranceTime(end)}</span>${note ? `<small>${note}</small>` : ""}<p>${escapeHtml(segment.text || "")}</p>`;
      const anchor = linkedTurns.has(index) ? ` id="report-turn-${index}" tabindex="-1" data-start-seconds="${start}"` : "";
      if (!known) return `<tr${anchor}><td colspan="2">${content}</td></tr>`;
      return speaker === "operator"
        ? `<tr${anchor}><td>${content}</td><td></td></tr>`
        : `<tr${anchor}><td></td><td>${content}</td></tr>`;
    });
  if (!rows.length) return '<div class="empty">Расшифровка отсутствует.</div>';
  return `<table class="transcript-table" aria-label="Расшифровка"><thead><tr><th scope="col">Оператор</th><th scope="col">Клиент</th></tr></thead><tbody>${rows.join("")}</tbody></table>`;
}

function renderLegacyEmotionRole(title, emotions = []) {
  const values = (Array.isArray(emotions) ? emotions : []).map((value) =>
    legacyEmotionLabels[String(value || "").trim().toLowerCase()] || String(value || "Не определён")
  );
  const tags = values.length
    ? [...new Set(values)].map((value) => `<span class="emotion-tag">${escapeHtml(value)}</span>`).join("")
    : '<span class="emotion-tag muted">Не определён</span>';
  return `<article class="emotion-role"><strong>${title}</strong><div class="emotion-tags">${tags}</div></article>`;
}

function meta(label, value) {
  return `<div><span>${label}</span><strong>${escapeHtml(String(value))}</strong></div>`;
}

function renderEvidenceItem({ segmentIndex, role, interval, fact, quote }) {
  if (segmentIndex === undefined) return `<li>${escapeHtml(fact)}</li>`;
  return `<li>
    <div class="evidence-location">
      <a class="evidence-link" href="#report-turn-${segmentIndex}" aria-label="Перейти к реплике: ${interval}, ${role}">${interval}</a>
      <span>${role}</span>
    </div>
    <blockquote class="evidence-quote">«${escapeHtml(quote)}»</blockquote>
  </li>`;
}

function outcome(label, value, className, evidence, description = "") {
  const basis = evidence.length
    ? `<ul>${evidence.map(renderEvidenceItem).join("")}</ul>`
    : '<p>Основания не указаны.</p>';
  return `<article class="outcome-card"><span>${label}</span><strong class="pill ${className}">${escapeHtml(value)}</strong>
    <div class="assessment-evidence"><strong>Основания</strong>${basis}</div>
    ${description ? `<p class="tone-summary">${escapeHtml(description)}</p>` : ""}
  </article>`;
}

function validConfidence(value) {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 1;
}

function reviewStatus(resolutionConfidence, emotionalConfidence) {
  const available = validConfidence(resolutionConfidence) && validConfidence(emotionalConfidence);
  const confidence = available ? Math.min(resolutionConfidence, emotionalConfidence) : null;
  return { available, confidence, needsReview: available && confidence < .60 };
}

function renderReview(review) {
  return review.needsReview ? '<p class="report-review"><span class="pill review">Требует проверки</span></p>' : "";
}

function emotionalValue(value) {
  return ["positive", "neutral", "negative", "unknown"].includes(value) ? value : "unknown";
}

function resolutionValue(value) {
  return ["yes", "partial", "no", "unknown"].includes(value) ? value : "unknown";
}

function renderCallAssessment(call) {
  if (!reviewStatus(call.resolution_confidence, call.emotional_confidence).available) {
    return '<span class="pill unknown">Прежняя оценка</span>';
  }
  const value = emotionalValue(call.satisfaction);
  return `<span class="pill ${value}">${(state.reportVersion === "legacy" ? legacyAssessmentLabels : labels)[value]}</span>`;
}

function callerName(value) {
  return !value || value === "unknown" ? "Имя не определено" : value;
}

function closeReport() {
  nodes.dialog.close();
  resetReportView();
}

function resetReportView() {
  reportView.controller?.abort();
  reportView.requestId++;
  nodes.reportContent.querySelector("audio")?.pause();
  state.selectedCallId = null;
  Object.assign(reportView, { active: state.reportVersion, metadata: null, hasLegacy: false, embeddedLegacy: null, audio: null, loaded: false, loading: false, controller: null });
  nodes.reportContent.innerHTML = "";
  document.querySelector("#reportTitle").textContent = "Детали разговора";
  document.querySelector("#reportVersionStatus").classList.remove("is-error");
  renderReportVersionStatus();
}

function renderLoading() {
  nodes.journal.innerHTML = '<tr><td colspan="9"><div class="empty">Обновление данных…</div></td></tr>';
}

function renderError(message) {
  nodes.journal.innerHTML = `<tr><td colspan="9"><div class="error">${escapeHtml(message)}</div></td></tr>`;
}

async function requestJson(url, signal) {
  const requestEpoch = dashboardEpoch;
  const response = await fetch(url, { headers: { Accept: "application/json" }, signal, credentials: "same-origin", cache: "no-store" });
  signal?.throwIfAborted();
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    signal?.throwIfAborted();
    if (response.status === 401 || (response.status === 403 && payload.code === "password_change_required") || payload.code === "auth_unavailable") {
      if (requestEpoch === dashboardEpoch && dashboardEnabled) await access.handleDataError(response.status, payload.code);
      const error = new Error("Требуется вход в систему");
      error.name = "AccessChanged";
      throw error;
    }
    const detail = payload.detail || response.statusText;
    if (response.status === 422) throw new Error("Проверьте значения фильтров. Если сервер использует прежний формат оценки, сбросьте фильтры.");
    throw new Error(typeof detail === "string" && detail ? detail : `Не удалось загрузить данные (${response.status})`);
  }
  return await response.json();
}

function showToast(message) {
  nodes.toast.textContent = message;
  nodes.toast.hidden = false;
  window.setTimeout(() => {
    nodes.toast.hidden = true;
  }, 3500);
}

function setText(id, value) {
  document.querySelector(`#${id}`).textContent = String(value);
}

function percent(value, total) {
  return total ? Math.round((Number(value) / Number(total)) * 100) : 0;
}

function formatDuration(seconds) {
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  return `${String(Math.floor(total / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
}

function formatGiB(bytes) {
  return `${(Math.max(0, Number(bytes) || 0) / 1024 ** 3).toFixed(1)} ГБ`;
}

function formatMediaTime(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

function formatDate(value) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("ru-RU").format(new Date(`${value}T00:00:00`));
}

function formatDateTime(value) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(value));
}

function toDateInput(value) {
  const year = value.getFullYear();
  const month = String(value.getMonth() + 1).padStart(2, "0");
  const day = String(value.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

const access = createAccessUI({
  registerSelect(control) {
    const select = setupCustomSelect(control);
    customSelects.push(select);
    closeCustomSelect(select);
    return () => {
      closeCustomSelect(select);
      const index = customSelects.indexOf(select);
      if (index !== -1) customSelects.splice(index, 1);
    };
  },
  onNavigate() {
    navigation.close({ immediate: true, restoreFocus: false });
    datePickers.forEach((picker) => picker.close());
  },
  onUnlock() {
    dashboardEnabled = true;
    refresh();
    startLiveUpdates();
  },
  onLock(view) {
    dashboardEnabled = false;
    dashboardEpoch++;
    state.controller?.abort();
    state.controller = null;
    liveDirty = false;
    stopLiveUpdates();
    closeReport();
    criteriaDialog.close();
    nodes.reportContent.innerHTML = "";
    nodes.downloadPdf.removeAttribute("href");
    nodes.journal.innerHTML = "";
    nodes.operators.innerHTML = "";
    nodes.pagination.hidden = true;
    nodes.toast.hidden = true;
    state.calls = [];
    state.operators = [];
    state.summary = null;
    state.totalItems = 0;
    if (!["users", "profile", "changed"].includes(view)) {
      nodes.search.value = "";
      setCustomSelectOptions(nodes.operator, [{ value: "", label: "Все операторы" }], "");
      readFilters();
    }
    for (const id of ["heroTotal", "metricTotal", "metricResolved", "metricResolvedCount", "metricDuration", "metricAttention", "countGood", "countNeutral", "countBad", "countUnknown", "qualityGood", "qualityNeutral", "qualityBad", "qualityUnknown", "qualityCount", "percentGood", "percentNeutral", "percentBad", "percentUnknown", "resolutionCount", "resolutionYes", "resolutionPartial", "resolutionNo", "resolutionUnknown", "resolutionYesPercent", "resolutionPartialPercent", "resolutionNoPercent", "resolutionUnknownPercent", "journalCount", "operatorCount"]) setText(id, "—");
  },
});
access.start();
