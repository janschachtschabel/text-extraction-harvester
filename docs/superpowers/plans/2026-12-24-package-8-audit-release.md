# Package 8: Audit, User Guide, Release v1.0 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A version that a layperson can install, use and repair with the guide alone, that independent reviewers have attacked, and that is called 1.0.0 only after it has read real websites with a real model.

**Architecture:** No new unit of the domain. First the gaps that are known already are closed (Tasks 1 to 3). Then four reviewers examine one fixed commit, each in a field of its own, and change nothing (Tasks 4 to 7), while the guides are written (Task 8). One fix wave with a re-review follows (Task 9). The release has two steps: the package is merged, so `latest` is the candidate; the owner runs a guided check on it; only then a small release pull request and the tag (Task 10).

**Tech Stack:** as before; no new dependency of the service. GitHub Actions for everything that needs Docker.

**Spec:** `docs/superpowers/specs/2026-12-24-harvester-design.md`, all sections; section 16 (what has to happen before each release) and 17 (package 8).

## Global Constraints

- `CLAUDE.md` and the "Global Constraints" of the earlier plans stay in force.
- **Begins when** package 7 is merged, the work on the default metadata set (branch `p7-sets`) is merged or given up, and `ci` on `main` is green. The base commit of the audit is written into the ledger.
- Reviewers read and run, but change no file of the repository. Probes lie in a folder of their own under `/tmp`. Findings go to `.superpowers/sdd/2026-12-24-package-8-audit-release/`.
- A finding has: rank (Critical, Important, Minor), `file:line`, "ran" or "read", what happens to whom, the smallest fix. "Ran" needs the command or the probe.
- No new feature in this package, except those in Tasks 1, 2 and 10. What a reviewer wishes beyond that goes to a list "after 1.0".
- Migrations up to 0012 count as released, since `latest` publishes `main`. A schema change is 0013 or later.
- No document says that something was tested with a real model or a real website before it was. No real key ever enters the repository, a log, a report or a ledger.
- A test must not hang on the speed of the machine: measure what is sent, not when it arrives.
- There is no Docker daemon in the development environment. What needs one is proven in CI, and a report says "CI" with the number of the run, never "works".

## Review Focus

1. An update of the image changes the database, and the new version does not start, or the owner wants to go back: the data from before must still be there, without anybody having thought of a backup. (Task 1)
2. The volume or the memory of a small VPS is full, beside a text-extraction stack that needs about 6 GiB: reading stops with a sentence that says what to do; nothing is lost, and the login still works. (Tasks 1 and 5)
3. An image is published although its tests are red, or a tag names another version than the image. (Task 3)
4. A layperson has a VPS, an address and one hour, and nobody to ask: from the deploy to the file, only with the guide. (Tasks 6 and 8)
5. The page of a release, the README or the guide claims more than was tried. (Task 10)

---

## Audit table: design and brief against the code

As of 6c0a04d. "Fake": proven only against the fake worker or the fake endpoint. Task 7 checks every line again and replaces this table by its result.

| Requirement | Design | Met in | Proven by | Gap |
|---|---|---|---|---|
| Login, first visitor is main admin, admins create users | 5 | `accounts/`, `ui/routes_{public,account,users}.py` | `tests/accounts`, `tests/ui/test_{setup,login,users}.py`, `tests/test_flood.py`, image check in CI | users can only be switched off, never removed (`ui/templates/users.html:44`); their chats stay |
| Several workers with status, load, errors | 6 | `workers/`, `queue/worker_loop.py`, `ui/routes_workers.py` | `tests/workers`, `tests/queue`, real worker in packages 3, 6, 7 | total queue of a worker is unknown (limit of its API, said in the design); the guide does not say how to get a key |
| Whole queue visible, filters, pause, cancel, retry | 6 | `queue/store.py`, `ui/routes_queue.py` | `tests/ui/test_queue.py`, done-when of package 2 | no filter by source (`queue/store.py:121`), only by run |
| Rate limits, spreading over IP addresses, pauses | 6 | `queue/{planner,limits,scheduler}.py` | `tests/queue`, real worker with a site that answers 429 | two real addresses never tried; a target's `Retry-After` is not passed on by text-extraction (`pipeline.py`, `_refused`), so 60 s are guessed |
| Contract partners, full extraction | 6, 7 | `sources/service.py`, `queue/planner.py` | `tests/contract` holds the API; rights in `tests/sources` | never run to its end with a worker in unblock mode |
| Pages by address, list, CSV, JSON, XLSX, sitemap | 7 | `sources/{discovery,files,site}.py` | `tests/sources`, done-when v0.1 | without a script a double click makes two sources (`ui/routes_sources.py`, step 1) |
| Tree, groups, rules that stay, review | 7 | `sources/tree.py`, `ui/routes_selection.py` | `tests/sources`, browser tests with 200,000 pages | none known |
| Choosing by a model, misfits, second look | 7, 10 | `selection/`, `proposals/`, `llm/question.py` | done-when chat with three test sites | fake: **no real model has judged a page** |
| Chat that prepares, user confirms | 10 | `chat/`, `proposals/` | `tests/chat`, hostile pages, restart | fake; a group of over 3,000 pages in many folders is left to the user as one line (`selection/progress.py:21`) |
| Metadata from the page, fixed values, selectors, columns | 8 | `metadata/{engine,page_values}.py` | `tests/metadata`, done-when metadata | one real worker, local test sites only |
| Own fields, vocabularies, sets; generic, not bound to WLO | 8 | `metadata/{definition,service,vocabulary}.py`, `ui/routes_{sets,vocabularies}.py` | `tests/metadata`, `tests/ui/test_sets.py` | the first question of the chat names "WLO Basis" in the text (`ui/chat_words.py:507`), whatever sets the installation has; the default set is a constant (`metadata/models.py:22`) that no admin can change |
| Any OpenAI-compatible endpoint, model and base URL free | 8 | `llm/{client,profiles}.py`, page "KI" for admins | `tests/llm` | fake: **no call to a real endpoint**, neither OpenAI nor vLLM nor Ollama |
| Cost visible, limit, licences never guessed | 8 | `llm/{estimate,jobs,notice}.py` | `tests/llm`, done-when LLM | fake: time, cost and quality are not measured |
| Origin of every value visible and exported | 8, 12 | `metadata/values.py`, `ui/record_metadata.py`, `exports/` | `tests/exports`, `tests/ui/test_record_metadata.py` | none known |
| Previews | 9 | `previews/` | `tests/previews`, real worker (few) | 1,000 previews only with the fake |
| Text or Markdown, JSON, JSONL, CSV, ZIP | 12 | `exports/{service,writers}.py` | `tests/exports` | a file was never opened in a real Excel |
| Saved sources, incremental updates, schedule, history | 11 | `updates/` | done-when updates, real worker with a changed site | the result of a page that is gone does not say so (`ui/templates/record.html`); the start page counts gone pages (404, 410) as "could not be read" (`queue/store.py:542`) |
| Web search on a topic | 7 | `sources/{search,hits}.py` | done-when updates over two days | fake: no real search engine; the report on a topic is package 9 |
| Statistics | 12 | `statistics.py` | `tests/test_statistics.py` | **the distribution by subject, level and type is missing** (`statistics.py:83`, `Figures` has no such field) |
| Data stay on the server; stable links | 12 | `exports/`, `feeds/` | `tests/{exports,feeds}` | nothing shows how full the disk is; `Figures` neither |
| Security | 14 | `ui/security.py`, `secrets.py`, `logging.py` | `tests/ui/test_security.py`, `test_secrets.py` | Task 4 |
| Hostinger, domain and port free | 15 | `docker-compose.yml`, `.env.example` | `tests/test_compose_files.py`, CI starts the build file | never deployed at Hostinger; **no memory limit** in the compose file; no Traefik in any test |
| Backup | 15 | `backup.py`, `admin_cli.py` | `tests/test_admin_cli.py`, image check | **no backup before a migration** (`server.py:249`); backups in the volume are never cleaned |
| Release run: real worker, real model, three sites | 16 | not possible here | nothing | **open**, Task 10 |
| Simple with 1,000 pages, no endless scrolling | 13 | `ui/lists.py`, `_pager.html` | height limits in browser tests | only Chromium; no screen reader, no real phone |

Points left open in the reports that are **no longer true**: password change without a limit, HEAD answers 405, two posts to `/chats` make two chats, notes of answers in German on English pages, no way to give up lost keys, the GHCR package not public (an anonymous pull of `latest` was answered with 200 on 2026-12-24).

Accepted for 1.0 and to be named in the guide or the design, not fixed: a batch may be read twice by a worker after a crash; metadata in RE2 patterns know ASCII letters only; Excel cuts cells at 32,767 signs; a website that is down for several updates can lose three texts each time; an endpoint may charge for a call that timed out; one team, no rights per source.

---

### Task 1: A safe update, a small server (known gaps, operations)

**Files:** Modify `src/harvester/{server,db,backup,admin_cli,settings}.py`, `src/harvester/updates/service.py`, `src/harvester/accounts/service.py`, `src/harvester/ui/{routes_users,start_page}.py`, `ui/templates/{users,start}.html`, locales, `docker-compose.yml`, `docker-compose.build.yml`, `.env.example`, `tests/image/check_image.sh`; Create `src/harvester/disk.py`; Test `tests/test_{backup_before_migration,disk}.py`, `tests/accounts/`, `tests/ui/test_users.py`, `tests/updates/`, `tests/test_{compose_files,defaults_parity}.py`.

**Interfaces (produces):**
- **Backup before a migration.** When the database exists and its version is not the newest one, the start writes `backups/before-update-<stamp>.tar.gz` with `write_backup` before `migrate`. If it cannot be written, for example since the disk is full, the service does not start, changes nothing and logs `backup_before_update_failed` with the space it needs. A database that is new or up to date gives no backup. The newest three of these files stay; those a user has made are never touched.
- `disk.free(folder) -> Space(free, total, database, previews, files, backups)`, one place for the limit of 100 MB that `exports/service.py:61` and `previews/service.py:52` each have today. Admins see one line on the start page when less than 1 GB or 5 % is free, with what takes the space and what helps. No page fails if the numbers cannot be read.
- **Full disk:** an error `SQLITE_FULL` becomes a page of its own (507, "Der Speicher ist voll", what an admin does). Dispatcher, updates, AI and metadata pause and go on by themselves; nothing counts as an attempt.
- **Memory limit in the compose files:** `mem_limit` with a variable `HARVESTER_MEMORY`, default `1g`. The figure is measured first (step 1); if the peak is above 700 MB, the cause is reduced, or the default raised with the measurement in the ledger.
- **Clean-up** once a day, beside the present one: `proposals` and `judgements` that ended more than `KEEP_TASKS_DAYS` ago, ended discoveries but the last ten of a source, expired sessions. Costs (`llm_usage`, jobs) stay. Chats stay, as their users delete them.
- **Remove a user:** `AccountService.remove_user(user_id, by)`, only for one who is switched off, never oneself nor the last admin. Chats and sessions go by cascade, `created_by` becomes empty, `schedule_by` is emptied in the same transaction. With a question before it that names what goes.

- [ ] **Step 1: Measure.** Real process with 200,000 pages, 50,000 records with texts, 12 users: peak of the resident memory while reading, computing, exporting a ZIP, reading an XLSX of 200 MB unpacked, two logins at once (64 MiB each) and a backup, each alone and three together. Figures into the ledger.
- [ ] **Step 2: Failing tests:** a volume made by version 0011 is backed up, migrated, and the file restores under 0011; second start makes no file; fourth update removes the oldest; full disk before the backup leaves the old database byte by byte; `SQLITE_FULL` in a page, in the dispatcher and in the AI runner; user removed with a chat, a source, a schedule and an open card; the last admin is refused; clean-up leaves every sum of cost as it was; compose text by `tests/test_compose_files.py`.
- [ ] **Step 3: Fail, implement, full check, commit** `feat: a backup before every update, limits for memory and disk`

### Task 2: What the pages do not say yet (known gaps, pages)

**Files:** Modify `src/harvester/{statistics,app}.py`, `queue/store.py`, `records/service.py`, `metadata/{service,models}.py`, `chat/tools.py`, `ui/{routes_queue,routes_results,routes_statistics,routes_sources,routes_sets,chat_words,templating}.py`, `ui/templates/{_statistics,queue,record,frame,sets}.html`, locales, `ui.css`; Test `tests/test_statistics.py`, `tests/ui/`, `tests/queue/`, `tests/chat/`.

**Interfaces (produces):**
- `Figures.spread: Sequence[Spread(key, label, values: Sequence[tuple[Label | str, int]], others: int, empty: int)]`: for every active field with a vocabulary, the ten most frequent values. It works for any set, so it names no field of WLO. Same limits of time and cache as the other figures.
- `TaskFilter.source_id`, offered above the filter by run; a source with a long name keeps the page within 320 px.
- `RecordView.gone_at`: a notice on the page of the result ("Diese Seite gibt es seit dem ... nicht mehr. Die Daten bleiben."). `failed_pages` leaves out the tasks whose page is gone.
- The version of the service in the footer, for all who are logged in, from the package metadata.
- **Default set:** only if `p7-sets` has not settled it. One set is marked "Standard für neue Quellen"; admins choose it on the page of the sets; it is stored in the database, and the package proposes "WLO Basis". The chat offers the name of this set instead of a fixed text, `llm_choice.no_fields` too, and `list_sets` names sets in the language of the user. Sources that exist keep theirs.
- The form for a new source carries a mark, so a second equal post leads to the first source.

- [ ] **Step 1: Failing tests:** figures counted by hand for a set of the test's own without a word of WLO; 200,000 records under 1 s or kept; a page gone by 410 and by two missing discoveries; two equal posts without a script; a default set of the users in chat, new source and hint; axe, 320 px, both languages.
- [ ] **Step 2: Fail, implement, screenshots, full check, commit** `feat: spread of values, filter by source, pages that are gone, default set`

### Task 3: Only what is green is published (known gaps, CI)

**Files:** Modify `.github/workflows/{ci,image,release}.yml`, `scripts/release_notes.py`, `tests/queue/test_trouble.py`, `tests/processes.py`, `tests/ui/test_browser.py`, `tests/test_{workflows,release_notes}.py`; Create `.github/workflows/evaluate.yml`, `scripts/check_release.py`, `tests/image/upgrade_flow.sh`, `tests/test_check_release.py`.

- **Fact:** on 2026-12-24 `ci` on `main` failed for 49815c9 (run 51629322960: `test_eight_runs_and_few_requests[5]`, and `/ready` not in time in a browser test), and `image` published the same commit as `latest` all the same, since the two workflows do not know each other. Both tests are examined with `systematic-debugging` and changed so that they do not hang on speed; ten runs in a row in CI are green.
- `image.yml`: `push` needs the checks of `ci`, called as a reusable workflow, for `main` and for tags. A pull request runs them once, not twice.
- `scripts/check_release.py <tag>`, standard library only: the tag equals the version in `pyproject.toml` and `uv.lock`, the changelog has the section with a date, the commit lies on `main`. `image.yml` runs it for a tag before anything is pushed, `release.yml` before the page. `release.yml` makes the page only when the image of this version can be pulled (waits at most 40 minutes, then fails with a sentence).
- `upgrade_flow.sh`: starts the published `latest`, makes an account, a worker and a source by the forms, replaces the container by the new image on the same volume, logs in, finds the source and the backup from before the update. In `image.yml` for pull requests and `main`; after 1.0.0 also from the newest release.
- A last job after publishing on `main`, "clean machine": in an empty folder the exact commands of the install guide (download both files, start with `--wait`), then `http_flow.sh`; the same with a Traefik container beside it, `DOMAIN` set, a self-signed certificate: login over HTTPS, the cookie is `Secure`, the port closed with `127.0.0.1:`.
- `check_image.sh` runs with `--memory` as in the compose file.
- `evaluate.yml`, by hand only (`workflow_dispatch`): `scripts/evaluate_selection.py` with and without `--chat`, with the key from the secret `LLM_KEY` of the environment `evaluation`. Only the table of the script is shown. Without the secret it ends with a sentence. It never runs for a pull request.

- [ ] **Step 1: Failing tests** for the workflows as text (`tests/test_workflows.py`) and for `check_release.py`: wrong version, no section, no date, `v1.0`, a commit beside `main`.
- [ ] **Step 2: Fail, implement, push; a red test on a trial branch publishes nothing** (shown by the run, not by reading). Commit `ci: publish only what is green, and try the update`

---

**Tasks 1, 2 and 3 run in parallel** in worktrees; 1 and 2 share the locales and are merged in this order. Then the full suite, the browser suite and the image check are green on one commit: the base of the audit. **Tasks 4 to 8 run in parallel** on it.

### Task 4: Audit of the security (reviewer, read-only)

**Files:** Create `.superpowers/sdd/2026-12-24-package-8-audit-release/security-findings.md`. **Field:** `accounts/`, `ui/{security,session,uploads,kept_keys}.py`, all routes, `secrets.py`, `logging.py`, `tracing.py`, `workers/client.py`, `llm/client.py`, `feeds/`, `previews/`, `backup.py`, `Dockerfile`, workflows.

- **Rights:** a table of every route with method and who may call it, made from the running app, not from the text; each is called as nobody, as a user with a start password, as a user, as a user who has just been switched off or has lost the admin role, as an admin. Foreign chats, cards, files, links.
- **Session and login:** cookie flags over HTTP and HTTPS, a new session after login and password change, logout in another tab; forged `X-Forwarded-For` and `X-Forwarded-Proto` with the port open beside Traefik; the race for the first account, `SETUP_CODE` guessed.
- **CSRF:** every changing route without `Origin`, with `null`, with another port, with `Sec-Fetch-Site: same-site`; GET that changes something.
- **SSRF:** what an admin can make the server call through worker and LLM addresses (loopback, 169.254.169.254, the internal port 9090, other containers, redirects, a name that changes its address), and what the page tells about the answer; whether any address of a normal user, a website, a search hit or a model reaches a call by the harvester itself.
- **Secrets:** search of the log at `DEBUG`, of error pages, of forms sent back, of exports, statistics, backups and the volume for passwords, keys, session and link tokens and `SETUP_CODE`, in every spelling of a form.
- **Foreign text:** HTML, `javascript:` addresses, control and direction signs, very long words, formulas for Excel, in titles, texts, columns, names of files, vocabularies, sets, worker errors, model answers; the CSP reports nothing in the browser.
- **Uploads and answers:** XLSX and gzip bombs, XML entities, deep JSON, 100,000 columns, a ZIP path in an export, slow bodies, a file with a wrong ending; a hostile set file with patterns; a hostile worker and a hostile endpoint.
- **Supply:** licences, known holes of the locked dependencies, pinned actions, rights of the tokens.
- [ ] **Step 1:** Probes for every line. [ ] **Step 2:** Findings, and the list of what held, each with "ran" or "read".

### Task 5: Audit of data and concurrency (reviewer, read-only)

**Files:** Create `.../data-findings.md`. **Field:** `db.py`, `migrations/`, `backup.py`, `disk.py`, `queue/`, `updates/`, `llm/{runner,jobs,caller}.py`, `metadata/runner.py`, `exports/`, `feeds/`, `previews/`, `server.py`.

- **Backup and restore** under load: backup while 12 threads write; restore on a new folder, onto a running service, cut off in the middle, of a newer version, of an older version; previews and links after it.
- **Disk full**, really, on a small file system: during reading, a backup, an export, an upload, a migration, and while the WAL file grows; then space is made free.
- **Crash:** SIGKILL in each service (table in the header of `server.py`) at five points each, then a start: nothing twice, nothing lost, nothing for ever "in work". The clock jumps by an hour, a day and back.
- **A year in an hour:** moved clock, 50 sources with daily updates, 2 % changed pages, 200 chats, 20 links: size of each table and file per month, clean-up, the time of the start page, the queue and the statistics at the end. Threads, open files and memory over the time.
- **Memory limit:** the real process under the limit of the compose file (cgroup or `ulimit`, else CI) with the largest file, the largest export, the largest answer of a worker, all at once.
- **Long writes:** the longest transaction with 200,000 pages; `/ready` and the login meanwhile; two admins and the dispatcher on the same source.
- **Upgrade** from each published image (`sha-5abbd55`, `sha-3b569c4`, `sha-49815c9`) with a run, an AI job, a chat and an export in work: nothing starts by itself, nothing costs money by itself.
- [ ] **Step 1:** Probes. [ ] **Step 2:** Findings, the figures of the year in a table, what held.

### Task 6: Audit of the use (reviewer, read-only)

**Files:** Create `.../usability-findings.md` and `screens/`. **Field:** all templates, both locales, `ui.css`, `ui.js`, the texts of errors. The reviewer reads no code before step 1 is written down.

- **The first hour**, as a person who knows Excel but no server, with a real worker, the fake endpoint and a test site of 1,000 pages, once by hand and once by chat, in German and in English: account, worker, source, pages, metadata, reading, file, update. Every place where one stops, guesses or reads twice is a finding. Clicks, screens to scroll and minutes per step.
- **Every empty state** of every page (new installation, no worker, no AI, nothing found, everything done), for admins and for users.
- **Every error text** of the locales: does it say what has happened, whether data are lost, and what to do, in words without technology? A table of those that do not. The codes that the worker and the endpoint can send, against the texts.
- **1,000 pages, 1,000 sources, 60 groups, 100 runs, 50 users, 200 fields:** screens of height at 1440 x 900, 1280 x 720 and 390 x 844; nothing important below the first screen.
- **Keyboard** alone through the whole way: order, visible focus, dialogs, focus after a part has renewed itself. **Screen reader:** names, headings, live regions, tables, by the accessibility tree of Chromium; what only a person with NVDA or VoiceOver can tell is listed for the owner.
- **320 px, 400 % zoom, 200 % text, high contrast, reduced motion, without a script,** Firefox and WebKit if Playwright has them. The service is light on purpose (`color-scheme: light`): check that a dark browser changes nothing. No dark mode in 1.0.
- **Words:** one word for one thing over pages, guides and chat; "du" throughout; no English word where a German one is usual.
- [ ] **Step 1:** The first hour. [ ] **Step 2:** The lists. [ ] **Step 3:** Findings, at most 40, the ten most important first.

### Task 7: Audit of the requirements and the code (reviewer, read-only)

**Files:** Create `.../code-findings.md` with the audit table above, checked again. **Field:** the design, section by section, the brief as in the task of this package, `CLAUDE.md`, `src/`, `tests/`, `scripts/`, `docs/`.

- **Requirements:** each sentence of sections 4 to 15 is met, differs on purpose (then the design is corrected in Task 9) or is missing. Known differences: polling, not SSE (3); states of a page (4); the chat has no look at a site before it is a source (10).
- **Generic or not:** every place that knows WLO, OpenAI, a model, a currency or German outside of templates, locales and default values (`metadata/licenses.py:71`, `chat_first.*`, `llm_choice.no_fields`, prices). Can an installation without WLO be used without meeting the word?
- **Dead and double:** functions, settings, texts, styles and columns without a use; the same rule in two places (limits of disk space, waiting times, words of errors).
- **Size:** `sources/service.py` (1,708 lines), `chat/service.py` (1,221), `llm/runner.py` (1,174), `selection/service.py` (1,087), `chat/tools.py` (1,005), `ui.css` (3,389). For each: one job or several, and the cheapest cut. A split is proposed only where it makes a finding of another reviewer impossible in future.
- **Tests:** what is claimed and tested only by reading a text; tests that cannot fail; the time of the suite and its ten slowest; the skipped ones.
- **Docs in step:** every setting, command, address, button and number in README, guides, `CLAUDE.md`, `docs/packages.md`, compose comments against the code.
- [ ] **Step 1:** Table. [ ] **Step 2:** Findings, and the list "after 1.0".

### Task 8: User guide in both languages (parallel to Tasks 4 to 7)

**Files:** Create `docs/user-guide/{en,de}/{index,first-hour,workers,help}.md`, `docs/user-guide/images/`, `tests/ui/guide_pictures.py`; Modify `docs/user-guide/{en,de}/{install,sources,llm,chat}.md`, `README.md`, `README.de.md`; Test `tests/test_docs_i18n.py`.

There today: `install` (deploy, settings, backup, restore, move, lost password and key, troubleshooting), `sources`, `metadata`, `llm`, `updates`, `chat`. They are good step by step. Missing for a layperson, most serious first:

- **`workers.md`:** nothing says where the address and the key of a worker come from. Contents: install text-extraction (link to its guide), get the key (its page `/ui`, or the command `text-extraction-init --show-admin-key` in its folder), which role is needed for what, connect and check; what every state on the card means and what to do; harvester and worker on one VPS (domain instead of `localhost`, memory of both); several workers: when a second one helps, why two on one server read a single website no faster, the field for the internet address; agreements with a website and full extraction; web search and its engine; how long 1,000 pages take at which setting, with the arithmetic.
- **`first-hour.md`:** one way from the finished deploy to an opened Excel file, with a small website, 9 steps with the time each takes, what one should see after each, and where to go when one does not. By hand first; the way by chat in a box at the end.
- **`help.md`:** by what one sees: cannot log in, nothing happens, everything waits, pages missing, pages not read, fields empty, AI stopped, file empty or strange in Excel, disk full, update failed. One line each, with a link to the place. Where the version and the log are, and what to send when asking for help, without secrets.
- **`index.md`:** which guide for what, words in one sentence each (source, run, worker, set, field, origin).
- `install.md`: backup before every update is automatic, how to go back to the version from before (`HARVESTER_VERSION`, restore of `before-update-...`), a regular backup of one's own and off the server, `HARVESTER_MEMORY`, how much disk 1,000 pages take (figures of Task 5). The section on the public image goes, since it is public.
- **Screenshots: yes, few.** Six per language: first account, worker card, tree with ticks, card of the AI, results, start page. Made by `guide_pictures.py` from the real pages with made-up data, 1,200 px wide, WebP, at most 80 KB each, with alternative texts; made again before a release, not compared in CI. No pictures of foreign websites, no real names.
- German is written, not translated word for word; same headings and tables (tested). Sentences stay under 20 words where possible.

- [ ] **Step 1:** Extend the test: every guide is linked from `index.md`, pictures exist in both languages with a text. It fails.
- [ ] **Step 2:** Write; follow `first-hour.md` and `workers.md` literally against a real worker, and correct what does not match.
- [ ] **Step 3: Commit** `docs: first hour, workers, help`

### Task 9: One fix wave, then a re-review

**Files:** as the findings ask; Modify also the design where the code is right, `CHANGELOG.md`, `docs/packages.md`.

- The findings of the four reviewers go into one list `fix-list.md`: double ones joined, each accepted, refused with a reason, or "after 1.0". All Critical and Important ones are fixed. Minor ones only if they are smaller than their entry in the list.
- One implementer per group of files (accounts and ui; queue, updates and llm; docs), one after the other or in worktrees, tests first, each finding with a test that was red. Splits of large modules come last, in commits of their own without any change of behaviour.
- **Re-review** by the reviewer of the field, else a new one who gets the findings and the changes: each finding "addressed" or not, new holes in the changes only. Two rounds at most; what is open then goes to the owner with a recommendation.
- The guides are read once more against the changed pages.

- [ ] **Step 1:** `fix-list.md`. [ ] **Step 2:** Fixes. [ ] **Step 3:** Re-review: no Critical, no Important left. [ ] **Step 4:** Full suite, browser suite, wide font, licences, image and upgrade in CI, on one commit. Commits `fix: findings of the audit on <field>`.

### Task 10: Candidate, the owner's check, v1.0.0

**Files:** Create `src/harvester/check_report.py`, `ui/routes_check.py`, `ui/templates/check.html`, `docs/user-guide/{en,de}/release-check.md`; Modify `ui/routes_statistics.py`, locales, `README*.md`, `docs/packages.md`, `CHANGELOG.md`, `pyproject.toml`, `uv.lock`, `.env.example`; Test `tests/test_check_report.py`, `tests/ui/`.

**The check report** (admins: "Statistik", "Prüfbericht"): a page that shows, and a button that downloads as JSON, what a chosen source has done. It holds version, kinds of worker features, number of workers and address groups; pages found, chosen, read, failed by code; pages per minute; per AI purpose calls, tokens, cost, time, answers refused by reason; fill rate and origins per field; of the last judgement the groups by verdict and how many lines and pages the user has changed; updates with their counts. **It never holds** addresses, names of sources, users, workers or files, titles, texts, wishes, messages, keys or notes. The model's name and the host of the endpoint are in it only if the admin leaves a tick. The page shows the whole content before the download.

**The guided check** (`release-check.md`), about 15 minutes of work and some waiting, below 1 USD:
1. Redeploy at Hostinger; the version in the footer; `/users` over HTTPS. (2 min)
2. "KI": enter the key, "Verbindung prüfen", compare the prices with the provider's page. (2 min)
3. Chat: "Erschließe alle Artikel von ..." for three websites of the owner's choice: a WordPress site, a news or magazine site, a school or OER site; limit 200 pages each. On each card look at 20 lines, correct, take over. (6 min)
4. Set "WLO Basis", AI on, limit 1 USD, about 35 pages per site, so 100 in all; read. (1 min, then waiting)
5. Open ten results: subject, level, licence with evidence, right or wrong, into the form of the page. (3 min)
6. Download CSV, open it in Excel; press "Aktualisieren": nothing new, no cost. (1 min)
7. If a worker has a search engine: one search order, 10 hits. If there is an agreement: one page by full extraction.
8. Download the report and send it.

**Passed** if: at most 5 % of the chosen pages do not fit and none of the wanted groups is missing on two of three sites; at least 90 of 100 pages read; no wrong licence; at least 8 of 10 looked at without a wrong subject or level; cost within twice the estimate; the second update costs nothing. In addition `evaluate.yml` with its goals (0.95, 0.95, 10 %) if the owner has stored a key there. What fails becomes a finding, is fixed, and only its steps are repeated.

**What may be claimed**

| When | Name | Words |
|---|---|---|
| Package 8 merged, check not run | `latest`, no tag | "Complete, tested with simulated models and test websites. The check with a real model and real websites is pending." |
| The owner needs a fixed version earlier | v0.9.0 | the same; the workflow marks 0.x as a pre-release by itself |
| Check passed | v1.0.0 | "Checked with <model> on three websites, 100 pages, on <date>": the figures, in the notes and in `docs/packages.md`. Search engine, full extraction, other endpoints and other panels are named as not tried, unless step 7 was done |

- **Changelog:** one section `[1.0.0] - <date>`, written for readers who see the project for the first time, in groups (sources, reading, metadata, AI and chat, updates, files, operation, security), at most 60 lines. The heading `[0.1.0] - not released yet` goes, since nothing was ever tagged, and `release_notes.py` would take it for a release. A short part "If you have used `latest` before" says: backup is made by itself, the first update reads every page once, the memory limit is new and Hostinger keeps the old compose file, so its text has to be replaced once.
- **Release pull request**, after the check: version 1.0.0 in `pyproject.toml` and `uv.lock` (`uv lock`, nothing else changes), changelog with the date, status in both READMEs, `docs/packages.md` with the figures, the example number in `.env.example` and the install guides, the sentence "only been tested with a simulated one" in `chat.md`.
- `latest` stays the newest build of `main`, as in text-extraction; the guide recommends `HARVESTER_VERSION=1.0.0` for those who do not want this.

- [ ] **Step 1: Failing tests:** the report of a source full of marked words (address, titles, wish, names, key) holds none of them; figures against hand-counted ones; users get 403; both languages, 320 px, axe.
- [ ] **Step 2: Fail, implement, full check, commit** `feat: a check report without names, addresses and texts`. Final review of the whole package, pull request, merge.
- [ ] **Step 3: Rehearsal** of `release-check.md` with a real worker, the scripted model and three test sites, so that the owner meets no mistake of the guide; the report of it is thrown away and never quoted as a result.
- [ ] **Step 4 (owner):** the check. [ ] **Step 5:** Release pull request; `scripts/check_release.py v1.0.0` passes on it apart from the commit on `main`.
- [ ] **Step 6 (owner):** tag. Then: the page of the release has the notes and is no pre-release; `1.0.0` and `1.0` can be pulled for both platforms; "clean machine" with `HARVESTER_VERSION=1.0.0` is green; an upgrade from `sha-49815c9` too.

---

## What only the owner can do

1. **Branch protection** (once, 2 minutes): GitHub, "Settings", "Branches", rule for `main`: pull request needed, checks `ci`, `browser`, `compose`, `image (amd64)` needed, no force push. A second rule for tags `v*`: only he creates them.
2. **Deploy at Hostinger** by the guide, beside text-extraction or on a VPS of its own, with `DOMAIN` and `SETUP_CODE`.
3. **The check** of Task 10 with his key, and a monthly limit at the provider before it. Never send the key in a chat or a report.
4. Optional: the key as secret `LLM_KEY` of an environment `evaluation` in the repository, with himself as "Required reviewer" (whoever may start the workflow can send the key to any address), then "Actions", "evaluate", "Run workflow".
5. **The tag**, after the release pull request: "Releases", "Draft a new release", tag `v1.0.0` on `main`, "Publish"; or `git tag v1.0.0 && git push origin v1.0.0`. The workflow fills in the notes.
6. Ten minutes with VoiceOver or NVDA over start page, tree and results, or a person who uses one. Not needed for the tag.
7. In text-extraction, as separate small tasks: pass on a target's `Retry-After`; `GET /v1/queue`.

## Rulings

- **The tag comes after the real check, not with the merge.** If wrong: v1.0 is some days late; `latest` can be used meanwhile. The other way round, a version called 1.0 might choose wrong pages, and nobody would have known.
- **Known gaps are closed before the audit.** If wrong: the reviewers start a day later. Else they would report what is known, and the new code would have no reviewer.
- **Four reviewers, one commit, no changes.** If wrong: a finding is made twice; the list joins it.
- **One changelog section 1.0.0** instead of 0.1 to 0.3 afterwards: there was never such a version to pull. If wrong: the history of the packages is still in git and `docs/packages.md`.
- **An automatic backup before each migration, three kept.** If wrong: up to three times the size of the database on the disk; a start with a large database takes longer by the copy.
- **A memory limit of 1 GB, measured first.** If too small: the container is restarted in the middle of work, which it survives; the variable raises it. Without one a large file can take the text-extraction on the same VPS down.
- **Publishing waits for the tests.** If wrong: `latest` comes about 7 minutes later.
- **Report as a page, not as a command,** since the owner works in the Docker Manager. If wrong: one page too many.
- **`latest` follows `main` also after 1.0.** If wrong: a user without a fixed version gets an unfinished state; the backup and the green tests limit it, and one line in the compose file changes it.
- **No dark mode, no rights per source, no Firefox tests in CI for 1.0.** If wrong: added later without a change of data.
- **Removing users is added** although the brief does not ask: names and chats are personal data. If wrong: one button too many.
- **Large modules are split only with a reason from the audit.** If wrong: they stay harder to read; a large move just before a release is the greater danger.
