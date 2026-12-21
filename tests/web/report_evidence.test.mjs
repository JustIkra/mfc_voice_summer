import assert from "node:assert/strict";
import test from "node:test";
import { dashboard, flush } from "./dashboard_fixture.mjs";

const segments = [
  { start_seconds: 42.4, end_seconds: 49.9, speaker: "client", text: "Уточняю срок" },
  { start_seconds: 42.2, end_seconds: 49.5, speaker: "operator", text: "Заявка не оформлена <А>" },
  { start_seconds: 53.1, end_seconds: 53.8, speaker: "client", text: "Первая реплика" },
  { start_seconds: 53.2, end_seconds: 53.9, speaker: "client", text: "Вторая реплика" },
  { start_seconds: 58.9, end_seconds: 58.2, speaker: "client", text: "Неверный интервал" },
];

const fallbacks = [
  "[00:53-00:53] Клиент: Есть две реплики в эту секунду.",
  "[00:42-00:48] Оператор: Другая граница интервала.",
  "[00:58-00:58] Клиент: Границы перепутаны.",
  "Историческое основание без привязки.",
];
const operatorTone = "[00:42-00:49] Оператор: Реплика не принадлежит клиенту.";
const report = (version) => ({
  schema_version: 2,
  call: {
    id: "synthetic-evidence",
    recording_filenames: ["source-file.wav"],
    queue: { name: "TestQueue", extension: "0000" },
  },
  report_versions: { active_version: version, has_legacy: true },
  analysis: {
    question_resolved: { value: "no", evidence: [
      "[00:42-00:49] Оператор: Действие не выполнено: заявка не оформлена.",
      "[00:42-00:49] Оператор: Дублирующее основание на ту же реплику.",
      ...fallbacks,
    ] },
    emotional_assessment: { value: "neutral", evidence: [
      "[00:42-00:49] Клиент: Уточняет срок.",
      operatorTone,
    ] },
  },
  transcript: { segments: version === "current" ? segments : [
    { ...segments[0], text: "Историческая реплика" },
  ] },
  audio: { available: false },
});

async function openSyntheticReport() {
  const app = dashboard();
  app.setDataHandler((url) => url.includes("/report") ? {
    ok: true, json: async () => report(url.endsWith("legacy") ? "legacy" : "current"),
  } : null);
  await flush();
  await app.evaluate('openReport("synthetic-evidence")');
  return app;
}

test("evidence offers only unique, role-correct links and quotes", async () => {
  const app = await openSyntheticReport();
  const html = app.element("#reportContent").innerHTML;
  assert.doesNotMatch(html, /Файл|Очередь|source-file\.wav|TestQueue/);
  assert.match(html, /Дата[\s\S]*Длительность/);
  const [tone, facts] = html.match(/<article class="outcome-card">[\s\S]*?<\/article>/g);
  assert.match(tone, /href="#report-turn-0"/);
  assert.match(tone, /«Уточняю срок»/);
  assert.doesNotMatch(tone, /Почему так:|Уточняет срок\./);
  assert.ok(tone.includes(operatorTone));
  assert.match(facts, /href="#report-turn-1"/);
  assert.match(facts, /«Заявка не оформлена &lt;А&gt;»/);
  assert.doesNotMatch(facts, /Почему так:|Действие не выполнено: заявка не оформлена\./);
  assert.ok(html.indexOf("«Заявка не оформлена") < html.indexOf("Запись разговора"));
  assert.ok(html.indexOf("«Заявка не оформлена") < html.indexOf("Заявитель / владелец записи"));
  for (const card of [tone, facts]) {
    assert.equal((card.match(/href="#report-turn-/g) || []).length, 1);
    assert.doesNotMatch(card, /Почему так:/);
    assert.equal((card.match(/<blockquote/g) || []).length, 1);
  }
  assert.ok(fallbacks.every((item) => facts.includes(item)));
  const target = html.match(/<tr id="report-turn-1"[^>]*>[\s\S]*?<\/tr>/)?.[0];
  assert.match(target ?? "", /data-start-seconds="42\.2"/);
  assert.match(target ?? "", /Заявка не оформлена &lt;А&gt;/);
});

test("evidence links are removed when switching to the legacy report", async () => {
  const app = await openSyntheticReport();
  const body = app.element("#reportContent");
  assert.match(body.innerHTML, /href="#report-turn-0"/);
  await app.element("#reportLegacy").listeners.click();
  assert.match(body.innerHTML, /Историческая реплика/);
  assert.match(body.innerHTML, /source-file\.wav/);
  assert.match(body.innerHTML, /TestQueue/);
  assert.doesNotMatch(body.innerHTML, /href="#report-turn-|Почему так:|<blockquote/);
  assert.match(app.element("#downloadPdf").href, /\?version=legacy$/);
  await app.element("#reportCurrent").listeners.click();
  assert.match(body.innerHTML, /href="#report-turn-0"/);
  assert.doesNotMatch(body.innerHTML, /Историческая реплика/);
});

test("activating an evidence link highlights and focuses its row without playing audio", async () => {
  const app = await openSyntheticReport();
  const body = app.element("#reportContent");
  const previous = app.element("#report-turn-0");
  const row = app.element("#report-turn-1");
  const highlighted = new Set([previous]);
  previous.classList.remove = () => highlighted.delete(previous);
  row.classList.add = () => highlighted.add(row);
  row.dataset.startSeconds = "42.2";
  let scrolled = false;
  row.scrollIntoView = () => { scrolled = true; };
  const audio = { currentTime: 0, paused: false, pause() { this.paused = true; } };

  for (const media of [audio, null]) {
    body.querySelector = (selector) => ({
      "#report-turn-1": row,
      ".is-evidence-target": [...highlighted][0],
      "audio": media,
    }[selector] ?? null);
    let prevented = false;
    body.listeners.click?.({
      target: { closest: () => ({ hash: "#report-turn-1" }) },
      preventDefault() { prevented = true; },
    });
    assert.equal(prevented, true);
    assert.deepEqual([...highlighted], [row]);
    assert.equal(app.document.activeElement, row);
    assert.equal(scrolled, true);
    scrolled = false;
  }
  assert.equal(audio.currentTime, 42.2);
  assert.equal(audio.paused, true);
});
