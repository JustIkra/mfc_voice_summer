import assert from "node:assert/strict";
import test from "node:test";
import { calendarDays, shiftMonth, shiftDay, todayInMoscow, formatDateValue, parseDateValue } from "../../src/call_analytics/web_static/assets/calendar.js";

test("calendar is Monday-first and includes six complete weeks", () => {
  const days = calendarDays("2026-10-08");
  assert.equal(days.length, 42);
  assert.equal(days[0], "2026-09-28");
  assert.equal(days[41], "2026-11-08");
});
test("leap years and year boundaries remain valid", () => {
  assert.ok(calendarDays("2024-02-01").includes("2024-02-29"));
  assert.equal(shiftDay("2026-12-31", 1), "2027-01-01");
  assert.equal(shiftDay("2026-01-01", -1), "2025-12-31");
});
test("month navigation clamps the day without skipping months", () => {
  assert.equal(shiftMonth("2026-01-31", 1), "2026-02-28");
  assert.equal(shiftMonth("2024-03-31", -1), "2024-02-29");
  assert.equal(shiftMonth("2026-12-08", 1), "2027-01-08");
});
test("today uses Moscow even across UTC midnight", () => {
  assert.equal(todayInMoscow(new Date("2026-11-05T22:30:00Z")), "2026-11-06");
});
test("manual date entry validates real dates and accepts clearing", () => {
  assert.equal(parseDateValue("8.10.2026"), "2026-10-08");
  assert.equal(parseDateValue("29.02.2024"), "2024-02-29");
  assert.equal(parseDateValue("31.02.2026"), null);
  assert.equal(parseDateValue("not a date"), null);
  assert.equal(parseDateValue(""), "");
});
test("date labels preserve ISO storage and support cleared values", () => {
  assert.equal(formatDateValue("2026-10-08"), "08.10.2026");
  assert.equal(formatDateValue(""), "дд.мм.гггг");
});
