import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const script = readFileSync(new URL("../../src/call_analytics/web_static/assets/app.js", import.meta.url), "utf8");
const flush = () => new Promise(setImmediate);

function dashboard({ eventSource = true } = {}) {
  const elements = new Map();
  const timers = new Map();
  const intervals = [];
  const requests = [];
  const streams = [];
  let nextTimer = 0;
  let count = 1;
  let fail = false;
  let gate = null;
  function element(id) {
    if (!elements.has(id)) elements.set(id, {
      value: id === "#sortSelect" ? "asc" : "",
      innerHTML: "", textContent: "", hidden: false, title: "",
      listeners: {}, classList: { toggle() {} },
      addEventListener(type, listener) { this.listeners[type] = listener; },
      querySelectorAll() { return []; },
    });
    return elements.get(id);
  }
  const document = {
    hidden: false, listeners: {},
    querySelector: element,
    querySelectorAll() { return []; },
    addEventListener(type, listener) { this.listeners[type] = listener; },
  };
  class EventSource {
    constructor(url) { this.url = url; this.listeners = {}; this.closed = false; streams.push(this); }
    addEventListener(type, listener) { this.listeners[type] = listener; }
    emit(type) { this.listeners[type]?.(); }
    close() { this.closed = true; }
  }
  const window = {
    listeners: {},
    setTimeout(fn, delay) { const id = ++nextTimer; timers.set(id, { fn, delay }); return id; },
    clearTimeout(id) { timers.delete(id); },
    setInterval(fn, delay) { intervals.push({ fn, delay }); },
    addEventListener(type, listener) { this.listeners[type] = listener; },
  };
  if (eventSource) window.EventSource = EventSource;
  const context = vm.createContext({
    document, window, EventSource, AbortController, URLSearchParams, Intl, Date,
    async fetch(url, options) {
      requests.push({ url, signal: options.signal });
      if (gate) await gate;
      if (fail) throw new Error("Offline");
      let payload = {};
      if (url.startsWith("/api/calls?")) payload = {
        total_items: count, items: [{ call_id: `call-${count}`, operator_name: "Оператор", started_at: "2026-10-30T12:00:00+03:00", summary: "Готово" }],
      };
      else if (url.startsWith("/api/operators?")) payload = [];
      else if (url.startsWith("/api/dashboard/summary?")) payload = { total_calls: count, satisfaction: {} };
      else if (url === "/api/sync/status") payload = { status: "never" };
      return { ok: true, json: async () => payload };
    },
  });
  vm.runInContext(script, context);
  return {
    context, document, window, requests, streams, intervals, timers, element,
    setCount(value) { count = value; },
    setFail(value) { fail = value; },
    hold() { let release; gate = new Promise((resolve) => { release = resolve; }); return () => { gate = null; release(); }; },
    runTimers() { const pending = [...timers.values()]; timers.clear(); pending.forEach(({ fn }) => fn()); },
    evaluate(code) { return vm.runInContext(code, context); },
  };
}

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
  assert.equal(app.requests.length, 8);
  release();
  await flush();
  app.runTimers();
  await flush();
  assert.equal(app.requests.length, 12);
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
