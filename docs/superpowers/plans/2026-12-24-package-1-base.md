# Package 1: Base Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A deployable harvester shell: the first visitor creates the main admin, admins manage users, everything in German and English, one container that starts on Hostinger without variables.

**Architecture:** One FastAPI process with two uvicorn servers (public 8080, internal 9090). Synchronous SQLAlchemy on SQLite (WAL) in `DATA_DIR`; route functions that touch the database are plain `def`, so FastAPI runs them in its thread pool. Server-rendered Jinja pages with plain forms (POST, redirect, GET); every main action works without JavaScript.

**Tech Stack:** Python 3.13, uv, FastAPI, SQLAlchemy 2.1, Alembic, Jinja2, argon2-cffi, pydantic-settings, structlog, prometheus-client; ruff, mypy strict, pytest, Playwright.

**Spec:** `docs/superpowers/specs/2026-12-24-harvester-design.md` (sections 3, 4 User, 5, 13, 14, 15, 16)

**Model code (read only, never edit):** `/home/claude/text-extraction`, the sister service. Adapt its files where a task names them; do not import from it. Drop everything that belongs to its workers, Valkey, Helm or API keys.

## Global Constraints

- Python `>=3.13,<3.14`; uv `>=0.11,<0.12`; `[tool.uv] exclude-newer = "14 days"` (no dependency younger than 14 days).
- Import package `harvester` under `src/`; distribution `text-extraction-harvester`, version `0.0.1`; licence Apache-2.0.
- No AGPL/GPL dependency; `scripts/check_licenses.py` proves it.
- English code, comments, commits, developer docs. Every UI text comes from `src/harvester/ui/locales/en.json` and `de.json` with identical keys and placeholders. German addresses the reader with "du".
- ruff (line length 100, rule set of the model repo) and mypy strict clean over `src`, `tests`, `scripts`.
- Public port 8080, internal port 9090 (`/health`, `/ready`, `/metrics`). Internal routes never on the public port. No OpenAPI or docs route in this package.
- Every setting is an environment variable with a documented default. JSON logs on stdout. Passwords, session tokens and `SETUP_CODE` never appear in a log line.
- CSP: `default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'`. No inline script or style.
- The service works both at `http://<ip>:8090` and at `https://<domain>` behind Traefik.
- Commits end with the two attribution lines given in the dispatch.
- Pinned GitHub Actions: reuse the SHAs of the model repo.

## Review Focus

1. Two visitors submit the setup at the same moment: exactly one admin exists afterwards, the other sees "setup is closed". (Task 2)
2. The last active admin tries to demote or deactivate the own account: refused with a clear text, nothing changes. (Task 2)
3. Many parallel logins: password hashing (64 MiB each) must not exhaust a small VPS; at most 2 run at once. (Task 2)
4. The page is opened over plain HTTP by IP address: login must work there, so the cookie is `Secure` only when the request came over HTTPS. (Task 3)
5. A user is deactivated or gets a new start password while logged in elsewhere: the open sessions end at once. (Tasks 2 and 3)

---

### Task 1: Project, settings, database, two-port server

**Files:**
- Create: `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`, `.pre-commit-config.yaml`, `NOTICE`, `CLAUDE.md`
- Create: `src/harvester/{__init__,settings,logging,tracing,db,server,app,internal}.py`, `src/harvester/py.typed`
- Create: `src/harvester/migrations/{env.py,script.py.mako,versions/0001_users.py}`
- Create: `scripts/check_licenses.py`, `scripts/license-allowlist.toml`
- Test: `tests/conftest.py`, `tests/test_{settings,db,logging,server,internal}.py`

**Model files:** `pyproject.toml`, `src/text_extraction/{logging,tracing,server,internal}.py`, `scripts/check_licenses.py`, `scripts/license-allowlist.toml`, `.pre-commit-config.yaml`.

**Interfaces (produces):**
- `settings.Settings` (frozen pydantic-settings; unknown or invalid value raises `ConfigError`, message without secret values), `load_settings() -> Settings`. Fields: `data_dir: Path = Path("data")`, `public_host = "0.0.0.0"`, `public_port = 8080`, `internal_host = "0.0.0.0"`, `internal_port = 9090`, `log_level = "INFO"`, `log_format: Literal["json","text"] = "json"`, `shutdown_drain_seconds = 0.0`, `setup_code: SecretStr | None = None` (empty string means none), `setup_window_minutes = 60` (1 to 1440), `session_days = 14` (1 to 90), `ui_default_language: Literal["de","en"] = "de"`. Property `database_path` = `data_dir / "harvester.db"`.
- `db.Base` (DeclarativeBase with a naming convention), `db.UtcDateTime` (type decorator: stores UTC, returns aware datetimes, refuses naive ones), `db.create_db_engine(path: Path) -> Engine`, `db.migrate(engine: Engine) -> None` (Alembic `upgrade head`, packaged migrations, no `alembic.ini` needed), `db.Database(engine)` with context managers `read() -> Iterator[Session]` and `write() -> Iterator[Session]` (commit on success, rollback on error; begins with `BEGIN IMMEDIATE`).
- Tables of migration 0001: `users(id, name, name_key unique, password_hash, role 'admin'|'user', language 'de'|'en'|null, active, must_change_password, created_at, last_login_at null)`; `sessions(id, token_hash unique, user_id fk cascade, created_at, expires_at)`. The ORM models live in `src/harvester/accounts/models.py` (create it here with `User`, `LoginSession`).
- `app.create_public_app(settings: Settings, database: Database, *, now: Callable[[], datetime] = utcnow) -> FastAPI` (state: `settings`, `database`, `now`, `started_at`); it has no routes yet.
- `internal.create_internal_app(database, *, readiness) -> FastAPI`.
- Console scripts `harvester = harvester.server:main`, `harvester-admin = harvester.admin_cli:main` (the second is added in Task 2).

- [ ] **Step 1: Scaffold** `pyproject.toml` with the dependencies above, `uv lock`, the pre-commit file, `CLAUDE.md` (what this is, the global constraints as rules, commands, workflow: superpowers, one PR per package, models Opus 5.6 and Sonnet 5.6, never Fable).
- [ ] **Step 2: Write failing tests**
  - `test_settings.py`: defaults as listed; `SETUP_CODE=""` gives `None`; `SETUP_WINDOW_MINUTES=0` raises `ConfigError`; the error of a bad value next to `SETUP_CODE=geheim` does not contain `geheim`.
  - `test_db.py`: a new engine reports `journal_mode=wal`, `foreign_keys=1`, `busy_timeout=5000`; `migrate` twice is harmless; after `migrate`, Alembic autogenerate `compare_metadata` against `Base.metadata` returns `[]`; two threads that both read a counter and add 1 inside `write()` 50 times each end at 100; an exception inside `write()` leaves no row; `UtcDateTime` round-trips an aware value and refuses a naive one.
  - `test_logging.py`: one JSON object per line with `level`, `event`, `timestamp`; the text format works.
  - `test_internal.py`: `/health` 200; `/ready` 503 before listening, 200 after, 503 while draining, 503 when `SELECT 1` fails; `/metrics` 200; the public app answers 404 for all three.
  - `test_server.py`: a subprocess `harvester` with free ports and a temporary `DATA_DIR` becomes ready within 15 s, creates `harvester.db`, ends with code 0 within 10 s of SIGTERM; an invalid setting ends with code 2 and one JSON log line.
- [ ] **Step 3: Run them, see them fail.** `uv run pytest -q`
- [ ] **Step 4: Implement.** SQLite: `connect` event sets `isolation_level = None` and the pragmas (also `synchronous=NORMAL`); the `begin` event emits `BEGIN`, or `BEGIN IMMEDIATE` when the connection has the execution option `immediate=True`. `DATA_DIR` is created when missing; an unwritable one ends the start with code 2 and a message that names the folder.
- [ ] **Step 5: Run** `uv run pytest -q && uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run python scripts/check_licenses.py --lock uv.lock`. Expected: all pass.
- [ ] **Step 6: Commit** `feat: project base with settings, database and two-port server`

### Task 2: Accounts

**Files:**
- Create: `src/harvester/accounts/{__init__,passwords,service,limits}.py`, `src/harvester/admin_cli.py`
- Modify: `src/harvester/app.py` (state `accounts`), `pyproject.toml` (script)
- Test: `tests/accounts/test_{passwords,setup,users,sessions,limits}.py`, `tests/test_admin_cli.py`

**Interfaces:**
- Consumes: Task 1's `Database`, `User`, `LoginSession`, `Settings`.
- Produces:
  - `passwords.hash_password(raw: str) -> str`, `passwords.verify_password(stored: str | None, raw: str) -> bool` (with `None` it verifies against a fixed dummy hash and answers False), `passwords.needs_rehash(stored) -> bool`, `passwords.check_password_rules(raw: str) -> None` (raises `PasswordRuleError`: fewer than 10 or more than 256 characters), `passwords.new_start_password() -> str` (four groups of four from `abcdefghjkmnpqrstuvwxyz23456789`, joined by `-`, from `secrets`).
  - `service.UserView` (frozen dataclass: `id, name, role, language, active, must_change_password, created_at, last_login_at`).
  - `service.AccountService(database, *, setup_code: str | None, setup_window: timedelta, session_lifetime: timedelta, started_at: datetime, now: Callable[[], datetime])` with
    `setup_state() -> Literal["open","expired","closed"]`,
    `complete_setup(name, password, code: str | None) -> str` (session token),
    `log_in(name, password, client: str) -> str` (session token),
    `log_out(token) -> None`, `user_for(token) -> UserView | None`,
    `change_password(user_id, current, new) -> str` (ends all sessions of the user, returns a new token),
    `set_language(user_id, language) -> None`,
    `list_users() -> list[UserView]`, `create_user(name, role) -> tuple[UserView, str]`,
    `reset_password(user_id) -> str`, `set_role(user_id, role) -> None`, `set_active(user_id, active) -> None`.
  - Errors, all subclasses of `AccountError`: `SetupClosedError`, `SetupCodeError`, `NameInvalidError`, `NameTakenError`, `PasswordRuleError`, `LoginFailedError`, `TooManyAttemptsError(retry_after: int)`, `LastAdminError`, `UserNotFoundError`.
  - `limits.AttemptLimiter(now)` in memory: `check(key)`, `failed(key)`, `reset(key)`.

**Rules:** names match `[A-Za-z0-9ÄÖÜäöüß][A-Za-z0-9ÄÖÜäöüß._@-]{0,63}`, unique by `casefold()`. The setup is `closed` as soon as any user exists, for good. Failed logins: at most 10 in 15 minutes for one name and client, and 100 in 60 minutes for one name over all clients; wrong setup codes: 10 in 15 minutes over all clients. A deactivated user gets the same `LoginFailedError` as a wrong password. Session tokens are `secrets.token_urlsafe(32)`; the database holds only the SHA-256. Expired sessions are deleted at each login. Hashing runs outside the database transaction and behind one `threading.BoundedSemaphore(2)`.

- [ ] **Step 1: Write failing tests**, among them:
  - setup: `open` with no user; `expired` after 61 minutes; `closed` after success and still `closed` when all users are inactive; wrong code raises `SetupCodeError`; eight threads calling `complete_setup` with different names leave exactly one user and seven `SetupClosedError`.
  - users: `create_user("Anna","user")` returns a start password that logs in and has `must_change_password`; `"anna"` is then taken; `set_role` and `set_active` on the only active admin raise `LastAdminError`, with a second active admin they work; two admins demoted at the same moment by two threads leave one active admin.
  - sessions: `user_for` is None after log-out, after `session_days`, after `set_active(False)`, after `reset_password`; `change_password` with a wrong current one raises `LoginFailedError` and keeps the sessions; the raw token is not in the database file.
  - limits: the 11th try for one name and client raises `TooManyAttemptsError` with `retry_after > 0` even with the right password; another client still gets in; a success resets the counter of that name and client; after 15 minutes tries are free again.
  - passwords: at most 2 `hash_password` calls run at once out of 6 threads (patched hasher that counts); an unknown name also runs one verification.
  - CLI: `harvester-admin reset-password anna` prints a new start password, reactivates the user and ends its sessions, and answers code 1 for an unknown name; `harvester-admin backup` writes `DATA_DIR/backups/harvester-<UTC time>.db` that opens and holds the users while another connection is writing; `--output PATH` is honoured and never overwrites a file.
- [ ] **Step 2: See them fail**, **Step 3: implement**, **Step 4: full check** (command of Task 1, step 5).
- [ ] **Step 5: Commit** `feat: accounts with first-admin setup, sessions and user management`

### Task 3: User interface

**Files:**
- Create: `src/harvester/ui/{__init__,i18n,security,templating,session,routes_public,routes_account,routes_users}.py`, `src/harvester/ui/locales/{en,de}.json`, `src/harvester/ui/static/{ui.css,ui.js}`
- Create: `src/harvester/ui/templates/{base,frame,login,setup,start,account,users,user_created,error}.html`
- Modify: `src/harvester/app.py`
- Test: `tests/ui/test_{i18n,security,setup,login,account,users}.py`, `tests/ui/test_browser.py` (marker `browser`)

**Model files:** `ui/i18n.py`, `ui/security.py` (`same_origin`, headers), `ui/templates/{base,login,setup,language_switch}.html`, `ui/static/ui.css` (design tokens and the form, card, button and notice styles only), `tests/ui/test_i18n.py`.

**Interfaces:**
- Consumes: `AccountService` from `app.state.accounts` and its errors.
- Produces: `ui.session.current_user` and `ui.session.admin_user` (FastAPI dependencies giving `UserView`; later packages protect their routes with them), `ui.templating.render(request, template, **context) -> Response`, `frame.html` with the blocks `title`, `heading`, `content` and a navigation built from `ui.templating.NAVIGATION` (key, path, admin only), `ui.i18n.translate`.

**Routes:** `GET /` start · `GET,POST /setup` · `GET,POST /login` · `POST /logout` · `GET /account`, `POST /account/password`, `POST /account/language` · `GET /users`, `POST /users`, `POST /users/{id}/{reset-password|role|active}` (admin) · `POST /language` (before login; cookie `harvester_language`) · `GET /static/*`.

**Behaviour:**
- No user yet and setup open: every page leads to `/setup`. Setup expired: `/login` explains that the container must be restarted to open it for another 60 minutes. Not logged in: 303 to `/login?next=<path>`; `next` is followed only when it is a path of this service (starts with one `/`, no `//`, no backslash, no control character).
- Cookie `harvester_session`: HttpOnly, SameSite=Lax, Path=/, Max-Age as `SESSION_DAYS`, `Secure` when the request scheme or the last `X-Forwarded-Proto` is `https`.
- Every POST needs `Sec-Fetch-Site: same-origin`, or without that header an `Origin` that matches `Host`; else 403, before the body is read. Bodies above 64 KiB: 413. `Referrer-Policy: same-origin` (with `no-referrer` browsers send `Origin: null` on forms).
- The client for the login limit is the last `X-Forwarded-For` entry, else the peer address.
- `must_change_password`: every page except `/account`, `/account/password`, `/account/language`, `/logout` and static files leads to `/account`.
- A start password is shown once, on the answer of the POST, with a copy button; pages are `Cache-Control: no-store`.
- Language: the user's own, else the cookie, else `Accept-Language`, else `UI_DEFAULT_LANGUAGE`.
- Errors re-render the form with the message at the field, the typed name kept, passwords never; status 422 (rule), 401 (login), 403, 404, 409 (name taken, last admin), 429 with `Retry-After`.
- The start page greets the user, and shows an admin the user count and a link to user management. It names no feature that does not exist yet.
- Layout: header with app name, navigation, language switch, user menu; one column below 720 px; tokens accent `#1d6f6a`, page `#f3f4f6`, card radius 12 px, controls 44 px; visible focus; labels bound to every input; WCAG AA contrast.

- [ ] **Step 1: Write failing tests** for each behaviour above, plus: both catalogues have the same keys and placeholders, and every key used in templates and Python exists; a user with role `user` gets 403 on every `/users` route; `<script>` in a name field is escaped; every answer (also 404, 403 and 500) carries the CSP; a database error gives a 500 page in the user's language without a traceback; log output of a whole setup, login and password change contains neither password, token nor code.
- [ ] **Step 2: Browser test** (Playwright, real server subprocess): over `http://127.0.0.1`, first visitor sets up the admin, creates user "anna", copies the start password, logs out, anna logs in, must choose a password, lands on the start page; repeated at 1440 and 390 px in both languages without horizontal scrolling and without a console error. Screenshots only when `HARVESTER_SCREENSHOTS=<dir>` is set.
- [ ] **Step 3: See them fail, implement, run** the full check and `uv run pytest -m browser -q`.
- [ ] **Step 4: Commit** `feat: web interface for setup, login, account and users`

### Task 4: Container, Hostinger compose, CI, guides

**Files:**
- Create: `Dockerfile`, `.dockerignore`, `docker-compose.yml`, `docker-compose.build.yml`, `.env.example`
- Create: `.github/workflows/{ci,image,release}.yml`, `.github/dependabot.yml`, `scripts/release_notes.py`, `CHANGELOG.md`
- Create: `docs/user-guide/{de,en}/install.md`, `docs/packages.md`; Modify: `README.md`; Create: `README.de.md`
- Test: `tests/test_{compose_files,defaults_parity,workflows}.py`, `tests/image/check_image.sh`

**Model files:** the same names in the model repo, and the rules in `/mnt/project-files/hostinger/hostinger-docker-SKILL.md` (binding).

**Interfaces:** Consumes the console scripts, settings and `/ready`.

**Rules:**
- Image `ghcr.io/janschachtschabel/text-extraction-harvester`; multi-stage, `python:3.13-slim`, user 10001, tini by checksum, `/data` owned by 10001, `DATA_DIR=/data`; linux/amd64 and linux/arm64.
- Root compose: one service `harvester`, `image: ...:${HARVESTER_VERSION:-latest}`, `pull_policy: always`, port `${HARVESTER_PORT:-8090}:8080`, named volume `data`, `read_only: true` with tmpfs `/tmp`, `cap_drop: ALL`, `no-new-privileges`, health check on `9090/ready`, Traefik labels for `${DOMAIN:-...}` as in the model file; no `:?`, no anchors, no build, no bind mount, no external network, 9090 not published.
- `.env.example` has active lines `DOMAIN=`, `HARVESTER_PORT=8090`, `HARVESTER_VERSION=latest`, and `SETUP_CODE=`, each explained; the compose file must be valid with exactly this file and with no file.
- CI: lint, types, tests, licence gate; job `browser`; job `compose`. Workflow `image`: build on pull requests and run `tests/image/check_image.sh`; push `latest` and `sha-` from `main`, SemVer from tags.
- `check_image.sh IMAGE`: starts the image read-only with a fresh volume and no variables, waits for ready, checks uid 10001, creates the admin and a second user with curl through the real forms, restarts the container and logs in again with the same data, runs `harvester-admin backup`, stops within 10 s.

- [ ] **Step 1: Write failing tests:** compose rules above as assertions on the parsed YAML; every `Settings` field is named in `docs/user-guide/en/install.md` and `de/install.md` with its default; every action is pinned to a 40-digit SHA.
- [ ] **Step 2: Implement**, `docker compose config -q` with and without `.env`; build the image if the sandbox reaches the registries, else say so in the report and leave the proof to the workflow.
- [ ] **Step 3: Guides:** install on Hostinger step by step (Compose from URL, domain, port, first login, update, backup, lost password), German and English with the same structure. State that the image must be public on GHCR.
- [ ] **Step 4: Full check, commit** `feat: container image, Hostinger compose, CI and install guide`

## Done when

A fresh deploy without variables lets the first visitor create the admin and a second user: proven by `tests/image/check_image.sh` in the workflow `image` on the pull request.
