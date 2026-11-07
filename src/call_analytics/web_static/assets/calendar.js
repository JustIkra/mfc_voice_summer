const months = ["Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь"];
const weekdays = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"];
const longDate = new Intl.DateTimeFormat("ru-RU", { dateStyle: "full", timeZone: "UTC" });
const parse = (value) => new Date(`${value}T12:00:00Z`);
const iso = (date) => date.toISOString().slice(0, 10);

export function todayInMoscow(date = new Date()) {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/Moscow", year: "numeric", month: "2-digit", day: "2-digit" }).format(date);
}

export function formatDateValue(value) {
  return value ? value.split("-").reverse().join(".") : "дд.мм.гггг";
}

export function parseDateValue(value) {
  if (!value.trim()) return "";
  const match = value.trim().match(/^(\d{1,2})\.(\d{1,2})\.(\d{4})$/);
  if (!match || Number(match[3]) < 1) return null;
  const candidate = `${match[3]}-${match[2].padStart(2, "0")}-${match[1].padStart(2, "0")}`;
  const date = parse(candidate);
  return Number.isFinite(date.getTime()) && iso(date) === candidate ? candidate : null;
}

export function shiftDay(value, amount) {
  const date = parse(value);
  date.setUTCDate(date.getUTCDate() + amount);
  return iso(date);
}

export function shiftMonth(value, amount) {
  const date = parse(value);
  const day = date.getUTCDate();
  date.setUTCDate(1);
  date.setUTCMonth(date.getUTCMonth() + amount);
  const end = new Date(date);
  end.setUTCMonth(end.getUTCMonth() + 1, 0);
  date.setUTCDate(Math.min(day, end.getUTCDate()));
  return iso(date);
}

export function calendarDays(value) {
  const first = value.slice(0, 7) + "-01";
  const offset = (parse(first).getUTCDay() + 6) % 7;
  return Array.from({ length: 42 }, (_, index) => shiftDay(first, index - offset));
}

export function createDatePicker(control, { document, window }) {
  const input = control.querySelector('input[type="hidden"]');
  const trigger = control.querySelector(".date-open");
  const field = control.querySelector(".date-trigger");
  const error = control.querySelector(".field-error");
  const label = control.querySelector(".date-value");
  const panel = control.querySelector(".calendar");
  let active = input.value || todayInMoscow();
  let choosingMonth = false;
  let opened = false;

  function sync() {
    label.value = input.value ? formatDateValue(input.value) : "";
    label.setCustomValidity("");
    label.removeAttribute("aria-invalid");
    error.textContent = "";
  }

  function close({ restoreFocus = false } = {}) {
    if (!panel.matches(":popover-open")) return;
    panel.hidePopover();
    opened = false;
    trigger.setAttribute("aria-expanded", "false");
    if (restoreFocus) trigger.focus();
  }

  function position() {
    const bounds = field.getBoundingClientRect();
    panel.style.width = `${bounds.width}px`;
    panel.style.left = `${bounds.left}px`;
    const viewportHeight = window.visualViewport?.height || window.innerHeight;
    const below = viewportHeight - bounds.bottom - 12;
    const above = bounds.top - 12;
    const onTop = below < Math.min(panel.scrollHeight, 340) && above > below;
    panel.style.maxHeight = `${Math.max(96, onTop ? above : below)}px`;
    panel.style.top = `${onTop ? Math.max(8, bounds.top - panel.offsetHeight - 6) : bounds.bottom + 6}px`;
  }

  function render({ focusDay = false } = {}) {
    const [year, month] = active.split("-").map(Number);
    const today = todayInMoscow();
    const header = `<div class="calendar-header">
      <button type="button" data-month="-1" aria-label="Предыдущий месяц">‹</button>
      <button type="button" class="calendar-title" data-choose-month aria-expanded="${choosingMonth}">${months[month - 1]} ${year}</button>
      <button type="button" data-month="1" aria-label="Следующий месяц">›</button></div>`;
    let body;
    if (choosingMonth) {
      body = `<label class="calendar-year">Год<input type="number" min="1" max="9999" value="${year}" aria-label="Год"></label>
        <div class="calendar-months">${months.map((name, index) => `<button type="button" data-pick-month="${index + 1}" aria-pressed="${index + 1 === month}">${name}</button>`).join("")}</div>`;
    } else {
      const days = calendarDays(active);
      const rows = Array.from({ length: 6 }, (_, week) => `<div role="row" class="calendar-week">${days.slice(week * 7, week * 7 + 7).map(value => `<button type="button" role="gridcell" data-date="${value}" tabindex="${value === active ? 0 : -1}" aria-label="${longDate.format(parse(value))}" aria-selected="${value === input.value}" ${value === today ? 'aria-current="date"' : ""} class="${value.slice(0, 7) !== active.slice(0, 7) ? "outside-month" : ""}">${Number(value.slice(-2))}</button>`).join("")}</div>`).join("");
      body = `<div role="grid" aria-label="${months[month - 1]} ${year}" class="calendar-grid"><div role="row" class="calendar-week calendar-weekdays">${weekdays.map(day => `<span role="columnheader">${day}</span>`).join("")}</div>${rows}</div>`;
    }
    panel.innerHTML = header + body + `<div class="calendar-footer"><button type="button" data-clear-date>Очистить</button><button type="button" data-today>Сегодня</button></div><span class="sr-only" aria-live="polite">${months[month - 1]} ${year}</span>`;
    if (opened) position();
    if (focusDay) panel.querySelector(`[data-date="${active}"]`)?.focus();
  }

  function select(value) {
    input.value = value;
    sync();
    input.dispatchEvent(new window.Event("change", { bubbles: true }));
    close({ restoreFocus: true });
  }

  trigger.addEventListener("click", () => {
    if (panel.matches(":popover-open")) { close({ restoreFocus: true }); return; }
    active = input.value || todayInMoscow();
    choosingMonth = false;
    render();
    panel.showPopover();
    opened = true;
    trigger.setAttribute("aria-expanded", "true");
    position();
    panel.querySelector(`[data-date="${active}"]`)?.focus();
  });
  panel.addEventListener("toggle", (event) => {
    opened = event.newState === "open";
    trigger.setAttribute("aria-expanded", String(opened));
  });
  panel.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    if (button.dataset.date) select(button.dataset.date);
    else if ("clearDate" in button.dataset) select("");
    else if ("today" in button.dataset) select(todayInMoscow());
    else if (button.dataset.month) {
      const direction = Number(button.dataset.month);
      const next = shiftMonth(active, direction);
      if (next.length !== 10 || next.startsWith("0000")) return;
      active = next;
      render();
      panel.querySelector(`[data-month="${direction}"]`).focus();
    } else if ("chooseMonth" in button.dataset) {
      choosingMonth = !choosingMonth;
      render();
      panel.querySelector(choosingMonth ? ".calendar-year input" : ".calendar-title").focus();
    } else if (button.dataset.pickMonth) {
      const year = active.slice(0, 4);
      active = `${year}-${button.dataset.pickMonth.padStart(2, "0")}-01`;
      choosingMonth = false;
      render({ focusDay: true });
    }
  });
  panel.addEventListener("change", (event) => {
    if (!event.target.matches(".calendar-year input")) return;
    const year = Number(event.target.value);
    if (!Number.isInteger(year) || year < 1 || year > 9999) { event.target.value = Number(active.slice(0, 4)); return; }
    active = `${String(year).padStart(4, "0")}-${active.slice(5, 7)}-01`;
    const title = `${months[Number(active.slice(5, 7)) - 1]} ${year}`;
    panel.querySelector(".calendar-title").textContent = title;
    panel.querySelector(".sr-only").textContent = title;
  });
  panel.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      close({ restoreFocus: true });
      return;
    }
    if (!event.target.matches("[data-date]")) return;
    active = event.target.dataset.date;
    const offset = (parse(active).getUTCDay() + 6) % 7;
    const shifts = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7, Home: -offset, End: 6 - offset };
    let next;
    if (event.key in shifts) next = shiftDay(active, shifts[event.key]);
    else if (event.key === "PageUp" || event.key === "PageDown") next = shiftMonth(active, (event.key === "PageUp" ? -1 : 1) * (event.shiftKey ? 12 : 1));
    else return;
    event.preventDefault();
    if (next.length !== 10 || next.startsWith("0000")) return;
    active = next;
    render({ focusDay: true });
  });
  control.addEventListener("focusout", (event) => {
    if (event.relatedTarget && !control.contains(event.relatedTarget)) close();
  });
  label.addEventListener("input", () => {
    const parsed = parseDateValue(label.value);
    label.setCustomValidity(parsed === null ? "Введите существующую дату в формате дд.мм.гггг" : "");
    label.setAttribute("aria-invalid", String(parsed === null));
    error.textContent = "";
    if (parsed !== null) input.value = parsed;
  });
  label.addEventListener("change", () => {
    const parsed = parseDateValue(label.value);
    if (parsed === null) error.textContent = "Введите существующую дату в формате дд.мм.гггг";
    else { input.value = parsed; sync(); }
  });
  label.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown") { event.preventDefault(); trigger.click(); }
  });
  input.addEventListener("change", sync);
  window.addEventListener("resize", () => { if (opened) position(); });
  window.addEventListener("scroll", () => { if (opened) position(); }, true);
  sync();
  return { sync, close };
}
