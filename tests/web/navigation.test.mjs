import assert from "node:assert/strict";
import test from "node:test";
import { createNavigation } from "../../src/call_analytics/web_static/assets/navigation.js";

function fixture(reduced = false) {
  const classes = new Set();
  const elements = new Map();
  let focused = "";
  const animations = [];
  function el(id) {
    if (!elements.has(id)) elements.set(id, {
      id, open: false, hidden: false, attributes: {}, listeners: {},
      classList: { add(v) { classes.add(v); }, remove(v) { classes.delete(v); } },
      setAttribute(k, v) { this.attributes[k] = v; },
      addEventListener(k, fn) { this.listeners[k] = fn; },
      showModal() { this.open = true; },
      close() { this.open = false; this.listeners.close?.(); },
      focus() { focused = id; },
      contains(node) { return node?.id !== "body"; },
      getClientRects() { return [{}]; },
      querySelectorAll() { return ["#closeNavigation", "#navCalls", "#navProfile", "#navUsers", "#openCriteria", "#logout"].map(el); },
      animate() { let finish; const finished = new Promise(r => { finish = r; }); const a = {finished, cancel: finish, finish}; animations.push(a); return a; },
    });
    return elements.get(id);
  }
  const document = { querySelector: el, body: el("body"), get activeElement() { return el(focused); } };
  const window = { matchMedia: () => ({matches: reduced}) };
  const nav = createNavigation({document, window});
  return {nav, el, animations, classes, focused: () => focused};
}
test("opening uses native modal focus isolation and expanded state", () => {
  const f = fixture();
  f.nav.open();
  assert.equal(f.el("#navigationDialog").open, true);
  assert.equal(f.el("#menuToggle").attributes["aria-expanded"], "true");
  assert.equal(f.focused(), "#closeNavigation");
  f.nav.open();
  assert.equal(f.animations.length, 1);
});
test("Tab and Shift+Tab wrap between visible drawer controls", () => {
  const f = fixture(true);
  f.nav.open();
  f.el("#navigationDialog").listeners.keydown({key:"Tab",shiftKey:true,preventDefault() {}});
  assert.equal(f.focused(), "#logout");
  f.el("#navigationDialog").listeners.keydown({key:"Tab",shiftKey:false,preventDefault() {}});
  assert.equal(f.focused(), "#closeNavigation");
});
test("reduced motion closes immediately and returns focus", () => {
  const f = fixture(true);
  f.nav.open();
  f.nav.close();
  assert.equal(f.el("#navigationDialog").open, false);
  assert.equal(f.el("#menuToggle").attributes["aria-expanded"], "false");
  assert.equal(f.focused(), "#menuToggle");
  assert.equal(f.animations.length, 0);
});
test("Escape and backdrop request animated close", async () => {
  for (const kind of ["cancel", "click"]) {
    const f = fixture();
    f.nav.open();
    f.el("#navigationDialog").listeners[kind]({target:f.el("#navigationDialog"), preventDefault() {}});
    f.animations.at(-1).finish();
    await Promise.resolve(); await Promise.resolve();
    assert.equal(f.el("#navigationDialog").open, false);
  }
});
test("view changes cancel a pending close without stale callbacks", async () => {
  const f = fixture();
  f.nav.open(); f.nav.close();
  f.nav.close({immediate:true, restoreFocus:false});
  f.nav.open();
  for (const a of f.animations.slice(0, -1)) a.finish();
  await Promise.resolve(); await Promise.resolve();
  assert.equal(f.el("#navigationDialog").open, true);
  assert.equal(f.el("#menuToggle").attributes["aria-expanded"], "true");
});

test("profile selection closes the navigation drawer", () => {
  const f = fixture(true); f.nav.open();
  f.el("#navProfile").listeners.click();
  assert.equal(f.el("#navigationDialog").open, false);
});
