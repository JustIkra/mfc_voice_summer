# Authentication and application assembly

## Boundary

`src/auth` is a separate service/package. Its SQLite database is not the report
database. Domain/password primitives have no web/SQLite dependency; AuthService
uses repository ports and transactional units of work. SQLite connections are
short-lived and closed; write transactions serialize account/session mutations.
A partial unique index permits only one administrator.

The production proxy forwards `/api/auth/` directly to `auth-api:8104`.
Analytics web uses an internal verifier on every protected request. Dashboard,
operators, calls/report/PDF/audio and sync status require a full session. SSE
rechecks authorization before updates; a revoked/expired stream closes.
Unavailable or malformed verification fails closed.

The local development server embeds the same auth service/router. Only auth
mutations go to local SQLite; the production data proxy remains read-only.
Local credentials, cookies and CSRF headers never go to the production API.
After future production auth rollout, local and remote sessions remain distinct;
upstream authenticated access requires separate configuration, not token forwarding.

## Bootstrap and storage

Use `VOICE_AUTH_ADMIN_USERNAME` (default `admin`) and either:

- `VOICE_AUTH_ADMIN_PASSWORD_HASH`: `pbkdf2_sha256$iterations$salt_hex$dk_hex`; or
- `VOICE_AUTH_ADMIN_INITIAL_PASSWORD`: validate and hash on first start.

If both are supplied, they must match. Empty/malformed bootstrap configuration
fails closed on a new database. Existing accounts are not reset or renamed on
restart. Bootstrap admin defaults to no first-change requirement; set
`VOICE_AUTH_ADMIN_FORCE_CHANGE=yes` explicitly to require it. The nonblocking
60-day password reminder also applies to the administrator.

Default hashing is stdlib PBKDF2-HMAC-SHA256 with 600,000 iterations, a fresh
16-byte salt and constant-time digest comparison. Tests inject a lower work
factor only for dummy data. No new cryptography pip dependency is needed offline.
Passwords and raw session tokens are not stored in SQLite. The auth DB is mode0600; protect
the database and its backups as credential material.

Compose reads the secret from an auth-only env file,
`VOICE_AUTH_ENV_FILE` (default `.env.auth`). Other existing containers read the
shared `.env`, so never put the actual auth password/hash there. Use
[the placeholder template](../.env.auth.example), provision the real file privately
with mode0600 and retain only its path in ordinary configuration. Single-quote
hash/password values in dotenv files: bare `$` can be interpolated by uv/Compose
and corrupt a valid hash without changing the original credential. Docker build
does not receive or bake bootstrap secrets.

Auth schema version 2 adds nullable `first_name` and `last_name` columns to
`auth.sqlite3`. Startup migrates version 1 in place, retaining account IDs,
password hashes, sessions and login attempts. Repeated migration is safe; newer
unsupported versions fail closed. Existing accounts start with both names null.

## Policy and lifecycle

- Password: at least15 characters, at least one nonalphanumeric special character,
  no whitespace or Unicode control/format characters. Maximum1024 characters
  bounds request/hash work. New password must differ from the current one.
- Temporary password:20 cryptographically random characters, upper/lowercase,
  digit and special character. Create/reset return it only in that response.
  There is no retrieval endpoint; lost credentials require another reset.
- Username: strip and casefold,3–64 ASCII letters/digits/dot/underscore/hyphen,
  beginning with a letter/digit. It is unique after normalization.
- Status priority: `blocked` («Заблокирован»), then
  `password_change_required` («Требуется смена пароля»), else
  `active` («Активен»).
- Temporary passwords require a blocking first change. Only
  `must_change_password=True` grants a partial session. A permanent password
  aged `now - password_changed_at >= 60 days` sets a reminder; it keeps status
  `active`, `password_change_required=False` and full API access.
- A permanent password can be changed at any time; there is no cooldown.
  `current_password` is required (`422 current_password_required` if missing or
  empty, `401 current_password_invalid` if incorrect). Failed changes preserve
  the current session. Temporary-password changes can omit `current_password`;
  if supplied, it must be correct. Every successful change resets the reminder.
- Optional `first_name` and `last_name` are trimmed, limited to 128 characters
  after trimming, and stored/returned as null when empty. Profile PATCH updates
  only supplied fields; null clears a field. Unknown fields are rejected.
  Users and admins can edit their own profile; admins can edit any account's
  names, including the protected administrator. Names do not affect credentials,
  roles or session validity.
- Block/delete/reset/change invalidate previous sessions. Change creates a new
  session atomically; the response replaces the cookie and CSRF token.
- Ordinary API-created users always have role `user`. There is no registration
  or role-promotion endpoint. Admin rows cannot be blocked, unblocked, reset or
  deleted through user-management endpoints, including by the administrator.

Times are timezone-aware, using Europe/Moscow. A missing password-change date
produces null age/reminder-date fields; blocking access depends only on the
temporary-password flag. The account status and session expiration are
independent: the default absolute session lifetime is12hours, configurable1–168.

## HTTP contract

| Method/path | Access / response |
| --- | --- |
| `GET /health` | Service readiness, `{"status":"ok"}` |
| `POST /api/auth/login` | `{username,password}`; session cookie and state |
| `GET /api/auth/session`, `GET /api/auth/me` | Authenticated full/partial state |
| `PATCH /api/auth/profile` | Full user/admin; `{first_name?,last_name?}`; updated public user |
| `PATCH /api/auth/users/{id}` | Full admin; `{first_name?,last_name?}`; updated public user |
| `POST /api/auth/logout` | Revoke current token, clear cookie,204 |
| `POST /api/auth/change-password` | `new_password,confirm_password,current_password?` (required for permanent passwords); rotated cookie/state |
| `GET /api/auth/users` | Full admin only; public account fields, never hashes/secrets |
| `POST /api/auth/users` | Full admin; `{username,first_name?,last_name?}`,201 `{user,temporary_password}` |
| `POST /api/auth/users/{id}/reset-password` | Full admin; `{user,temporary_password}` |
| `POST /api/auth/users/{id}/block`, `/unblock` | Full admin; updated public user |
| `DELETE /api/auth/users/{id}` | Full admin;204 |
| `GET /api/auth/verify` | Internal full-session check; production proxy/public web hide this route |

Session state includes `authenticated`, `user`, `role`,
`password_change_required`, `password_change_reason`
(`first_login|null`), `password_expires_at`, `password_changed_at`,
`password_age_days`, `password_expired`, `password_warning`, `session_expires_at`
and `csrf_token`. Both warning booleans indicate the 60-day reminder;
`password_expires_at` is the reminder date, not an access deadline. Login with a
valid temporary password succeeds but grants no call data or user administration.
Only session/me, change-password and logout are allowed until the change succeeds.
An aged permanent password retains full access, including profile editing.

User fields: `id,username,first_name,last_name,role,status,must_change_password,`
`password_change_required,password_expired,password_warning,password_age_days,`
`password_expires_at,is_blocked,password_changed_at,created_at`.
These fields are shared by session state, profile updates and user-list responses.

Error bodies contain `detail` and an optional machine `code`:
incorrect credentials401 «Неверный логин или пароль»; blocked403
«Доступ заблокирован. Обратитесь к администратору» / `user_blocked`;
duplicate409 «Логин уже занят»; data access during required change403 /
`password_change_required`. Other cases include `csrf_failed`, `admin_protected`,
`passwords_mismatch`, `password_reuse_forbidden`, `current_password_required`,
`current_password_invalid`, `rate_limited`, `auth_unavailable`.
Input-validation errors do not echo password-bearing request values.

## Session transport and CSRF

Cookie `mfc_session`: HttpOnly, SameSite=Lax, Path=/, Secure in production.
Loopback dev explicitly uses a non-Secure cookie over local HTTP. API clients may
use the same opaque token as `Authorization: Bearer ...`; header credentials take
precedence and never fall back to a cookie.

For cookie-authenticated mutations send `X-CSRF-Token` from login/session state.
Refresh it after password change. Login checks Origin; subsequent mutations
require CSRF and same-origin checks. Bearer clients do not need CSRF.
Behind nginx configure `VOICE_AUTH_PUBLIC_ORIGIN` to the external HTTPS origin.
No auth route needs cross-origin CORS permission.

Auth responses use `Cache-Control: no-store`. Session token hashes are stored in
SQLite with creation/expiry/revocation timestamps. There is no positive
authorization cache: current user state is checked per request. Login verifies
a dummy hash for unknown accounts. Account-key throttling blocks after10 failures
for a15-minute inactivity window; nginx also limits login per client IP.

## Factory entrypoints

- `auth.bootstrap.build_auth_application`: auth DB/repositories/policy/service/bootstrap.
- `call_analytics.bootstrap.ApplicationFactory`: cached components, explicit
  `.web(), .worker(), .sync(), .backfill()` and compatibility `.all()`.
- Public `build_web_application/build_worker_application/build_sync_application/`
  `build_backfill_application` wrap those methods.
- `build_application` retains the old aggregate API. Web/worker/sync/backfill
  entrypoints no longer invoke that aggregate.
- Backfill uses a dedicated `AudioBackfillService`; the sync facade delegates
  its old backfill operation instead of retaining duplicate implementation.

For isolated existing dashboard tests, `create_app(require_auth=False)` and
`create_dev_app(require_auth=False)` are explicit test seams. When embedding auth in an HTTP-only synthetic UI fixture,
pass `auth_service=...` and `auth_cookie_secure=False` to analytics `create_app`;
production defaults remain Secure. Production Compose
sets `VOICE_AUTH_REQUIRED=yes`; development CLI enables local auth by default.
Do not disable auth to compensate for a broken verifier or missing bootstrap.

## UI handoff

The authoritative design is the3–4November access-control specification and
refinements in the project's private working memory. Implement login, temporary
password change, profile editing and the nonblocking age reminder,
«Пароль изменён» success, users and the automatic credential/reset/block/unblock/
delete dialogs exactly as approved. No manual
password field belongs in user creation/reset. Never show admin actions on the
protected row or a public registration link.

The local UI now implements those screens. It waits for session state before
fetching call data, handles401/403 and password-change state, attaches CSRF to
mutations and replaces state after change. Preserve report/audio/PDF/SSE
controls; pause/close sensitive views on logout or lost authorization. Temporary
passwords belong only in the current credential modal, not persistent browser
storage. User acceptance and deployment remain separate steps.

### Navigation and date controls

Authenticated navigation opens as a left-side modal drawer. It keeps the Calls,
Users (admin only), model-assessment help and logout actions. Model-assessment
help is a separate underlined text button below a divider, not a page destination;
it announces and opens a dialog. The dashboard hero also has a secondary Criteria
button that opens the same dialog. Closing the dialog returns focus to the
button used to open it (or the menu toggle for the drawer action). The panel and
backdrop animate for260ms. Escape, the close button and backdrop dismiss it;
Tab wraps within visible controls and focus returns to the menu trigger.
Navigation, logout and session loss close the drawer. A successful background
session check does not interrupt an open drawer or calendar.

The two date filters use custom calendars with popups aligned to the complete
field width. They retain ISO values for the API and accept manual Russian-format
date entry. Invalid dates block form submission. Calendars use Monday-first
weeks, month/year selection, Today (Europe/Moscow) and Clear. Arrow keys move
between days; Home/End select a week edge; PageUp/PageDown change month
(Shift changes year). Enter chooses a day; Escape closes without choosing.
Date edits remain drafts until Apply filters; Reset restores the default period.

The controls require a browser with native dialog and Popover API support.
Reduced-motion preferences disable drawer movement and control animations.
No frontend dependency or production authentication change is needed.
