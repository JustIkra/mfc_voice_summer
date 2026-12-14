import assert from "node:assert/strict";
import test from "node:test";
import { dashboard, flush } from "./dashboard_fixture.mjs";

const reportPayload = (version, extra = {}) => ({
  schema_version: 2, call: { id: "cdr:test/версии" },
  report_versions: { active: version, has_legacy: true, current_generated_at: "2026-11-06T12:00:00+03:00", legacy_generated_at: "2026-10-15T09:30:00+03:00" },
  analysis: { summary: `${version} summary`, key_points: [`${version} point <script>`], emotional_assessment: { value: version === "current" ? "neutral" : "negative", confidence: .9, evidence: [`${version} emotion`] }, question_resolved: { value: "no", confidence: .9, evidence: [`${version} resolution`] } },
  transcript: { segments: [{ speaker: "client", text: `${version} transcript`, start_seconds: 1 }] }, ...extra,
});
const reportReply = (payload, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => payload });

test("report versions switch every section and the PDF while defaulting to current", async () => {
  const app = dashboard(); await flush();
  app.setDataHandler((url) => url.includes("/report") ? reportReply(reportPayload(url.endsWith("legacy") ? "legacy" : "current")) : null);
  await app.evaluate('openReport("cdr:test/версии")');
  assert.equal(app.element("#reportVersionControl").hidden, false);
  assert.equal(app.element("#reportCurrent").attributes["aria-pressed"], "true");
  assert.match(app.element("#downloadPdf").href, /cdr%3Atest%2F.*\/report\.pdf(?:\?version=current)?$/);
  await app.element("#reportLegacy").listeners.click();
  assert.ok(app.requests.some(({url}) => url === `/api/calls/${encodeURIComponent("cdr:test/версии")}/report?version=legacy`));
  assert.match(app.element("#downloadPdf").href, /report\.pdf\?version=legacy$/);
  const html = app.element("#reportContent").innerHTML;
  for (const section of ["legacy summary", "legacy point &lt;script&gt;", "legacy emotion", "legacy resolution", "legacy transcript"]) assert.ok(html.includes(section));
  assert.doesNotMatch(html, /current summary|current transcript/);
  assert.equal(app.element("#reportLegacy").attributes["aria-pressed"], "true");
  await app.element("#reportCurrent").listeners.click();
  assert.ok(app.requests.some(({url}) => url.endsWith("/report?version=current")));
  assert.match(app.element("#reportContent").innerHTML, /current summary/);
  assert.match(app.element("#downloadPdf").href, /report\.pdf(?:\?version=current)?$/);
});

test("version control stays hidden unless has_legacy is exactly true and resets on another call", async () => {
  const app = dashboard(); await flush();
  for (const metadata of [{has_legacy:true}, {has_legacy:false}, undefined, {has_legacy:"true"}]) {
    app.setDataHandler((url) => url.includes("/report") ? reportReply(reportPayload("current", {report_versions:metadata})) : null);
    await app.evaluate('openReport("another")');
    assert.equal(app.element("#reportVersionControl").hidden, metadata?.has_legacy !== true);
  }
});

test("embedded legacy report is usable without another request", async () => {
  const app = dashboard(); await flush();
  app.setDataHandler((url) => url.includes("/report") ? reportReply(reportPayload("current", {legacy_report:reportPayload("legacy")})) : null);
  await app.evaluate('openReport("embedded")');
  const before = app.requests.length;
  await app.evaluate('selectReportVersion("legacy")');
  assert.equal(app.requests.length, before);
  assert.match(app.element("#reportContent").innerHTML, /legacy summary/);
  assert.match(app.element("#downloadPdf").href, /version=legacy$/);
});

test("a failed switch keeps the visible report and matching PDF, and can retry", async () => {
  const app = dashboard(); await flush();
  let fail = true;
  app.setDataHandler((url) => url.includes("/report") ? url.endsWith("legacy") && fail ? reportReply({detail:"Старый отчёт временно недоступен"},503) : reportReply(reportPayload(url.endsWith("legacy") ? "legacy" : "current")) : null);
  await app.evaluate('openReport("retry")');
  await app.evaluate('selectReportVersion("legacy")');
  assert.match(app.element("#reportContent").innerHTML, /current summary/);
  assert.match(app.element("#reportVersionStatus").textContent, /временно недоступен/);
  assert.doesNotMatch(app.element("#downloadPdf").href, /legacy/);
  fail = false;
  await app.evaluate('selectReportVersion("legacy")');
  assert.match(app.element("#reportContent").innerHTML, /legacy summary/);
});

test("switch pending PDF is unavailable and late responses cannot override a newer choice or close", async () => {
  const app = dashboard(); await flush();
  let release;
  app.setDataHandler((url) => url.endsWith("/report") ? reportReply(reportPayload("current")) : url.endsWith("legacy") ? new Promise(resolve=>{release=resolve;}) : null);
  await app.evaluate('openReport("race")');
  const pending = app.evaluate('selectReportVersion("legacy")');
  assert.equal(app.element("#downloadPdf").href, undefined);
  await app.evaluate('selectReportVersion("current")');
  release(reportReply(reportPayload("legacy"))); await pending;
  assert.match(app.element("#reportContent").innerHTML, /current summary/);
  const next = app.evaluate('selectReportVersion("legacy")');
  app.evaluate("closeReport()");
  release(reportReply(reportPayload("legacy"))); await next;
  assert.equal(app.element("#reportDialog").open, false);
  assert.equal(app.element("#reportContent").innerHTML, "");
  assert.equal(app.element("#downloadPdf").href, undefined);
});

test("late responses and errors cannot replace another call or a reopened same-call report", async () => {
  const app = dashboard(); await flush();
  let release;
  let deferred = true;
  app.setDataHandler((url) => url.includes("/report") ? deferred ? new Promise(resolve=>{release=resolve;}) : reportReply(reportPayload("current",{analysis:{summary:"New open"}})) : null);
  const old = app.evaluate('openReport("same")');
  app.evaluate("closeReport()"); deferred = false;
  await app.evaluate('openReport("same")');
  release(reportReply({detail:"Old failure"},500)); await old;
  assert.match(app.element("#reportContent").innerHTML, /New open/);
  assert.doesNotMatch(app.element("#reportContent").innerHTML, /Old failure/);
});

test("a superseded version request cannot log out the current session with a late401", async () => {
  const app = dashboard(); await flush();
  let release;
  app.setDataHandler((url) => url.endsWith("/report") ? reportReply(reportPayload("current")) : url.endsWith("legacy") ? new Promise(resolve=>{release=resolve;}) : null);
  await app.evaluate('openReport("cancel401")');
  const pending = app.evaluate('selectReportVersion("legacy")');
  await app.evaluate('selectReportVersion("current")');
  release(reportReply({detail:"Expired request"},401)); await pending;
  assert.equal(app.element("#dashboardView").hidden, false);
  assert.equal(app.element("#reportDialog").open, true);
  assert.match(app.element("#reportContent").innerHTML, /current summary/);
});

test("mismatched server version is rejected without relabeling content or PDF", async () => {
  const app = dashboard(); await flush();
  app.setDataHandler((url) => url.includes("/report") ? reportReply(reportPayload("current")) : null);
  await app.evaluate('openReport("wrong-version")');
  await app.evaluate('selectReportVersion("legacy")');
  assert.match(app.element("#reportVersionStatus").textContent, /другую версию/);
  assert.match(app.element("#reportContent").innerHTML, /current summary/);
  assert.doesNotMatch(app.element("#downloadPdf").href, /legacy/);
});

test("selected schema1 renders in original v1 report format without overriding satisfaction", async () => {
  const app = dashboard(); await flush();
  const legacy = reportPayload("legacy", {schema_version:1,analysis:{summary:"Old summary",client_satisfaction:{value:"satisfied",score_1_5:4,evidence:["Old satisfaction evidence"]},question_resolved:{value:"yes",evidence:["Old resolution evidence"]},emotional_assessment:{overall:"Old acoustic description",client_emotions:["angry"],evidence:["Old acoustic evidence"]}}});
  app.setDataHandler((url) => url.includes("/report") ? reportReply(url.endsWith("legacy") ? legacy : reportPayload("current")) : null);
  await app.evaluate('openReport("schema1")'); await app.evaluate('selectReportVersion("legacy")');
  const html = app.element("#reportContent").innerHTML;
  for (const text of ["Оценка клиента", "Доволен", "Вопрос решён", "Да", "Итог разговора", "Old summary", "Эмоциональный окрас", "Old acoustic description", "Раздражение"]) assert.ok(html.includes(text));
  assert.doesNotMatch(html, /Удовлетворённость клиента|Историческое описание|Акустические метки голоса|4\/5|Эмоциональный окрас диалога|Уверенность|\d+%/);
});

test("retaining the same audio player updates report body without reinitializing playback", async () => {
  const app = dashboard(); await flush();
  const audio = { currentTime:19.5, volume:.3, muted:true, paused:false, pause(){throw new Error("unexpected pause");}, getAttribute(){return "/same.wav";} };
  const player = { querySelector(){return audio;} };
  const body = {innerHTML:"current"};
  app.element("#reportContent").querySelector = (selector) => selector === ".recording-player" ? player : selector === "[data-report-body]" ? body : null;
  app.evaluate('initializeAudioPlayer = () => {throw new Error("unexpected initialization");}');
  app.context.nextReport = reportPayload("legacy",{audio:{available:true,url:"/same.wav"}});
  app.evaluate('renderReport(nextReport,{preserveAudio:true,legacy:true})');
  assert.match(body.innerHTML, /legacy summary/);
  assert.equal(audio.currentTime,19.5);
  assert.equal(audio.volume,.3);
  assert.equal(audio.paused,false);
});

test("SSE refreshes calls and totals in place with applied filters and draft inputs intact", async () => {
  const app = dashboard();
  await flush();
  assert.equal(app.streams[0]?.url, "/api/dashboard/events");
  app.evaluate('state.page = 2; state.filters.query = "заявление"; state.filters.operatorExtension = "11198"; state.filters.sort = "desc";');
  app.element("#operatorSelect").value = "draft-operator";
  app.element("#callSearch").value = "unsubmitted search";
  app.element("#reportContent").innerHTML = "Open report and audio";
  app.setCount(75);
  const before = app.element("#callJournal").innerHTML;
  app.streams[0].emit("dashboard-changed");
  app.runTimers();
  assert.equal(app.element("#callJournal").innerHTML, before);
  await flush();
  assert.match(app.element("#callJournal").innerHTML, /call-75/);
  assert.equal(app.element("#heroTotal").textContent, "75");
  const calls = new URL(app.requests.findLast(({ url }) => url.startsWith("/api/calls?")).url, "http://localhost");
  assert.equal(calls.searchParams.get("page"), "2");
  assert.equal(calls.searchParams.get("query"), "заявление");
  assert.equal(calls.searchParams.get("operator_extension"), "11198");
  assert.equal(calls.searchParams.get("sort"), "desc");
  assert.equal(app.element("#operatorSelect").value, "draft-operator");
  assert.equal(app.element("#callSearch").value, "unsubmitted search");
  assert.equal(app.element("#reportContent").innerHTML, "Open report and audio");
});

test("event bursts wait for an active request and cause one follow-up refresh", async () => {
  const app = dashboard();
  await flush();
  assert.ok(app.streams[0]);
  const release = app.hold();
  app.evaluate("refresh()");
  const active = app.requests.at(-1).signal;
  for (let i = 0; i < 20; i++) app.streams[0].emit("dashboard-changed");
  app.runTimers();
  assert.equal(active.aborted, false);
  assert.equal(app.requests.length, 9);
  release();
  await flush();
  app.runTimers();
  await flush();
  assert.equal(app.requests.length, 13);
});

test("a failed background refresh keeps rows and retries even without a new event", async () => {
  const app = dashboard();
  await flush();
  assert.ok(app.streams[0]);
  const before = app.element("#callJournal").innerHTML;
  app.setFail(true);
  app.streams[0].emit("dashboard-changed");
  app.runTimers();
  await flush();
  assert.equal(app.element("#callJournal").innerHTML, before);
  assert.ok([...app.timers.values()].some(({ delay }) => delay === 5000));
  app.setFail(false);
  app.setCount(2);
  app.runTimers();
  await flush();
  assert.match(app.element("#callJournal").innerHTML, /call-2/);
});

test("hiding closes SSE and returning reconnects and catches up", async () => {
  const app = dashboard();
  await flush();
  assert.ok(app.streams[0]);
  app.document.hidden = true;
  app.document.listeners.visibilitychange();
  assert.equal(app.streams[0].closed, true);
  app.setCount(2);
  app.document.hidden = false;
  app.document.listeners.visibilitychange();
  app.runTimers();
  await flush();
  assert.equal(app.streams.length, 2);
  assert.match(app.element("#callJournal").innerHTML, /call-2/);
  app.window.listeners.pagehide();
  assert.equal(app.streams[1].closed, true);
  app.window.listeners.pageshow();
  await flush();
  assert.equal(app.streams.length, 3);
});

for (const eventSource of [true, false]) {
  test(`the status timer refreshes the whole dashboard when SSE is ${eventSource ? "disconnected" : "unsupported"}`, async () => {
    const app = dashboard({ eventSource });
    await flush();
    if (eventSource) {
      assert.ok(app.streams[0]);
      app.streams[0].emit("open");
      app.streams[0].emit("error");
    }
    app.setCount(2);
    await app.intervals[0].fn();
    app.runTimers();
    await flush();
    assert.match(app.element("#callJournal").innerHTML, /call-2/);
  });
}

test("four emotional categories render without a review metric card", async () => {
  const app = dashboard();
  await flush();
  app.evaluate('state.summary = {total_calls:10,resolved_calls:6,average_duration_seconds:70,attention_calls:2,needs_review_calls:4,satisfaction:{positive:1,neutral:5,negative:2,unknown:2}}; renderSummary();');
  assert.equal(app.element("#countGood").textContent, "1");
  assert.equal(app.element("#countBad").textContent, "2");
  assert.equal(app.element("#countUnknown").textContent, "2");
  assert.equal(app.element("#metricAttention").textContent, "2");
  assert.equal(app.document.querySelector("#metricReview"), null);
  assert.equal(app.element("#qualityUnknown").textContent, "20% не определено");
});

test("review uses the minimum raw confidence and the strict 60 percent boundary", async () => {
  const app = dashboard();
  await flush();
  assert.equal(app.evaluate('reviewStatus(.9, .5999).needsReview'), true);
  assert.equal(app.evaluate('reviewStatus(.9, .60).needsReview'), false);
  assert.equal(app.evaluate('reviewStatus(.9, .84).needsReview'), false);
  assert.equal(app.evaluate('reviewStatus(.2, .95).confidence'), .2);
  for (const value of ["null", "undefined", '"0.5"', "NaN", "-1", "1.1"]) {
    assert.equal(app.evaluate(`reviewStatus(${value}, .9).available`), false);
  }
});

test("journal shows assessment badges without confidence or review clutter", async () => {
  const app = dashboard();
  await flush();
  app.evaluate('state.calls = [{call_id:"neutral-review",satisfaction:"neutral",question_resolved:"no",emotional_confidence:.9,resolution_confidence:.5999},{call_id:"negative-confident",satisfaction:"negative",question_resolved:"yes",emotional_confidence:.9,resolution_confidence:.95}]; renderCalls();');
  const rows = app.element("#callJournal").innerHTML.split("<tr>").slice(1);
  assert.match(rows[0], /Нейтрально/);
  assert.equal((rows[0].match(/<td/g) || []).length, 9);
  assert.doesNotMatch(rows.join(""), /Уверенность|Проверка недоступна|Требует проверки|Без флага|\d+%/);
  assert.match(rows[1], /Негативно/);
  assert.doesNotMatch(rows[1], /Требует проверки/);
});

test("report keeps the two evidence sets with their own assessments and no score", async () => {
  const app = dashboard();
  await flush();
  app.evaluate('initializeAudioPlayer = () => {}; renderReport({schema_version:2,caller:{name:"Владелец записи",name_confidence:.95},analysis:{emotional_assessment:{value:"neutral",confidence:.9,overall:"Рабочий диалог",client_emotions:[],operator_emotions:["angry"],evidence:["[00:10] ЭМОЦИЯ <script>"]},question_resolved:{value:"no",confidence:.6,evidence:["[00:20] РЕЗУЛЬТАТ"]},summary:"Краткий итог"}});');
  const html = app.element("#reportContent").innerHTML;
  assert.match(html, /Заявитель \/ владелец записи/);
  assert.doesNotMatch(html, /Акустические метки голоса|Нет акустических данных|Гнев/);
  assert.ok(html.indexOf("РЕЗУЛЬТАТ") < html.indexOf("Владелец записи"));
  assert.match(html, /ЭМОЦИЯ &lt;script&gt;/);
  assert.match(html, /РЕЗУЛЬТАТ/);
  assert.doesNotMatch(html, /Уверенность|Общая уверенность|Проверка недоступна|Без флага|\d+%/);
  assert.doesNotMatch(html, /Требует проверки|score_1_5/);
  assert.ok(html.indexOf("ЭМОЦИЯ") < html.indexOf("Вопрос решён"));
  assert.ok(html.indexOf("Рабочий диалог") < html.indexOf("Вопрос решён"));
  assert.ok(html.indexOf("РЕЗУЛЬТАТ") > html.indexOf("Вопрос решён"));
});

test("legacy reports render original v1 layout while old summary remains explicitly flagged", async () => {
  const app = dashboard();
  await flush();
  app.evaluate('initializeAudioPlayer = () => {}; renderReport({schema_version:1,analysis:{satisfaction:"negative",emotional_assessment:{client_emotions:["angry"]},summary:"Старое описание"}});');
  const html = app.element("#reportContent").innerHTML;
  assert.match(html, /Оценка клиента/);
  assert.match(html, /Недоволен/);
  assert.match(html, /Итог разговора/);
  assert.match(html, /Старое описание/);
  assert.match(html, /Эмоциональный окрас/);
  assert.match(html, /Раздражение/);
  assert.doesNotMatch(html, /Удовлетворённость клиента|Историческое описание|Акустические метки голоса/);
  app.evaluate('state.summary = {total_calls:10,resolved_calls:5,satisfaction:{neutral:10}}; renderSummary();');
  assert.equal(app.element("#countNeutral").textContent, "—");
  assert.equal(app.element("#contractNotice").hidden, false);
});

test("review filter submits all three choices with other filters without a review metric card", async () => {
  const app = dashboard();
  await flush();
  app.evaluate('state.summary = {total_calls:0,satisfaction:{positive:0,neutral:0,negative:0,unknown:0},needs_review_calls:0}; renderSummary();');
  assert.equal(app.element("#reviewTrigger").disabled, false);
  for (const value of ["true", "false", ""]) {
    app.element("#reviewSelect").value = value;
    app.element("#satisfactionSelect").value = "unknown";
    app.element("#resolutionSelect").value = "no";
    app.element("#callSearch").value = "запись";
    app.evaluate('state.page=2;');
    app.element("#filterForm").listeners.submit({preventDefault() {}});
    await flush();
    const params = new URL(app.requests.findLast(({url}) => url.startsWith("/api/calls?")).url, "http://localhost").searchParams;
    assert.equal(params.get("needs_review"), value || null);
    assert.equal(params.get("satisfaction"), "unknown");
    assert.equal(params.get("question_resolved"), "no");
    assert.equal(params.get("query"), "запись");
    assert.equal(params.get("page"), "1");
  }
});

test("old servers cannot silently ignore a new review filter", async () => {
  const app = dashboard();
  await flush();
  assert.equal(app.element("#reviewTrigger").disabled, true);
  assert.equal(app.element("#satisfactionTrigger").disabled, true);
  app.evaluate('state.summary = {total_calls:0,satisfaction:{positive:0,neutral:0,negative:0,unknown:0},needs_review_calls:0}; renderSummary();');
  assert.equal(app.element("#reviewTrigger").disabled, false);
  assert.equal(app.element("#satisfactionTrigger").disabled, false);
});

test("filter validation errors give a readable recovery instead of object coercion", async () => {
  const app = dashboard();
  await flush();
  app.context.fetch = async () => ({ok:false,status:422,json:async()=>({detail:[{msg:"validation error"}]})});
  await assert.rejects(app.evaluate('requestJson("/api/calls")'), /Проверьте значения фильтров/);
});


test("report shows only the review tag below 60 percent and nothing for high or missing confidence", async () => {
  const app = dashboard();
  await flush();
  for (const confidence of [".5999", ".6", ".95", "undefined"]) {
    app.evaluate(`initializeAudioPlayer = () => {}; renderReport({schema_version:2,caller:{name_confidence:.12},analysis:{emotional_assessment:{value:"neutral",confidence:${confidence}},question_resolved:{value:"no",confidence:.9}}});`);
    const html = app.element("#reportContent").innerHTML;
    assert.equal((html.match(/class="pill review"/g) || []).length, confidence === ".5999" ? 1 : 0);
    assert.doesNotMatch(html, /Уверенность|Общая уверенность|Проверка недоступна|Без флага|confidence-line|confidence-value|review-summary|\d+%/);
  }
});


test("anonymous boot checks session without fetching dashboard or opening SSE", async () => {
  const app=dashboard({sessionState:null});
  await flush();
  assert.deepEqual(app.requests.map(x=>x.url), ["/api/auth/session"]);
  assert.equal(app.streams.length,0);
  assert.equal(app.element("#loginForm").hidden,false);
  assert.equal(app.element("#dashboardView").hidden,true);
});

for (const reason of ["first_login","expired"]) {
  test(`partial ${reason} session only exposes password change`, async () => {
    const app=dashboard({sessionState:{authenticated:true,user:{id:"dummy-user",username:"dummy.user"},role:"user",password_change_required:true,password_change_reason:reason,csrf_token:"dummy-first"}});
    await flush();
    assert.deepEqual(app.requests.map(x=>x.url),["/api/auth/session"]);
    assert.equal(app.streams.length,0);
    assert.equal(app.element("#passwordForm").hidden,false);
    assert.match(app.element("#passwordExplanation").textContent, reason === "expired" ? /60 дней/ : /Временный пароль/);
    assert.equal(app.element("#currentPasswordField").hidden, reason !== "expired");
  });
}

test("ordinary sessions never expose or fetch user administration", async () => {
  const app=dashboard({sessionState:{authenticated:true,user:{id:"dummy-user",username:"dummy.user"},role:"user",password_change_required:false,csrf_token:"dummy-user-csrf"}});
  await flush();
  assert.equal(app.element("#navUsers").hidden,true);
  await app.evaluate("access.showUsers()");
  assert.equal(app.requests.some(x=>x.url==="/api/auth/users"),false);
});

const submit = {preventDefault() {}};
const authReply = (payload, status=200) => ({ok:status>=200 && status<300,status,json:async()=>payload});
const partialSession = {authenticated:true,user:{id:"dummy-user",username:"dummy.user"},role:"user",password_change_required:true,password_change_reason:"first_login",csrf_token:"dummy-old"};
const rotatedSession = {...partialSession,password_change_required:false,password_change_reason:null,csrf_token:"dummy-new"};
const dummyUsers = [{id:"dummy-admin",username:"dummy.admin",role:"admin",status:"active"},{id:"ordinary",username:"dummy.<operator>",role:"user",status:"active"}];

test("wrong login stays locked and clears the entered dummy password", async () => {
  const app=dashboard({sessionState:null}); await flush();
  app.setAuthHandler((url)=>url.endsWith("/login") ? authReply({detail:"Неверный логин или пароль"},401) : null);
  app.element("#loginUsername").value="dummy.user";
  app.element("#loginPassword").value="DummyIncorrect!123";
  await app.element("#loginForm").listeners.submit(submit);
  assert.equal(app.element("#loginPassword").value,"");
  assert.match(app.element("#loginError").textContent,/Неверный логин/);
  assert.equal(app.streams.length,0);
  assert.equal(app.requests.some(x=>!x.url.startsWith("/api/auth/")),false);
});

test("password change rotates CSRF and waits for explicit success continuation", async () => {
  const app=dashboard({sessionState:partialSession}); await flush();
  app.setAuthHandler((url)=>url.endsWith("/change-password") ? authReply(rotatedSession) : url.endsWith("/logout") ? authReply(null,204) : null);
  app.setSession(rotatedSession);
  app.element("#newPassword").value="DummyChangedPassword!42";
  app.element("#confirmPassword").value="DummyChangedPassword!42";
  await app.element("#passwordForm").listeners.submit(submit);
  const change=app.requests.find(x=>x.url.endsWith("/change-password"));
  assert.equal(change.headers["X-CSRF-Token"],"dummy-old");
  assert.deepEqual(Object.keys(JSON.parse(change.body)),["new_password","confirm_password"]);
  assert.equal(app.element("#passwordChanged").hidden,false);
  assert.equal(app.element("#newPassword").value,"");
  await app.evaluate("access.verifySession()");
  assert.equal(app.streams.length,0);
  assert.equal(app.requests.some(x=>x.url.startsWith("/api/calls?")),false);
  await app.element("#continueToCalls").listeners.click(); await flush();
  assert.equal(app.streams.length,1);
  await app.element("#logout").listeners.click();
  assert.equal(app.requests.find(x=>x.url.endsWith("/logout")).headers["X-CSRF-Token"],"dummy-new");
  assert.equal(app.element("#loginForm").hidden,false);
  assert.equal(app.element("#callJournal").innerHTML,"");
  assert.equal(app.streams[0].closed,true);
});

test("password policy and mismatch errors stay next to the fields without a request", async () => {
  const app=dashboard({sessionState:partialSession}); await flush();
  app.element("#newPassword").value="short!";
  await app.element("#passwordForm").listeners.submit(submit);
  assert.match(app.element("#newPasswordError").textContent,/15/);
  app.element("#newPassword").value="DummyValidPassword!42";
  app.element("#confirmPassword").value="different";
  await app.element("#passwordForm").listeners.submit(submit);
  assert.match(app.element("#confirmPasswordError").textContent,/не совпадают/);
  assert.deepEqual(app.requests.map(x=>x.url),["/api/auth/session"]);
});

test("admin list escapes login content and never offers protected admin actions", async () => {
  const app=dashboard(); await flush();
  app.setAuthHandler((url)=>url==="/api/auth/users" ? authReply(dummyUsers) : null);
  await app.evaluate("access.showUsers()");
  const html=app.element("#usersList").innerHTML;
  assert.match(html,/dummy\.&lt;operator&gt;/);
  const rows=html.split("<tr>");
  assert.equal((rows[1].match(/data-user-action/g)||[]).length,1);
  assert.match(rows[1],/data-user-action="edit"/);
  assert.equal((rows[2].match(/data-user-action/g)||[]).length,3);
  assert.doesNotMatch(rows[2],/data-user-action="reset-password"/);
  assert.equal(app.element("#navUsers").hidden,false);
  app.evaluate('access.openUserAction("delete","dummy-admin")');
  assert.equal(app.element("#userDialog").open,false);
});

test("create permits empty optional names and credentials are copied then cleared on close", async () => {
  const app=dashboard(); await flush();
  const password="DummyTemporary!12345";
  let copied=null;
  app.window.navigator={clipboard:{async writeText(value){copied=value;}}};
  app.setAuthHandler((url,opts)=>url==="/api/auth/users" ? authReply(opts.method==="POST" ? {user:{id:"new",username:"dummy.new"},temporary_password:password} : dummyUsers,opts.method==="POST" ? 201 : 200) : null);
  await app.evaluate("access.showUsers()");
  app.evaluate('access.openUserAction("create")');
  assert.doesNotMatch(app.element("#userActionFields").innerHTML,/type="password"/);
  assert.match(app.element("#userActionFields").innerHTML,/name="role"/);
  app.element("#createUsername").value="dummy.new";
  await app.element("#userActionForm").listeners.submit(submit);
  const create=app.requests.find(x=>x.url==="/api/auth/users" && x.method==="POST");
  assert.deepEqual(JSON.parse(create.body),{username:"dummy.new",role:"user",first_name:"",last_name:""});
  assert.equal(create.headers["X-CSRF-Token"],"dummy-csrf");
  assert.match(app.element("#userActionFields").innerHTML,/DummyTemporary!12345/);
  assert.doesNotMatch(app.element("#usersList").innerHTML,/DummyTemporary/);
  const copy={dataset:{copy:"password"},textContent:"Копировать пароль"};
  await app.element("#userActionFields").listeners.click({target:{closest(){return copy;}}});
  assert.equal(copied,password);
  assert.equal(copy.textContent,"Скопировано");
  app.element("#closeUserDialog").listeners.click();
  assert.equal(app.element("#userActionFields").innerHTML,"");
  assert.equal(app.element("#userDialog").open,false);
});

test("automatic reset has no manual password fields and pagehide removes its result", async () => {
  const app=dashboard(); await flush();
  app.setAuthHandler((url)=>url.endsWith("/reset-password") ? authReply({user:{id:"ordinary",username:"dummy.user"},temporary_password:"DummyResetPassword!123"}) : url==="/api/auth/users" ? authReply(dummyUsers) : null);
  await app.evaluate("access.showUsers()");
  app.evaluate('access.openUserAction("reset-password","ordinary")');
  assert.doesNotMatch(app.element("#userActionFields").innerHTML,/<input/);
  await app.element("#userActionForm").listeners.submit(submit);
  assert.equal(app.element("#userActionTitle").textContent,"Пароль сброшен");
  assert.match(app.element("#userActionFields").innerHTML,/DummyResetPassword/);
  app.window.listeners.pagehide();
  assert.equal(app.element("#userActionFields").innerHTML,"");
  assert.equal(app.element("#userDialog").open,false);
});

for(const action of ["block","unblock","delete"]) {
  test(`${action} requires confirmation and uses the correct mutation`,async()=>{
    const app=dashboard();await flush();
    app.setAuthHandler((url,opts)=>url==="/api/auth/users" ? authReply(dummyUsers) : url.startsWith("/api/auth/users/") ? authReply({id:"ordinary"},opts.method==="DELETE" ? 204 : 200) : null);
    await app.evaluate("access.showUsers()");
    const before=app.requests.length;
    app.evaluate(`access.openUserAction("${action}","ordinary")`);
    assert.equal(app.requests.length,before);
    await app.element("#userActionForm").listeners.submit(submit);
    const mutation=app.requests.find(x=>x.url.startsWith("/api/auth/users/"));
    assert.equal(mutation.method,action==="delete" ? "DELETE" : "POST");
    assert.equal(mutation.url,`/api/auth/users/ordinary${action==="delete" ? "" : "/"+action}`);
    assert.equal(mutation.headers["X-CSRF-Token"],"dummy-csrf");
    assert.equal(app.element("#userDialog").open,false);
  });
}

test("SSE authorization loss stops live updates and clears private data", async()=>{
  const app=dashboard();await flush();
  app.element("#reportContent").innerHTML="Private transcript";
  app.setSession(null);
  app.streams[0].emit("error");await flush();
  assert.equal(app.streams[0].closed,true);
  assert.equal(app.element("#reportContent").innerHTML,"");
  assert.equal(app.element("#callJournal").innerHTML,"");
  assert.equal(app.element("#loginForm").hidden,false);
});

test("a report response arriving after logout cannot repopulate private content", async()=>{
  const app=dashboard();await flush();
  const original=app.context.fetch;let release;
  app.context.fetch=(url,opts)=>url.endsWith("/report") ? new Promise(resolve=>{release=resolve;}) : original(url,opts);
  const pending=app.evaluate('openReport("dummy-private")');
  await app.evaluate('access.handleDataError(401)');
  release(authReply({schema_version:2,analysis:{summary:"Private late response"}}));
  await pending;
  assert.equal(app.element("#reportContent").innerHTML,"");
  assert.equal(app.element("#reportDialog").open,false);
});

test("unavailable or malformed auth verification fails closed", async()=>{
  const app=dashboard();await flush();
  app.setAuthHandler((url)=>url.endsWith("/session") ? authReply({detail:"Сервис входа недоступен",code:"auth_unavailable"},503) : null);
  await app.evaluate("access.verifySession()");
  assert.equal(app.element("#dashboardView").hidden,true);
  assert.equal(app.element("#accessStatus").hidden,false);
  assert.equal(app.streams[0].closed,true);
  const malformed=dashboard({sessionState:{authenticated:true,role:"admin"}});await flush();
  assert.equal(malformed.streams.length,0);
  assert.equal(malformed.requests.length,1);
});

test("issued credentials remain dismissible while user-list refresh is pending", async()=>{
  const app=dashboard();await flush();
  let loads=0;let release;
  app.setAuthHandler((url,opts)=>{
    if(url!=="/api/auth/users")return null;
    if(opts.method==="POST")return authReply({user:{username:"dummy.new"},temporary_password:"DummyOneTimePassword!42"},201);
    if(++loads===1)return authReply(dummyUsers);
    return new Promise(resolve=>{release=()=>resolve(authReply(dummyUsers));});
  });
  await app.evaluate("access.showUsers()");
  app.evaluate('access.openUserAction("create")');
  app.element("#createUsername").value="dummy.new";
  const pending=app.element("#userActionForm").listeners.submit(submit);
  await flush();
  try {
    assert.equal(app.element("#closeUserDialog").disabled,false);
    app.element("#closeUserDialog").listeners.click();
    assert.equal(app.element("#userActionFields").innerHTML,"");
  } finally {release();await pending;}
});

test("an old unauthorized report response cannot log out a newer session", async()=>{
  const app=dashboard();await flush();
  const original=app.context.fetch;let release;
  app.context.fetch=(url,opts)=>url.endsWith("/report") ? new Promise(resolve=>{release=resolve;}) : original(url,opts);
  const pending=app.evaluate('openReport("old-request")');
  await app.evaluate('access.handleDataError(401)');
  app.setSession({...rotatedSession,user:{id:"new-user",username:"new.dummy"}});
  await app.evaluate('access.verifySession()');await flush();
  release(authReply({detail:"Old session expired"},401));await pending;
  assert.equal(app.element("#dashboardView").hidden,false);
  assert.equal(app.element("#loginForm").hidden,true);
});

test("logout refreshes a rotated CSRF token without unlocking data", async()=>{
  const app=dashboard();await flush();
  app.setSession({authenticated:true,user:{id:"dummy-admin",username:"dummy.admin"},role:"admin",password_change_required:false,csrf_token:"dummy-rotated"});
  let attempts=0;
  app.setAuthHandler((url)=>url.endsWith("/logout") ? ++attempts===1 ? authReply({detail:"Обновите страницу",code:"csrf_failed"},403) : authReply(null,204) : null);
  await app.element("#logout").listeners.click();
  const outs=app.requests.filter(x=>x.url.endsWith("/logout"));
  assert.equal(outs.length,2);
  assert.deepEqual(outs.map(x=>x.headers["X-CSRF-Token"]),["dummy-csrf","dummy-rotated"]);
  assert.equal(app.element("#loginForm").hidden,false);
  assert.equal(app.streams.length,1);
  assert.equal(app.streams[0].closed,true);
});

test("dashboard criteria opens the shared modal and returns focus to its own button", async () => {
  const app = dashboard(); await flush();
  app.element("#openDashboardCriteria").listeners.click();
  assert.equal(app.element("#criteriaDialog").open, true);
  app.element("#criteriaDialog").listeners.close();
  assert.equal(app.document.activeElement, app.element("#openDashboardCriteria"));
  app.element("#openCriteria").listeners.click();
  app.element("#criteriaDialog").listeners.close();
  assert.equal(app.document.activeElement, app.element("#menuToggle"));
});

test("background session checks keep the current navigation open", async () => {
  const app = dashboard(); await flush();
  app.element("#navigationDialog").open = true;
  await app.evaluate("access.verifySession()");
  assert.equal(app.element("#navigationDialog").open, true);
  app.setSession(null);
  await app.evaluate("access.verifySession()");
  assert.equal(app.element("#navigationDialog").open, false);
});

test("locking also removes cached summary counts from the hidden dashboard",async()=>{
  const app=dashboard();await flush();
  app.element("#resolutionYes").textContent="12345";
  app.element("#qualityCount").textContent="12345 отчётов";
  await app.evaluate('access.handleDataError(401)');
  assert.equal(app.element("#resolutionYes").textContent,"—");
  assert.equal(app.element("#qualityCount").textContent,"—");
});
