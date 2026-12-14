import assert from "node:assert/strict";
import test from "node:test";
import { dashboard, flush } from "./dashboard_fixture.mjs";

const reply = (payload) => ({ ok: true, status: 200, json: async () => payload });
const report = (version) => ({
  schema_version: version === "legacy" ? 1 : 2,
  call: { id: "cdr:old" },
  report_versions: { active_version: version, has_legacy: true },
  analysis: {
    summary: `${version} summary`,
    client_satisfaction: { value: "satisfied", confidence: .9 },
    emotional_assessment: { value: "negative", confidence: .9 },
    question_resolved: { value: "yes", confidence: .9 },
  },
  transcript: { segments: [] },
});

for (const version of ["current", "legacy"]) {
  test(`summary, operators and calls use the same ${version} dataset`, async () => {
    const app = dashboard();
    if (version === "legacy") app.evaluate('state.reportVersion = "legacy"');
    await flush();
    const urls = app.requests.map(({ url }) => url).filter((url) => /^\/api\/(dashboard\/summary|operators|calls)\?/.test(url));
    assert.equal(urls.length, 3);
    for (const url of urls) assert.equal(new URLSearchParams(url.split("?")[1]).get("report_version"), version);
  });
}

test("unconfirmed legacy source cannot publish current statistics under an old-report label", async () => {
  const app = dashboard();
  app.evaluate('state.reportVersion = "legacy"');
  app.setDataHandler((url) => url.startsWith("/api/dashboard/summary?") ? reply({ total_calls: 42, satisfaction: {} }) : null);
  await flush();
  assert.equal(app.evaluate("state.summary"), null);
  assert.notEqual(app.element("#metricTotal").textContent, "42");
});

test("legacy journal opens the old report first and preserves both version controls and PDF", async () => {
  const app = dashboard();
  app.evaluate('state.reportVersion = "legacy"');
  app.setDataHandler((url) => url.includes("/report") ? reply(report(url.endsWith("legacy") ? "legacy" : "current")) : null);
  await flush();
  await app.evaluate('openReport("cdr:old")');
  assert.ok(app.requests.some(({ url }) => url.endsWith("/report?version=legacy")));
  assert.equal(app.element("#reportLegacy").attributes["aria-pressed"], "true");
  assert.match(app.element("#reportContent").innerHTML, /legacy summary/);
  assert.match(app.element("#reportContent").innerHTML, /Оценка клиента/);
  assert.match(app.element("#reportContent").innerHTML, /Доволен/);
  assert.match(app.element("#downloadPdf").href, /version=legacy$/);
  await app.evaluate('selectReportVersion("current")');
  assert.match(app.element("#reportContent").innerHTML, /current summary/);
  assert.match(app.element("#downloadPdf").href, /version=current$/);
  await app.evaluate('selectReportVersion("legacy")');
  assert.match(app.element("#reportContent").innerHTML, /legacy summary/);
  assert.match(app.element("#downloadPdf").href, /version=legacy$/);
});

test("active_version from the server cannot silently substitute a current report for legacy", async () => {
  const app = dashboard();
  app.evaluate('state.reportVersion = "legacy"');
  app.setDataHandler((url) => url.includes("/report") ? reply(report("current")) : null);
  await flush();
  await app.evaluate('openReport("cdr:old")');
  assert.match(app.element("#reportVersionStatus").textContent, /другую версию/);
  assert.doesNotMatch(app.element("#reportContent").innerHTML, /current summary/);
  assert.equal(app.element("#downloadPdf").href, undefined);
});

test("legacy client assessment buckets remain enabled and are labelled as satisfaction", async () => {
  const app = dashboard();
  app.evaluate('state.reportVersion = "legacy"');
  app.setDataHandler((url) => url.startsWith("/api/dashboard/summary?") ? reply({
    report_version: "legacy", total_calls: 1, resolved_calls: 0, average_duration_seconds: 60, attention_calls: 0,
    satisfaction: { positive: 1, neutral: 0, negative: 0, unknown: 0 },
    resolution: { yes: 0, partial: 0, no: 1, unknown: 0 }, needs_review_calls: 0,
  }) : null);
  await flush();
  assert.equal(app.element("#contractNotice").hidden, true);
  assert.equal(app.element("#satisfactionTrigger").disabled, false);
  assert.equal(app.element("#countGood").textContent, "1");
  assert.match(app.element("#qualityGood").textContent, /довол/);
});
