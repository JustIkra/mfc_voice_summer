import { readFileSync } from "node:fs";
import vm from "node:vm";

const navigationScript = readFileSync(new URL("../../src/call_analytics/web_static/assets/navigation.js", import.meta.url), "utf8");
const accessScript = readFileSync(new URL("../../src/call_analytics/web_static/assets/access.js", import.meta.url), "utf8");
const script = readFileSync(new URL("../../src/call_analytics/web_static/assets/app.js", import.meta.url), "utf8");
export const flush = () => new Promise(setImmediate);

export function dashboard({ eventSource = true, sessionState = { authenticated:true, user:{id:"dummy-admin",username:"dummy.admin",role:"admin"},role:"admin",password_change_required:false,csrf_token:"dummy-csrf" } } = {}) {
  let currentSession = sessionState;
  let authHandler = null;
  let dataHandler = null;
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
      listeners: {}, dataset: id === "#createRoleAdmin" ? { selectValue: "admin" } : id === "#createRoleUser" ? { selectValue: "user" } : {}, attributes: {}, open: false, type: "password",
      classList: { toggle() {}, add() {}, remove() {} },
      setAttribute(name, value) { this.attributes[name] = value; }, removeAttribute(name) { delete this.attributes[name]; if(name === "href") delete this.href; }, focus() { document.activeElement = this; }, reset() {}, contains() { return false; },
      querySelector(selector) {
        if (id !== "#createRoleControl") return null;
        return element({ 'input[type="hidden"]': "#createRole", "[aria-haspopup=\'listbox\']": "#createRoleTrigger", "[role=\'listbox\']": "#createRoleMenu", ".custom-select-trigger > span:first-child": "#createRoleValue" }[selector]);
      }, showModal() { this.open = true; }, close() { this.open = false; },
      addEventListener(type, listener) { const prior=this.listeners[type]; this.listeners[type]=prior ? (...args)=>Promise.all([prior(...args),listener(...args)]) : listener; },
      querySelectorAll() {
        if (id !== "#createRoleMenu") return [];
        return [["User", "user", "Пользователь"], ["Admin", "admin", "Администратор"]].map(([name, value, label]) => {
          const option = element(`#createRole${name}`);
          option.dataset.selectValue = value;
          option.textContent = label;
          return option;
        });
      },
    });
    return elements.get(id);
  }
  const document = {
    hidden: false, listeners: {}, body: {dataset:{}, classList: { add() {}, remove() {} }},
    querySelector(id) { return id === "#metricReview" ? null : element(id); },
    querySelectorAll() { return []; },
    addEventListener(type, listener) { const prior=this.listeners[type]; this.listeners[type]=prior ? (...args)=>{prior(...args);listener(...args);} : listener; },
  };
  class EventSource {
    constructor(url) { this.url = url; this.listeners = {}; this.closed = false; streams.push(this); }
    addEventListener(type, listener) { const prior=this.listeners[type]; this.listeners[type]=prior ? (...args)=>{prior(...args);listener(...args);} : listener; }
    emit(type) { this.listeners[type]?.(); }
    close() { this.closed = true; }
  }
  const window = {
    listeners: {},
    matchMedia() { return { matches: true }; },
    setTimeout(fn, delay) { const id = ++nextTimer; timers.set(id, { fn, delay }); return id; },
    clearTimeout(id) { timers.delete(id); },
    setInterval(fn, delay) { intervals.push({ fn, delay }); },
    addEventListener(type, listener) { const prior=this.listeners[type]; this.listeners[type]=prior ? (...args)=>{prior(...args);listener(...args);} : listener; },
  };
  if (eventSource) window.EventSource = EventSource;
  const context = vm.createContext({
    document, window, EventSource, AbortController, URLSearchParams, Intl, Date,
    async fetch(url, options) {
      requests.push({ url, signal: options.signal, method: options.method, headers:options.headers, body:options.body });
      if (url.startsWith("/api/auth/")) {
        if (authHandler) { const result = await authHandler(url, options); if (result) return result; }
        return {ok:!!currentSession,status:currentSession ? 200 : 401,json:async()=>currentSession || {detail:"Требуется вход в систему"}};
      }
      if (dataHandler) { const result = await dataHandler(url, options); if (result) return result; }
      if (gate) await gate;
      if (fail) throw new Error("Offline");
      let payload = {};
      if (url.startsWith("/api/calls?")) payload = {
        total_items: count, items: [{ call_id: `call-${count}`, operator_name: "Оператор", started_at: "2026-10-30T12:00:00+03:00", summary: "Готово" }],
      };
      else if (url.startsWith("/api/operators?")) payload = [];
      else if (url.startsWith("/api/dashboard/summary?")) {
        payload = { total_calls: count, satisfaction: {} };
        if (new URLSearchParams(url.split("?")[1]).get("report_version") === "legacy") payload.report_version = "legacy";
      }
      else if (url === "/api/sync/status") payload = { status: "never" };
      return { ok: true, json: async () => payload };
    },
  });
  vm.runInContext(navigationScript.replace(/^export /gm, ""), context);
  vm.runInContext(accessScript.replace(/^export /gm, ""), context);
  vm.runInContext(script.replace(/^import .*\n/gm, ""), context);
  return {
    context, document, window, requests, streams, intervals, timers, element,
    setSession(value) { currentSession = value; },
    setAuthHandler(value) { authHandler = value; },
    setDataHandler(value) { dataHandler = value; },
    setCount(value) { count = value; },
    setFail(value) { fail = value; },
    hold() { let release; gate = new Promise((resolve) => { release = resolve; }); return () => { gate = null; release(); }; },
    runTimers() { const pending = [...timers.values()]; timers.clear(); pending.forEach(({ fn }) => fn()); },
    evaluate(code) { return vm.runInContext(code, context); },
  };
}
