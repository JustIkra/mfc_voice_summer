import assert from "node:assert/strict";
import test from "node:test";
import { dashboard, flush } from "./dashboard_fixture.mjs";

test("dashboard counts use Russian plural forms", async () => {
  for (const [count, calls, reports] of [[1, "1 звонок", "1 отчёт"], [3, "3 звонка", "3 отчёта"], [5, "5 звонков", "5 отчётов"]]) {
    const app = dashboard();
    app.setCount(count);
    await flush();
    assert.equal(app.element("#journalCount").textContent, calls);
    assert.equal(app.element("#qualityCount").textContent, reports);
    assert.equal(app.element("#resolutionCount").textContent, reports);
    assert.equal(app.element("#metricResolvedCount").textContent, "0 разговоров");
    assert.equal(app.element("#operatorCount").textContent, "0 человек");
  }
});

test("transcript timestamps use minutes and seconds", async () => {
  const app = dashboard();
  await flush();
  const html = app.evaluate(`renderTranscript([
    { start_seconds: 73.4, end_seconds: 80, speaker: "operator", text: "Первый" },
    { start_seconds: 74, end_seconds: 75, speaker: "client", text: "<Да>" },
    { start_seconds: 80, end_seconds: 81, speaker: "client", text: "Следующий" },
    { start_seconds: 82, end_seconds: 83, speaker: "unknown", text: "Другой" }
  ])`);
  assert.match(html, /01:13–01:20/);
  assert.match(html, /Первый<\/p><\/td><td><\/td>/);
  assert.match(html, /<td><\/td><td>.*&lt;Да&gt;/s);
  assert.equal(html.split("Интервалы пересекаются").length - 1, 1);
  assert.match(html, /colspan="2".*Роль не определена/s);
});


test("all counter families handle Russian number boundaries", async () => {
  const app = dashboard();
  await flush();
  for (const [count, form] of [[0, 2], [1, 0], [2, 1], [5, 2], [11, 2], [21, 0], [22, 1], [25, 2], [101, 0], [111, 2]]) {
    for (const [family, words] of [["CALLS", ["звонок", "звонка", "звонков"]], ["REPORTS", ["отчёт", "отчёта", "отчётов"]], ["CONVERSATIONS", ["разговор", "разговора", "разговоров"]], ["PEOPLE", ["человек", "человека", "человек"]]]) {
      assert.equal(app.evaluate(`plural(${count}, ${family})`), `${count} ${words[form]}`);
    }
  }
});
