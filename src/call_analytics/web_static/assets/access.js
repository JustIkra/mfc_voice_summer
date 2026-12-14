export function createAccessUI({ onUnlock, onLock, registerSelect, onNavigate = () => {} }) {
  const el = (id) => document.querySelector(`#${id}`);
  let session = null;
  let view = "checking";
  let version = 0;
  let verification = null;
  let users = [];
  let usersRequest = 0;
  let selected = null;
  let issued = null;
  let dialogMode = "";
  let returnEdit = null;
  let loginBusy = false;
  let changeBusy = false;
  let mutationBusy = false;
  let logoutBusy = false;
  let profileBusy = false;
  let disposeRoleSelect = null;

  const fullViews = ["dashboard", "profile", "users"];
  const expiredPassword = () => session?.password_change_reason === "expired";
  const passwordDate = (user) => user?.password_changed_at && Number.isFinite(new Date(user.password_changed_at).getTime())
    ? new Intl.DateTimeFormat("ru-RU", { timeZone: "Europe/Moscow" }).format(new Date(user.password_changed_at)) : "Ещё не менялся";

  function render() {
    const full = !!session && !session.password_change_required && fullViews.includes(view);
    document.body.dataset.view = view;
    el("authView").hidden = full;
    el("dashboardView").hidden = view !== "dashboard";
    el("usersView").hidden = view !== "users";
    el("profileView").hidden = view !== "profile";
    el("loginForm").hidden = !["login", "reset-issued"].includes(view);
    el("passwordForm").hidden = view !== "change";
    el("passwordChanged").hidden = view !== "changed";
    el("accessStatus").hidden = !["checking", "error", "logout-error"].includes(view);
    el("retryAccess").hidden = view === "checking";
    el("mainMenu").hidden = !full;
    el("syncStatus").hidden = view !== "dashboard";
    el("navUsers").hidden = !full || session?.role !== "admin";
    el("navProfile").hidden = !full;
    el("currentPasswordField").hidden = view !== "change" || !expiredPassword();
    el("currentPassword").required = view === "change" && expiredPassword();
    el("sessionUsername").textContent = session?.user?.username || "";
    el("sessionRole").textContent = session?.role === "admin" ? "Администратор" : "Пользователь";
    el("navCalls").setAttribute("aria-current", view === "dashboard" ? "page" : "false");
    el("navUsers").setAttribute("aria-current", view === "users" ? "page" : "false");
    el("navProfile").setAttribute("aria-current", view === "profile" ? "page" : "false");
    el("passwordExplanation").textContent = expiredPassword()
      ? "Прошло 60 дней с последней смены пароля. Чтобы продолжить работу, создайте новый пароль."
      : "Временный пароль действует только до первой смены.";
    if (full) {
      el("profileUsername").textContent = session.user.username;
      el("profileRole").textContent = session.role === "admin" ? "Администратор" : "Пользователь";
      el("profilePasswordDate").textContent = passwordDate(session.user);
    }
  }

  function clearCredentials() {
    disposeRoleSelect?.();
    disposeRoleSelect = null;
    issued = null;
    returnEdit = null;
    selected = null;
    dialogMode = "";
    el("userActionFields").innerHTML = "";
    el("userActionError").textContent = "";
  }

  function clearPasswords() {
    for (const id of ["loginPassword", "currentPassword", "newPassword", "confirmPassword", "profileCurrentPassword", "profileNewPassword", "profileConfirmPassword"]) {
      el(id).value = "";
      el(id).type = "password";
    }
    document.querySelectorAll("[data-password-toggle]").forEach((button) => {
      button.textContent = "Показать";
      button.setAttribute("aria-pressed", "false");
    });
    updateProfileRules();
  }

  function clearProfile() {
    for (const id of ["profileFirstName", "profileLastName"]) el(id).value = "";
    for (const id of ["profileUsername", "profileRole", "profilePasswordDate", "profileFeedback", "profilePasswordFeedback", "profileError", "profileCurrentPasswordError", "profileNewPasswordError", "profileConfirmPasswordError"]) el(id).textContent = "";
  }

  function setView(next) {
    const changed = next !== view;
    if (changed && view === "profile") clearPasswords();
    view = next;
    if (changed) onNavigate();
    if (next === "checking") el("accessMessage").textContent = "Проверяем вход…";
    if (!["users", "reset-issued"].includes(next)) {
      clearCredentials();
      el("userDialog").close();
    }
    if (!fullViews.includes(next)) {
      users = [];
      clearProfile();
      el("userCount").textContent = "";
      el("usersList").innerHTML = "";
    }
    if (changed) {
      if (!fullViews.includes(next)) clearPasswords();
      if (next === "dashboard") onUnlock();
      else onLock(next);
    }
    render();
    if (changed && next === "login") el("loginUsername").focus();
    if (changed && next === "change") el(expiredPassword() ? "currentPassword" : "newPassword").focus();
    if (changed && next === "changed") el("continueToCalls").focus();
    if (changed && next === "profile") el("profileTitle").focus();
  }

  function expire(message = "Сессия завершена. Войдите снова.") {
    version++;
    session = null;
    el("loginRemember").checked = false;
    clearPasswords();
    setView("login");
    el("loginError").textContent = message;
  }

  async function request(path, { method = "GET", body } = {}) {
    const headers = { Accept: "application/json" };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (method !== "GET" && path !== "login" && session?.csrf_token) headers["X-CSRF-Token"] = session.csrf_token;
    let response;
    try {
      response = await fetch(`/api/auth/${path}`, {
        method, headers, credentials: "same-origin", cache: "no-store",
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      });
    } catch {
      throw new Error("Нет соединения с сервером. Повторите попытку.");
    }
    if (response.status === 204) return null;
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = new Error(typeof payload.detail === "string" ? payload.detail : "Не удалось выполнить действие. Повторите попытку.");
      error.status = response.status;
      error.code = payload.code;
      throw error;
    }
    return payload;
  }

  function accept(payload, { afterChange = false } = {}) {
    if (payload?.authenticated !== true || typeof payload.user?.id !== "string" || !payload.user.id || !["admin", "user"].includes(payload.role)
      || typeof payload.csrf_token !== "string" || !payload.csrf_token || typeof payload.password_change_required !== "boolean") {
      throw new Error("Не удалось проверить доступ. Повторите попытку.");
    }
    const identityChanged = session && session.user.id !== payload.user.id;
    if (session?.csrf_token !== payload.csrf_token || identityChanged) version++;
    session = payload;
    if (identityChanged) {
      clearPasswords();
      clearProfile();
      clearCredentials();
      users = [];
      el("usersList").innerHTML = "";
      el("userCount").textContent = "";
      el("userDialog").close();
      onLock("checking");
    }
    if (payload.password_change_required) setView("change");
    else if (afterChange) setView("changed");
    else if (view === "changed") render();
    else if (!identityChanged && (view === "profile" || (view === "users" && payload.role === "admin"))) render();
    else {
      if (identityChanged && view === "dashboard") onUnlock();
      setView("dashboard");
    }
  }

  async function verifySession({ duringChange = false } = {}) {
    if (logoutBusy || view === "reset-issued" || view === "logout-error" || loginBusy || (changeBusy && !duringChange)) return false;
    if (verification?.version === version) return verification.promise;
    const ticket = version;
    const pending = (async () => {
      try {
        const payload = await request("session");
        if (ticket !== version) return false;
        accept(payload);
        return true;
      } catch (error) {
        if (ticket !== version) return false;
        if (error.status === 401) expire(view === "checking" ? "" : undefined);
        else {
          setView("error");
          el("accessMessage").textContent = error.message;
        }
        return false;
      } finally {
        if (verification?.promise === pending) verification = null;
      }
    })();
    verification = { version: ticket, promise: pending };
    return pending;
  }

  async function handleError(error, target) {
    if (error.status === 401) expire();
    else if (error.status === 403 && ["password_change_required", "admin_required"].includes(error.code)) {
      version++;
      setView("checking");
      await verifySession({ duringChange: true });
    } else {
      if (error.code === "csrf_failed") await verifySession({ duringChange: true });
      target.textContent = error.message;
    }
  }

  function passwordRules(value) {
    return { length: [...value].length >= 15, special: /[^\p{L}\p{N}]/u.test(value), clean: !/[\s\p{C}]/u.test(value) };
  }

  function updateRules() {
    const rules = passwordRules(el("newPassword").value);
    for (const key of ["length", "special", "clean"]) {
      el(`passwordRule-${key}`).classList.toggle("is-met", rules[key]);
      el(`passwordRule-${key}`).setAttribute("data-met", String(rules[key]));
    }
  }

  function updateProfileRules() {
    const value = el("profileNewPassword").value;
    const current = el("profileCurrentPassword").value;
    const rules = { ...passwordRules(value), different: !!current && value !== current };
    for (const [key, passes] of Object.entries(rules)) {
      const met = !!value && passes;
      el(`profilePasswordRule-${key}`).classList.toggle("is-met", met);
      el(`profilePasswordRule-${key}`).setAttribute("data-met", String(met));
    }
  }

  function showProfile() {
    if (!session || session.password_change_required) return;
    if (view !== "profile") {
      setView("profile");
      el("profileFirstName").value = session.user.first_name || "";
      el("profileLastName").value = session.user.last_name || "";
      for (const id of ["profileFeedback", "profileError", "profilePasswordFeedback", "profileCurrentPasswordError", "profileNewPasswordError", "profileConfirmPasswordError"]) el(id).textContent = "";
    }
  }

  function updateOwnUser(user) {
    if (!user || user.id !== session?.user?.id) throw new Error("Не удалось обновить профиль. Повторите попытку.");
    session = { ...session, user };
    render();
  }

  el("profileForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (view !== "profile" || !session || session.password_change_required || profileBusy || changeBusy) return;
    profileBusy = true;
    const ticket = version;
    el("profileSubmit").disabled = true;
    el("profileSubmit").textContent = "Сохраняем…";
    el("profileError").textContent = "";
    el("profileFeedback").textContent = "";
    try {
      const result = await request("profile", { method: "PATCH", body: { first_name: el("profileFirstName").value.trim(), last_name: el("profileLastName").value.trim() } });
      if (ticket !== version) return;
      updateOwnUser(result);
      if (view === "profile") {
        el("profileFirstName").value = result.first_name || "";
        el("profileLastName").value = result.last_name || "";
        el("profileFeedback").textContent = "Личные данные сохранены";
      }
    } catch (error) {
      if (ticket === version) await handleError(error, el("profileError"));
    } finally {
      profileBusy = false;
      el("profileSubmit").disabled = false;
      el("profileSubmit").textContent = "Сохранить изменения";
    }
  });

  el("profilePasswordForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (view !== "profile" || !session || session.password_change_required || changeBusy || profileBusy) return;
    for (const id of ["profileCurrentPasswordError", "profileNewPasswordError", "profileConfirmPasswordError", "profilePasswordFeedback"]) el(id).textContent = "";
    const current = el("profileCurrentPassword").value;
    const password = el("profileNewPassword").value;
    const confirmation = el("profileConfirmPassword").value;
    updateProfileRules();
    if (!current) { el("profileCurrentPasswordError").textContent = "Введите текущий пароль"; return; }
    if (!Object.values(passwordRules(password)).every(Boolean) || [...password].length > 1024) { el("profileNewPasswordError").textContent = "Минимум 15 символов и один спецсимвол, без пробелов."; return; }
    if (current === password) { el("profileNewPasswordError").textContent = "Новый пароль должен отличаться от текущего"; return; }
    if (password !== confirmation) { el("profileConfirmPasswordError").textContent = "Пароли не совпадают"; return; }
    changeBusy = true;
    const ticket = ++version;
    el("profilePasswordSubmit").disabled = true;
    el("profilePasswordSubmit").textContent = "Сохраняем…";
    try {
      const result = await request("change-password", { method: "POST", body: { current_password: current, new_password: password, confirm_password: confirmation } });
      if (ticket !== version) return;
      clearPasswords();
      accept(result);
      if (view === "profile") el("profilePasswordFeedback").textContent = "Пароль изменён";
    } catch (error) {
      if (ticket !== version) return;
      const target = ["current_password_invalid", "current_password_required"].includes(error.code) ? el("profileCurrentPasswordError")
        : error.code === "passwords_mismatch" ? el("profileConfirmPasswordError") : el("profileNewPasswordError");
      if (error.code === "current_password_invalid") target.textContent = error.message;
      else await handleError(error, target);
    } finally {
      changeBusy = false;
      el("profilePasswordSubmit").disabled = false;
      el("profilePasswordSubmit").textContent = "Изменить пароль";
    }
  });
  for (const id of ["profileCurrentPassword", "profileNewPassword"]) el(id).addEventListener("input", updateProfileRules);

  el("loginForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (loginBusy) return;
    loginBusy = true;
    const ticket = ++version;
    el("loginSubmit").disabled = true;
    el("loginSubmit").textContent = "Входим…";
    el("loginError").textContent = "";
    try {
      const payload = await request("login", { method: "POST", body: { username: el("loginUsername").value, password: el("loginPassword").value, remember_me: el("loginRemember").checked === true } });
      if (ticket === version) { clearPasswords(); accept(payload); }
    } catch (error) {
      if (ticket === version) { el("loginPassword").value = ""; el("loginError").textContent = error.message; }
    } finally {
      loginBusy = false;
      el("loginSubmit").disabled = false;
      el("loginSubmit").textContent = "Войти";
    }
  });

  el("passwordForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (changeBusy) return;
    el("currentPasswordError").textContent = "";
    el("newPasswordError").textContent = "";
    el("confirmPasswordError").textContent = "";
    const current = el("currentPassword").value;
    if (expiredPassword() && !current) {
      el("currentPasswordError").textContent = "Введите текущий пароль";
      el("currentPassword").focus();
      return;
    }
    const password = el("newPassword").value;
    const confirmation = el("confirmPassword").value;
    updateRules();
    if (!Object.values(passwordRules(password)).every(Boolean) || [...password].length > 1024) {
      el("newPasswordError").textContent = "Минимум 15 символов и один спецсимвол, без пробелов.";
      return;
    }
    if (password !== confirmation) { el("confirmPasswordError").textContent = "Пароли не совпадают"; return; }
    changeBusy = true;
    const ticket = ++version;
    el("passwordSubmit").disabled = true;
    el("passwordSubmit").textContent = "Сохраняем…";
    try {
      const body = { new_password: password, confirm_password: confirmation, ...(expiredPassword() ? { current_password: current } : {}) };
      const payload = await request("change-password", { method: "POST", body });
      if (ticket === version) { clearPasswords(); accept(payload, { afterChange: true }); }
    } catch (error) {
      if (ticket === version) {
        if (["current_password_required", "current_password_invalid"].includes(error.code)) el("currentPasswordError").textContent = error.message;
        else await handleError(error, error.code === "passwords_mismatch" ? el("confirmPasswordError") : el("newPasswordError"));
      }
    } finally {
      changeBusy = false;
      el("passwordSubmit").disabled = false;
      el("passwordSubmit").textContent = "Сохранить новый пароль";
    }
  });

  el("newPassword").addEventListener("input", updateRules);
  document.querySelectorAll("[data-password-toggle]").forEach((button) => {
    button.addEventListener("click", () => {
      const input = el(button.dataset.passwordToggle);
      const visible = input.type === "password";
      input.type = visible ? "text" : "password";
      button.textContent = visible ? "Скрыть" : "Показать";
      button.setAttribute("aria-pressed", String(visible));
    });
  });

  async function logout() {
    if (logoutBusy) return;
    logoutBusy = true;
    ++version;
    clearPasswords();
    setView("checking");
    try {
      try {
        await request("logout", { method: "POST" });
      } catch (error) {
        if (error.code !== "csrf_failed") throw error;
        const current = await request("session");
        if (typeof current?.csrf_token !== "string" || !current.csrf_token) throw error;
        session = current;
        await request("logout", { method: "POST" });
      }
      expire("");
    } catch (error) {
      if (error.status === 401) expire("");
      else { setView("logout-error"); el("accessMessage").textContent = "Не удалось завершить сеанс. Повторите выход."; }
    } finally { logoutBusy = false; }
  }

  async function showDashboard() {
    if (await verifySession() && session && !session.password_change_required) setView("dashboard");
  }

  async function showUsers() {
    if (!session || session.role !== "admin" || session.password_change_required) return;
    setView("users");
    el("usersError").textContent = "";
    el("retryUsers").hidden = true;
    el("usersList").innerHTML = '<tr><td colspan="5">Загрузка пользователей…</td></tr>';
    const ticket = version;
    const listTicket = ++usersRequest;
    try {
      const result = await request("users");
      if (ticket !== version || view !== "users" || listTicket !== usersRequest) return;
      if (!Array.isArray(result)) throw new Error("Не удалось загрузить пользователей. Повторите попытку.");
      users = result;
      renderUsers();
    } catch (error) {
      if (ticket === version && listTicket === usersRequest) { el("usersList").innerHTML = ""; el("retryUsers").hidden = false; await handleError(error, el("usersError")); }
    }
  }

  function renderUsers() {
    const admins = users.filter((user) => user.role === "admin").length;
    el("userCount").textContent = `${plural(users.length, ["учётная запись", "учётные записи", "учётных записей"])} · ${plural(admins, ["администратор", "администратора", "администраторов"])}`;
    el("usersList").innerHTML = users.map((user) => {
      const blocked = user.status === "blocked" || user.is_blocked;
      const status = blocked ? "blocked" : user.status === "password_change_required" || user.must_change_password ? "change-required" : "active";
      const label = { blocked: "Заблокирован", "change-required": "Требуется смена пароля", active: "Активен" }[status];
      const actions = [["edit", "Изменить"], ...(user.role === "admin" ? [] : [
        [blocked ? "unblock" : "block", blocked ? "Разблокировать" : "Блокировать"], ["delete", "Удалить"],
      ])];
      const buttons = actions.map(([action, title]) => `<button class="button ${action === "delete" ? "text-danger" : "ghost"}" type="button" data-user-action="${action}" data-user-id="${accessEscape(user.id)}">${title}</button>`).join("");
      const name = [user.first_name, user.last_name].filter(Boolean).join(" ") || "Имя не указано";
      return `<tr><td data-label="Сотрудник"><div class="user-identity"><strong>${accessEscape(name)}</strong><span>${accessEscape(user.username)}</span></div></td><td data-label="Роль">${user.role === "admin" ? "Администратор" : "Пользователь"}</td><td data-label="Статус"><span class="pill user-status ${status}">${label}</span></td><td data-label="Смена пароля">${passwordDate(user)}</td><td data-label="Действия"><div class="user-actions">${buttons}</div></td></tr>`;
    }).join("");
  }

  function openUserAction(action, id) {
    if (view !== "users" || session?.role !== "admin" || mutationBusy) return;
    const user = users.find((item) => String(item.id) === String(id));
    if (!["create", "edit", "reset-password", "block", "unblock", "delete"].includes(action)) return;
    if (action !== "create" && (!user || (user.role === "admin" && ["block", "unblock", "delete"].includes(action)))) return;
    clearCredentials();
    el("usersFeedback").textContent = "";
    dialogMode = action;
    el("userDialog").dataset.mode = action;
    selected = user;
    const titles = { create: "Создать пользователя", edit: "Изменить пользователя", "reset-password": "Сбросить пароль?", block: "Заблокировать доступ?", unblock: "Разблокировать доступ?", delete: "Удалить пользователя?" };
    el("userActionTitle").textContent = titles[action] || "";
    el("userActionSubmit").textContent = { create: "Создать пользователя", edit: "Сохранить изменения", "reset-password": "Сбросить пароль", block: "Заблокировать", unblock: "Разблокировать", delete: "Удалить" }[action];
    el("userActionSubmit").classList.toggle("danger", action === "delete");
    el("userActionSubmit").classList.toggle("primary", action !== "delete");
    el("cancelUserAction").hidden = false;
    if (action === "create") {
      el("userActionFields").innerHTML = '<p>Укажите логин. Имя и фамилию можно добавить сейчас или позже. Временный пароль будет создан автоматически.</p><label class="access-field">Логин<input id="createUsername" name="username" autocomplete="off" minlength="3" maxlength="64" pattern="[A-Za-z0-9][A-Za-z0-9._-]{2,63}" required aria-describedby="createUsernameHelp userActionError" /></label><p class="field-help" id="createUsernameHelp">3–64 латинских символа: буквы, цифры, точка, дефис или подчёркивание.</p>' + '<div class="access-field"><span id="createRoleLabel">Роль</span><div class="custom-select" id="createRoleControl" data-custom-select><input id="createRole" type="hidden" name="role" value="user" /><button class="custom-select-trigger" id="createRoleTrigger" type="button" aria-labelledby="createRoleLabel createRoleValue" aria-controls="createRoleMenu" aria-haspopup="listbox" aria-expanded="false"><span id="createRoleValue">Пользователь</span><span class="custom-select-chevron" aria-hidden="true"></span></button><div class="custom-select-menu" id="createRoleMenu" role="listbox" aria-labelledby="createRoleLabel" hidden><button id="createRoleUser" type="button" role="option" data-select-value="user" aria-selected="true">Пользователь</button><button id="createRoleAdmin" type="button" role="option" data-select-value="admin" aria-selected="false">Администратор</button></div></div></div>' + nameFields("create");
      el("createRole").value = "user";
      disposeRoleSelect = registerSelect(el("createRoleControl"));
      el("createFirstName").value = "";
      el("createLastName").value = "";
    } else if (action === "edit") {
      const reset = '<section class="user-password-section" aria-labelledby="userPasswordTitle"><h3 id="userPasswordTitle">Пароль</h3><p>Сброс создаст временный пароль. При следующем входе пользователь задаст новый.</p><button class="button ghost" type="button" data-user-reset>Сбросить пароль</button></section>';
      el("userActionFields").innerHTML = `<p class="action-username">Логин: ${accessEscape(user.username)}</p>${nameFields("edit")}${reset}`;
      el("editFirstName").value = user.first_name || "";
      el("editLastName").value = user.last_name || "";
    } else {
      const message = { "reset-password": "Новый временный пароль будет создан автоматически. Старый пароль перестанет действовать. При следующем входе потребуется сменить пароль.", block: "Пользователь не сможет войти. Все текущие сеансы будут завершены.", unblock: "Пользователь снова сможет войти. Если требуется смена пароля, она останется обязательной.", delete: "Учётная запись будет удалена без возможности восстановления. Пользователь потеряет доступ, текущие сеансы будут завершены." }[action];
      el("userActionFields").innerHTML = `<p class="action-username">${accessEscape(user.username)}</p><p>${message}</p>`;
    }
    if (!el("userDialog").open) el("userDialog").showModal();
  }

  function nameFields(prefix) {
    return `<label class="access-field">Имя<input id="${prefix}FirstName" name="first_name" maxlength="128" autocomplete="off" /></label><label class="access-field">Фамилия<input id="${prefix}LastName" name="last_name" maxlength="128" autocomplete="off" /></label>`;
  }

  function startResetFromEdit() {
    if (dialogMode !== "edit" || !selected || mutationBusy) return;
    const back = { id: selected.id, first_name: el("editFirstName").value, last_name: el("editLastName").value };
    openUserAction("reset-password", back.id);
    if (dialogMode === "reset-password") returnEdit = back;
  }

  function backToEdit() {
    const back = returnEdit;
    openUserAction("edit", back.id);
    if (dialogMode !== "edit") return closeUserDialog();
    el("editFirstName").value = back.first_name;
    el("editLastName").value = back.last_name;
  }

  function closeUserDialog() {
    el("userDialog").close();
    clearCredentials();
    if (view === "reset-issued") setView("login");
  }

  function dismissUserDialog() {
    if (mutationBusy) return;
    if (returnEdit && ["reset-password", "credentials"].includes(dialogMode)) backToEdit();
    else closeUserDialog();
  }

  function showCredentials(result, reset) {
    disposeRoleSelect?.();
    disposeRoleSelect = null;
    if (!result?.user?.username || typeof result.temporary_password !== "string") throw new Error("Не удалось получить временный пароль. Повторите сброс пароля.");
    issued = { username: result.user.username, password: result.temporary_password };
    dialogMode = "credentials";
    el("userDialog").dataset.mode = "credentials";
    selected = null;
    el("userActionTitle").textContent = reset ? "Пароль сброшен" : "Пользователь создан";
    el("userActionFields").innerHTML = `<p>Временный пароль создан автоматически.</p><div class="credential-field"><span>Логин</span><output id="issuedUsername">${accessEscape(issued.username)}</output><button class="button ghost" type="button" data-copy="username">Копировать логин</button></div><div class="credential-field"><span>Временный пароль</span><output id="issuedPassword">${accessEscape(issued.password)}</output><button class="button ghost" type="button" data-copy="password">Копировать пароль</button></div><p class="credential-notice">Передайте данные пользователю. При первом входе потребуется новый пароль. После закрытия этого окна временный пароль больше не показывается.</p>`;
    el("userActionSubmit").textContent = "Готово";
    el("userActionSubmit").classList.remove("danger");
    el("userActionSubmit").classList.add("primary");
    el("cancelUserAction").hidden = true;
  }

  el("userActionForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (mutationBusy) return;
    if (dialogMode === "credentials") { dismissUserDialog(); return; }
    if (view !== "users" || session?.role !== "admin" || !dialogMode) return;
    const action = dialogMode;
    const originalLabel = el("userActionSubmit").textContent;
    const ticket = version;
    mutationBusy = true;
    el("userActionSubmit").textContent = "Выполняем…";
    el("userActionSubmit").disabled = true;
    el("closeUserDialog").disabled = true;
    el("cancelUserAction").disabled = true;
    el("userActionError").textContent = "";
    try {
      const result = action === "create"
        ? await request("users", { method: "POST", body: { username: el("createUsername").value, role: el("createRole").value, first_name: el("createFirstName").value.trim(), last_name: el("createLastName").value.trim() } })
        : action === "edit" ? await request(`users/${encodeURIComponent(selected.id)}`, { method: "PATCH", body: { first_name: el("editFirstName").value.trim(), last_name: el("editLastName").value.trim() } })
        : await request(`users/${encodeURIComponent(selected.id)}${action === "delete" ? "" : `/${action}`}`, { method: action === "delete" ? "DELETE" : "POST" });
      if (ticket !== version || view !== "users") return;
      if (action === "edit" && selected.id === session.user.id) updateOwnUser(result);
      if (action === "reset-password" && selected.id === session.user.id) {
        version++;
        session = null;
        returnEdit = null;
        setView("reset-issued");
        showCredentials(result, true);
        return;
      }
      if (["create", "reset-password"].includes(action)) showCredentials(result, action === "reset-password");
      else { closeUserDialog(); el("usersFeedback").textContent = { edit: "Личные данные сохранены", block: "Доступ заблокирован", unblock: "Доступ разблокирован", delete: "Пользователь удалён" }[action]; }
      showUsers();
    } catch (error) {
      if (ticket === version) await handleError(error, el("userActionError"));
    } finally {
      mutationBusy = false;
      if (dialogMode === action) el("userActionSubmit").textContent = originalLabel;
      el("userActionSubmit").disabled = false;
      el("closeUserDialog").disabled = false;
      el("cancelUserAction").disabled = false;
    }
  });

  el("usersList").addEventListener("click", (event) => {
    const button = event.target.closest("[data-user-action]");
    if (button) openUserAction(button.dataset.userAction, button.dataset.userId);
  });
  el("createUser").addEventListener("click", () => openUserAction("create"));
  el("retryUsers").addEventListener("click", showUsers);
  for (const id of ["closeUserDialog", "cancelUserAction"]) el(id).addEventListener("click", dismissUserDialog);
  el("userDialog").addEventListener("cancel", (event) => {
    if (!mutationBusy && !returnEdit) return;
    event.preventDefault();
    dismissUserDialog();
  });
  el("userDialog").addEventListener("close", () => {
    clearCredentials();
    if (view === "reset-issued") setView("login");
  });
  el("userDialog").addEventListener("click", (event) => {
    if (event.target === el("userDialog")) dismissUserDialog();
  });
  el("userActionFields").addEventListener("click", (event) => {
    if (event.target.closest("[data-user-reset]")) startResetFromEdit();
  });
  el("userActionFields").addEventListener("click", async (event) => {
    const button = event.target.closest("[data-copy]");
    if (!button || !issued) return;
    const value = issued[button.dataset.copy];
    if (typeof value !== "string") return;
    try {
      if (!window.navigator?.clipboard?.writeText) throw new Error("Clipboard unavailable");
      await window.navigator.clipboard.writeText(value);
      button.textContent = "Скопировано";
    } catch { el("userActionError").textContent = "Не удалось скопировать. Выделите значение и скопируйте вручную."; }
  });

  el("navCalls").addEventListener("click", showDashboard);
  el("navProfile").addEventListener("click", showProfile);
  el("navUsers").addEventListener("click", showUsers);
  el("logout").addEventListener("click", logout);
  el("changeLogout").addEventListener("click", logout);
  el("continueToCalls").addEventListener("click", showDashboard);
  el("retryAccess").addEventListener("click", () => view === "logout-error" ? logout() : verifySession());
  window.addEventListener("focus", () => { if (!document.hidden) verifySession(); });
  window.addEventListener("pagehide", () => { version++; clearPasswords(); clearCredentials(); el("userDialog").close(); setView("checking"); });
  window.addEventListener("pageshow", () => verifySession());
  document.addEventListener("visibilitychange", () => { if (!document.hidden) verifySession(); });
  window.setInterval(() => { if (!document.hidden) verifySession(); }, 30000);
  render();
  return {
    start: verifySession, verifySession, showUsers, showDashboard, showProfile, openUserAction,
    canReadDashboard: () => view === "dashboard" && !!session && !session.password_change_required,
    async handleDataError(status, code) {
      if (status === 401) expire();
      else if ((status === 403 && code === "password_change_required") || code === "auth_unavailable") {
        version++;
        setView("checking");
        await verifySession();
      }
    },
  };
}

export function plural(count, [one, few, many]) {
  const form = { one, few, many }[new Intl.PluralRules("ru").select(count)] || few;
  return `${count} ${form}`;
}

function accessEscape(value) {
  return String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;").replaceAll("'", "&#039;");
}
