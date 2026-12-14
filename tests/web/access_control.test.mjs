import assert from "node:assert/strict";
import test from "node:test";
import { dashboard, flush } from "./dashboard_fixture.mjs";

const submit = { preventDefault() {} };
const reply = (payload, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => payload });
const user = { id: "profile-user", username: "dummy.profile", role: "user", first_name: "Анна", last_name: "Тестовая", password_changed_at: "2026-09-01T12:00:00+03:00" };
const full = (extra = {}) => ({ authenticated: true, user: { ...user }, role: "user", password_change_required: false, csrf_token: "dummy-profile-csrf", ...extra });

for (const role of ["user", "admin"]) {
  test(`${role} is redirected to password change at the server age gate`, async () => {
    const app = dashboard({ sessionState: full({ role, user: { ...user, role, password_expired: true }, password_change_required: true, password_change_reason: "expired" }) });
    await flush();
    assert.equal(app.element("#passwordForm").hidden, false);
    assert.equal(app.element("#dashboardView").hidden, true);
    assert.equal(app.element("#mainMenu").hidden, true);
    assert.equal(app.element("#currentPasswordField").hidden, false);
    assert.equal(app.element("#currentPassword").required, true);
    assert.match(app.element("#passwordExplanation").textContent, /60 дней/);
    assert.equal(app.requests.some(({ url }) => !url.startsWith("/api/auth/")), false);
    await app.evaluate("access.showProfile()");
    await app.evaluate("access.showDashboard()");
    assert.equal(app.element("#passwordForm").hidden, false);
    assert.equal(app.streams.length, 0);
  });
}

test("background session check redirects an already-open dashboard and closes updates", async () => {
  const app = dashboard({ sessionState: full() });
  await flush();
  app.setSession(full({ password_change_required: true, password_change_reason: "expired" }));
  await app.evaluate("access.verifySession()");
  assert.equal(app.element("#passwordForm").hidden, false);
  assert.equal(app.element("#dashboardView").hidden, true);
  assert.equal(app.streams[0].closed, true);
  assert.equal(app.element("#callJournal").innerHTML, "");
});

for (const remember of [false, true]) {
  test(`login sends explicit remember choice ${remember}`, async () => {
    const app = dashboard({ sessionState: null });
    await flush();
    app.setAuthHandler((url) => url.endsWith("/login") ? reply(full()) : null);
    app.element("#loginRemember").checked = remember;
    app.element("#loginUsername").value = "dummy.profile";
    app.element("#loginPassword").value = "DummyCurrentPassword!42";
    await app.element("#loginForm").listeners.submit(submit);
    const request = app.requests.find(({ url }) => url.endsWith("/login"));
    assert.equal(JSON.parse(request.body).remember_me, remember);
  });
}

test("expired-password form requires current password and stays open on a wrong one", async () => {
  const app = dashboard({ sessionState: full({ password_change_required: true, password_change_reason: "expired" }) });
  await flush();
  app.element("#newPassword").value = "DummyChangedPassword!42";
  app.element("#confirmPassword").value = "DummyChangedPassword!42";
  await app.element("#passwordForm").listeners.submit(submit);
  assert.match(app.element("#currentPasswordError").textContent, /текущий пароль/i);
  assert.equal(app.requests.some(({ url }) => url.endsWith("/change-password")), false);
  app.element("#currentPassword").value = "WrongDummyPassword!42";
  app.setAuthHandler((url) => url.endsWith("/change-password") ? reply({ code: "current_password_invalid", detail: "Неверный текущий пароль" }, 401) : null);
  await app.element("#passwordForm").listeners.submit(submit);
  const change = app.requests.find(({ url }) => url.endsWith("/change-password"));
  assert.equal(JSON.parse(change.body).current_password, "WrongDummyPassword!42");
  assert.match(app.element("#currentPasswordError").textContent, /Неверный/);
  assert.equal(app.element("#passwordForm").hidden, false);
  assert.equal(app.element("#loginForm").hidden, true);
});

test("administrator creation sends the selected role and defaults to user", async () => {
  const app = dashboard({ sessionState: full({ role: "admin", user: { ...user, role: "admin" } }) });
  await flush();
  app.setAuthHandler((url) => url === "/api/auth/users" ? reply([]) : null);
  await app.evaluate("access.showUsers()");
  app.evaluate('access.openUserAction("create")');
  assert.match(app.element("#userActionFields").innerHTML, /id="createRole"/);
  assert.equal(app.element("#createRole").value, "user");
  app.element("#createRole").value = "admin";
  app.element("#createUsername").value = "backup.admin";
  app.setAuthHandler((url, opts) => opts.method === "POST" ? reply({ user: { username: "backup.admin", role: "admin" }, temporary_password: "DummyTemporaryPassword!42" }, 201) : reply([]));
  await app.element("#userActionForm").listeners.submit(submit);
  assert.equal(JSON.parse(app.requests.find(({ method }) => method === "POST").body).role, "admin");
});

test("role dropdown reuses shared selection, keyboard and registry cleanup", async () => {
  const app = dashboard({ sessionState: full({ role: "admin", user: { ...user, role: "admin" } }) });
  await flush();
  app.setAuthHandler(() => reply([]));
  await app.evaluate("access.showUsers()");
  app.evaluate('access.openUserAction("create")');
  const trigger = app.element("#createRoleTrigger"), menu = app.element("#createRoleMenu");
  trigger.listeners.click();
  assert.equal(menu.hidden, false);
  menu.listeners.click({ target: { closest: () => app.element("#createRoleAdmin") } });
  assert.equal(app.element("#createRole").value, "admin");
  assert.equal(app.element("#createRoleValue").textContent, "Администратор");
  assert.equal(menu.hidden, true);
  trigger.listeners.keydown({ key: "ArrowDown", preventDefault() {} });
  assert.equal(menu.hidden, false);
  menu.listeners.keydown({ key: "Escape", preventDefault() {} });
  assert.equal(menu.hidden, true);
  assert.equal(app.document.activeElement, trigger);
  app.element("#closeUserDialog").listeners.click();
  assert.equal(app.evaluate("customSelects.length"), 0);
});

test("recent passwords do not show a warning and profile round trip preserves call filter drafts", async () => {
  const app = dashboard({ sessionState: full() });
  await flush();
  assert.equal(app.element("#passwordForm").hidden, true);
  app.element("#callSearch").value = "несохранённый поиск";
  await app.evaluate("access.showProfile()");
  assert.equal(app.element("#profileView").hidden, false);
  await app.evaluate("access.showDashboard()");
  assert.equal(app.element("#callSearch").value, "несохранённый поиск");
});

test("temporary-password gate cannot navigate to profile or calls", async () => {
  const app = dashboard({ sessionState: full({ password_change_required: true, password_change_reason: "first_login" }) });
  await flush();
  await app.evaluate("access.showProfile()");
  assert.equal(app.element("#profileView").hidden, true);
  assert.equal(app.element("#passwordForm").hidden, false);
  assert.equal(app.requests.some(({ url }) => !url.startsWith("/api/auth/")), false);
});

test("profile PATCH sends names and CSRF, preserves drafts on background checks, permits clearing", async () => {
  const app = dashboard({ sessionState: full() });
  await flush();
  await app.evaluate("access.showProfile()");
  app.element("#profileFirstName").value = "Мария";
  app.element("#profileLastName").value = "";
  await app.evaluate("access.verifySession()");
  assert.equal(app.element("#profileView").hidden, false);
  assert.equal(app.element("#profileFirstName").value, "Мария");
  app.setAuthHandler((url, opts) => url.endsWith("/profile") ? reply({ ...user, ...JSON.parse(opts.body) }) : null);
  await app.element("#profileForm").listeners.submit(submit);
  const patch = app.requests.find(({ method }) => method === "PATCH");
  assert.equal(patch.url, "/api/auth/profile");
  assert.equal(patch.headers["X-CSRF-Token"], "dummy-profile-csrf");
  assert.deepEqual(JSON.parse(patch.body), { first_name: "Мария", last_name: "" });
  assert.match(app.element("#profileFeedback").textContent, /сохранен/);
});

test("profile validation failure stays visible and keeps entered names", async () => {
  const app = dashboard({ sessionState: full() });
  await flush();
  await app.evaluate("access.showProfile()");
  app.element("#profileFirstName").value = "Тестовое имя";
  app.setAuthHandler((url) => url.endsWith("/profile") ? reply({ detail: "Проверьте имя", code: "invalid_name" }, 422) : null);
  await app.element("#profileForm").listeners.submit(submit);
  assert.match(app.element("#profileError").textContent, /Проверьте имя/);
  assert.equal(app.element("#profileFirstName").value, "Тестовое имя");
});

test("profile password validation checks current, different, policy and confirmation before sending", async () => {
  const app = dashboard({ sessionState: full() });
  await flush();
  await app.evaluate("access.showProfile()");
  await app.element("#profilePasswordForm").listeners.submit(submit);
  assert.match(app.element("#profileCurrentPasswordError").textContent, /текущий пароль/i);
  app.element("#profileCurrentPassword").value = "DummyCurrentPassword!42";
  for (const [password, confirmation, errorId, pattern] of [
    ["short!", "short!", "#profileNewPasswordError", /15/],
    ["DummyCurrentPassword!42", "DummyCurrentPassword!42", "#profileNewPasswordError", /отличаться/],
    ["DummyChangedPassword!42", "different", "#profileConfirmPasswordError", /не совпадают/],
  ]) {
    app.element("#profileNewPassword").value = password;
    app.element("#profileConfirmPassword").value = confirmation;
    await app.element("#profilePasswordForm").listeners.submit(submit);
    assert.match(app.element(errorId).textContent, pattern);
  }
  assert.equal(app.requests.some(({ url }) => url.endsWith("/change-password")), false);
});

test("profile password change rotates CSRF, clears warning and stays in profile", async () => {
  const updated = full({ csrf_token: "dummy-rotated", user: { ...user, password_changed_at: "2026-11-06T10:00:00+03:00", password_expired: false } });
  const app = dashboard({ sessionState: full({ password_warning: true }) });
  await flush();
  await app.evaluate("access.showProfile()");
  app.setAuthHandler((url) => url.endsWith("/change-password") ? reply(updated) : url.endsWith("/logout") ? reply(null, 204) : null);
  app.setSession(updated);
  app.element("#profileCurrentPassword").value = "DummyCurrentPassword!42";
  app.element("#profileNewPassword").value = "DummyChangedPassword!42";
  app.element("#profileConfirmPassword").value = "DummyChangedPassword!42";
  await app.element("#profilePasswordForm").listeners.submit(submit);
  const change = app.requests.find(({ url }) => url.endsWith("/change-password"));
  assert.deepEqual(JSON.parse(change.body), { current_password: "DummyCurrentPassword!42", new_password: "DummyChangedPassword!42", confirm_password: "DummyChangedPassword!42" });
  assert.equal(change.headers["X-CSRF-Token"], "dummy-profile-csrf");
  assert.equal(app.element("#profileView").hidden, false);
  assert.equal(app.element("#passwordChanged").hidden, true);
  assert.equal(app.element("#passwordForm").hidden, true);
  assert.match(app.element("#profilePasswordFeedback").textContent, /Пароль изменён/);
  assert.equal(app.element("#profileCurrentPassword").value, "");
  assert.equal(app.element("#profileNewPassword").value, "");
  await app.element("#logout").listeners.click();
  assert.equal(app.requests.find(({ url }) => url.endsWith("/logout")).headers["X-CSRF-Token"], "dummy-rotated");
});

test("incorrect current password is shown by its field and leaving profile clears passwords", async () => {
  const app = dashboard({ sessionState: full() });
  await flush();
  await app.evaluate("access.showProfile()");
  app.setAuthHandler((url) => url.endsWith("/change-password") ? reply({ code: "current_password_invalid", detail: "Неверный текущий пароль" }, 401) : null);
  app.element("#profileCurrentPassword").value = "DummyCurrentPassword!42";
  app.element("#profileNewPassword").value = "DummyChangedPassword!42";
  app.element("#profileConfirmPassword").value = "DummyChangedPassword!42";
  await app.element("#profilePasswordForm").listeners.submit(submit);
  assert.match(app.element("#profileCurrentPasswordError").textContent, /Неверный текущий пароль/);
  assert.equal(app.element("#profileView").hidden, false);
  await app.evaluate("access.showDashboard()");
  assert.equal(app.element("#profileCurrentPassword").value, "");
  assert.equal(app.element("#profileNewPassword").value, "");
});

test("failed profile password CSRF is revalidated before the user retries", async () => {
  const app = dashboard({ sessionState: full() });
  await flush();
  await app.evaluate("access.showProfile()");
  const rotated = full({ csrf_token: "csrf-from-another-tab" });
  app.setSession(rotated);
  let attempts = 0;
  app.setAuthHandler((url) => url.endsWith("/change-password")
    ? ++attempts === 1 ? reply({ code: "csrf_failed", detail: "Обновите сессию" }, 403) : reply(rotated)
    : null);
  app.element("#profileCurrentPassword").value = "DummyCurrentPassword!42";
  app.element("#profileNewPassword").value = "DummyChangedPassword!42";
  app.element("#profileConfirmPassword").value = "DummyChangedPassword!42";
  await app.element("#profilePasswordForm").listeners.submit(submit);
  await app.element("#profilePasswordForm").listeners.submit(submit);
  const changes = app.requests.filter(({ url }) => url.endsWith("/change-password"));
  assert.equal(changes[1].headers["X-CSRF-Token"], "csrf-from-another-tab");
  assert.equal(app.element("#profileView").hidden, false);
});

test("employee identity escapes names, age alone stays active, admin editing includes reset", async () => {
  const records = [{ ...user, role: "admin", first_name: "<Ирина>", last_name: "Демо" }, { ...user, id: "empty", first_name: "", last_name: "", password_expired: true }];
  const app = dashboard();
  await flush();
  app.setAuthHandler((url) => url.endsWith("/users") ? reply(records) : null);
  await app.evaluate("access.showUsers()");
  const rows = app.element("#usersList").innerHTML.split("<tr>").slice(1);
  assert.match(rows[0], /&lt;Ирина&gt; Демо/);
  assert.match(rows[0], /dummy\.profile/);
  assert.doesNotMatch(app.element("#usersList").innerHTML, /@dummy/);
  assert.equal((rows[0].match(/data-user-action=/g) || []).length, 1);
  assert.match(rows[0], /data-user-action="edit"[^>]*>Изменить</);
  assert.match(rows[1], /Имя не указано/);
  assert.match(rows[1], /Активен/);
  assert.deepEqual([...rows[1].matchAll(/data-user-action="([^"]+)"/g)].map((match) => match[1]), ["edit", "block", "delete"]);
  assert.equal(app.element("#userCount").textContent, "2 учётные записи · 1 администратор");
  app.evaluate('access.openUserAction("edit","profile-user")');
  assert.equal(app.element("#userDialog").open, true);
  assert.equal(app.element("#userActionTitle").textContent, "Изменить пользователя");
  assert.match(app.element("#userActionFields").innerHTML, /data-user-reset/);
  assert.doesNotMatch(app.element("#userActionFields").innerHTML, /Необязательно|любое время|@/);
  assert.equal(app.element("#editFirstName").value, "<Ирина>");
  app.element("#editFirstName").value = "Новое имя";
  app.element("#editLastName").value = "";
  app.setAuthHandler((url, opts) => opts.method === "PATCH" ? reply({ ...records[0], ...JSON.parse(opts.body) }) : url.endsWith("/users") ? reply(records) : null);
  await app.element("#userActionForm").listeners.submit(submit);
  const patch = app.requests.find(({ method }) => method === "PATCH");
  assert.equal(patch.url, "/api/auth/users/profile-user");
  assert.equal(patch.headers["X-CSRF-Token"], "dummy-csrf");
  assert.deepEqual(JSON.parse(patch.body), { first_name: "Новое имя", last_name: "" });
});

test("password reset lives in the edit dialog and returns to it with name drafts", async () => {
  const records = [{ ...user, id: "dummy-admin", username: "dummy.admin", role: "admin" }, { ...user, id: "operator", username: "dummy.operator", first_name: "Анна", last_name: "Тестовая" }];
  const app = dashboard();
  await flush();
  app.setAuthHandler((url, opts) => url.endsWith("/operator/reset-password")
    ? reply({ user: { id: "operator", username: "dummy.operator" }, temporary_password: "DummyTemporaryPassword!42" })
    : url.endsWith("/users") && opts.method === "GET" ? reply(records) : null);
  await app.evaluate("access.showUsers()");
  const reset = { target: { closest: (selector) => selector === "[data-user-reset]" ? {} : null } };
  app.evaluate('access.openUserAction("edit","operator")');
  assert.match(app.element("#userActionFields").innerHTML, /data-user-reset[^>]*>Сбросить пароль</);
  app.element("#editFirstName").value = "Черновик";
  await app.element("#userActionFields").listeners.click(reset);
  assert.equal(app.element("#userDialog").dataset.mode, "reset-password");
  assert.equal(app.element("#userActionTitle").textContent, "Сбросить пароль?");
  await app.element("#cancelUserAction").listeners.click();
  assert.equal(app.element("#userDialog").open, true);
  assert.equal(app.element("#userDialog").dataset.mode, "edit");
  assert.equal(app.element("#editFirstName").value, "Черновик");
  await app.element("#userActionFields").listeners.click(reset);
  let prevented = false;
  await app.element("#userDialog").listeners.cancel({ preventDefault() { prevented = true; } });
  assert.equal(prevented, true);
  assert.equal(app.element("#userDialog").dataset.mode, "edit");
  await app.element("#userActionFields").listeners.click(reset);
  await app.element("#userActionForm").listeners.submit(submit);
  assert.ok(app.requests.some(({ url, method }) => url === "/api/auth/users/operator/reset-password" && method === "POST"));
  assert.equal(app.element("#userDialog").dataset.mode, "credentials");
  assert.equal(app.element("#userActionTitle").textContent, "Пароль сброшен");
  await app.element("#userActionForm").listeners.submit(submit);
  assert.equal(app.element("#userDialog").open, true);
  assert.equal(app.element("#userDialog").dataset.mode, "edit");
  assert.equal(app.element("#editFirstName").value, "Черновик");
  await app.element("#closeUserDialog").listeners.click();
  assert.equal(app.element("#userDialog").open, false);
  app.evaluate('access.openUserAction("reset-password","dummy-admin")');
  assert.equal(app.element("#userDialog").open, true);
});

test("creation sends optional names and still accepts username alone", async () => {
  const app = dashboard();
  await flush();
  app.setAuthHandler((url, opts) => url.endsWith("/users") ? reply(opts.method === "POST" ? { user: { id: "created", username: "dummy.new" }, temporary_password: "DummyTemporaryPassword!42" } : []) : null);
  await app.evaluate("access.showUsers()");
  for (const names of [{ first_name: "Анна", last_name: "Тестовая" }, { first_name: "", last_name: "" }]) {
    app.evaluate('access.openUserAction("create")');
    app.element("#createUsername").value = "dummy.new";
    app.element("#createFirstName").value = names.first_name;
    app.element("#createLastName").value = names.last_name;
    await app.element("#userActionForm").listeners.submit(submit);
    const create = app.requests.findLast(({ method }) => method === "POST");
    assert.deepEqual(JSON.parse(create.body), { username: "dummy.new", role: "user", ...names });
    app.element("#closeUserDialog").listeners.click();
  }
});

test("profile save after logout cannot restore private names or feedback", async () => {
  const app = dashboard({ sessionState: full() });
  await flush();
  await app.evaluate("access.showProfile()");
  let release;
  app.setAuthHandler((url) => url.endsWith("/profile") ? new Promise(resolve => { release = resolve; }) : url.endsWith("/logout") ? reply(null, 204) : null);
  const pending = app.element("#profileForm").listeners.submit(submit);
  await app.element("#logout").listeners.click();
  release(reply({ ...user, first_name: "Late private name" }));
  await pending;
  assert.equal(app.element("#profileFirstName").value, "");
  assert.equal(app.element("#profileUsername").textContent, "");
  assert.equal(app.element("#profileFeedback").textContent, "");
  assert.equal(app.element("#loginForm").hidden, false);
});

test("identity replacement clears profile drafts, passwords and cached user administration", async () => {
  const app = dashboard();
  await flush();
  app.setAuthHandler((url) => url.endsWith("/users") ? reply([{ ...user, role: "admin" }]) : null);
  await app.evaluate("access.showUsers()");
  await app.evaluate("access.showProfile()");
  app.element("#profileFirstName").value = "Private draft";
  app.element("#profileCurrentPassword").value = "DummyCurrentPassword!42";
  app.setSession(full({ csrf_token: "another-session" }));
  await app.evaluate("access.verifySession()");
  assert.equal(app.element("#profileFirstName").value, "");
  assert.equal(app.element("#profileCurrentPassword").value, "");
  assert.equal(app.element("#usersList").innerHTML, "");
  assert.equal(app.element("#navUsers").hidden, true);
});

test("different-from-current rule waits for the current password", async () => {
  const app = dashboard({ sessionState: full() });
  await flush();
  await app.evaluate("access.showProfile()");
  app.element("#profileNewPassword").value = "DummyChangedPassword!42";
  await app.element("#profileNewPassword").listeners.input();
  assert.equal(app.element("#profilePasswordRule-different").attributes["data-met"], "false");
  app.element("#profileCurrentPassword").value = "DummyCurrentPassword!42";
  await app.element("#profileCurrentPassword").listeners.input();
  assert.equal(app.element("#profilePasswordRule-different").attributes["data-met"], "true");
});


test("admin self reset preserves issued credentials while locking private views", async () => {
  const app = dashboard();
  await flush();
  app.setAuthHandler((url, opts) => url.endsWith("/dummy-admin/reset-password")
    ? reply({ user: { id: "dummy-admin", username: "dummy.admin" }, temporary_password: "DummyAdminReset!42" })
    : url.endsWith("/users") && opts.method === "GET" ? reply([{ id: "dummy-admin", username: "dummy.admin", role: "admin" }]) : null);
  await app.evaluate("access.showUsers()");
  app.evaluate('access.openUserAction("edit", "dummy-admin")');
  assert.match(app.element("#userActionFields").innerHTML, /data-user-reset/);
  await app.element("#userActionFields").listeners.click({ target: { closest: () => ({}) } });
  await app.element("#userActionForm").listeners.submit(submit);
  app.setSession(null);
  await app.evaluate("access.verifySession()");
  assert.equal(app.element("#userDialog").open, true);
  assert.match(app.element("#userActionFields").innerHTML, /DummyAdminReset!42/);
  assert.equal(app.element("#usersList").innerHTML, "");
  assert.equal(app.element("#mainMenu").hidden, true);
  assert.equal(app.element("#dashboardView").hidden, true);
  await app.element("#userActionForm").listeners.submit(submit);
  assert.equal(app.element("#userDialog").open, false);
  assert.equal(app.element("#userActionFields").innerHTML, "");
  assert.equal(app.element("#loginForm").hidden, false);
});


test("user subtitle counts administrators from the returned records", async () => {
  const app = dashboard();
  await flush();
  app.setAuthHandler((url) => url.endsWith("/users") ? reply([
    { id: "admin-one", username: "dummy.one", role: "admin" },
    { id: "admin-two", username: "dummy.two", role: "admin" },
    { ...user },
  ]) : null);
  await app.evaluate("access.showUsers()");
  assert.equal(app.element("#userCount").textContent, "3 учётные записи · 2 администратора");
});
