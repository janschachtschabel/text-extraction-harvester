# Package 2: Workers and Queue Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Admins register text-extraction workers and see how they do; a queue spreads pages over them within rate limits, survives failures and restarts, and is visible as a whole.

**Architecture:** An asyncio dispatcher in the server process decides with a pure planner (no clock, no I/O of its own) and talks to workers through one httpx client. Everything it must remember is in SQLite: runs, tasks and the jobs sent to workers. Every database call of the dispatcher runs in its own single-thread executor, never on the event loop and never in the web pool.

**Tech Stack:** as package 1, plus httpx, cryptography (Fernet), htmx 2.0.11 (vendored, as in the sister repo).

**Spec:** `docs/superpowers/specs/2026-12-24-harvester-design.md` sections 3, 4, 6, 13, 14, 16

**Worker API:** `tests/contract/worker-openapi.json` (generated from text-extraction 0.1.17), source read only in `/home/claude/text-extraction` (`jobs_api.py`, `job_models.py`, `info.py`, `envelope.py`, `extract_models.py`).

## Global Constraints

- Everything under "Global Constraints" of `2026-12-24-package-1-base.md` stays in force (languages, licences, 14 days, ruff, mypy, CSP, logs, no secrets in logs).
- Worker keys are encrypted at rest, never shown again, never logged, never in an exception text. `httpx` and `httpcore` loggers are muted below WARNING.
- Calls to a worker: only its registered base URL, no redirects, certificate checks on, connect 5 s, read 30 s, answer at most 100 MB, `User-Agent: text-extraction-harvester/<version>`.
- `POST /v1/batch`: at most 20 URLs, one run per batch, at most 4 open batches per worker.
- Retries: only `error.retryable`, at most 3 attempts, waits 30 s and 120 s. `bot_protection` is never retried. A worker that is down gives its tasks back without using up an attempt.
- Site pause after 429 or 503 of the site: the reported `retry_after_seconds`, else 60 s doubling to at most 900 s; reset by a success; it holds for the whole harvester and survives a restart.
- Default limits of a run, per website and IP group: 60 pages per minute, 8 pages at once. Where two runs touch one website the stricter limit counts.
- Contract mode sends `compliance: ignore` and `unblock: true`, only to workers whose `/v1/info` says role `admin` and feature `unblock`.
- Never send `structured.strategy: auto`.
- All users see and steer all runs; only admins see and manage workers.

## Review Focus

1. The process dies between sending a batch and storing its job id: after the restart no page is lost and no task stays "in work" for ever. (Task 2)
2. A worker accepts a batch and then hangs or forgets it (404 for the job): its pages finish elsewhere; an answer that comes late is ignored, no page counts twice. (Task 2)
3. The worker's key allows few requests per minute: polling slows down instead of running into 429. (Task 2)
4. A user cancels a run while pages are in work: nothing more is sent, the worker's job is deleted, late results do not revive the run. (Task 2)
5. A worker URL with a path, trailing slash, `localhost`, missing scheme or a wrong key: a sentence that says what to change. (Tasks 1 and 3)

---

### Task 1: Secrets, worker registry, worker client

**Files:**
- Create: `src/harvester/secrets.py`, `src/harvester/workers/{__init__,models,errors,client,service}.py`, `src/harvester/migrations/versions/0002_workers.py`
- Modify: `src/harvester/{admin_cli,server,app,logging}.py`, `docs/user-guide/{de,en}/install.md`, `tests/image/check_image.sh`, `CHANGELOG.md`
- Create: `tests/fakes/worker.py`; Test: `tests/test_secrets.py`, `tests/workers/test_{client,service,contract}.py`, `tests/test_admin_cli.py`

**Interfaces (produces):**
- `secrets.SecretBox.open(data_dir: Path) -> SecretBox` (creates `secret.key`, mode 0600, atomically, on first use; a missing key while encrypted values exist is an error at start that names the file and the restore), `seal(raw: str) -> str`, `reveal(sealed: str) -> str` (`SecretUnreadableError`).
- `harvester-admin backup` now writes one `harvester-<UTC time>.tar.gz` (0600) with `harvester.db` and `secret.key`; new `harvester-admin restore FILE` (refuses while a server uses the data folder, checks the archive members by name, keeps the replaced files as `*.before-restore-<time>`, removes `-wal` and `-shm`). Guides follow; the restore steps become one command.
- `workers.models.Worker(id, name unique, name_key, base_url unique, key_sealed, enabled, max_pages default 20, ip_group null, address null, state, state_since, version null, role null, features JSON, limits JSON, last_error null, last_error_at null, last_seen_at null, created_at)`; `state`: `ready | busy | limited | faulty | unreachable | off`.
- `workers.client.WorkerClient(base_url, key, *, transport=None)` async: `info() -> WorkerInfo`, `submit(urls: Sequence[str], options: ExtractOptions) -> str` (job id), `job(job_id, offset) -> JobPage`, `delete_job(job_id) -> None`, `aclose()`. Errors, all `WorkerError(kind, retry_after: float | None)`: kinds `unreachable, unauthorized, forbidden, limited, overloaded, refused, gone, invalid_answer`. Answers are parsed with pydantic models that ignore unknown fields.
- `workers.client.ExtractOptions(mode, format, contract, links, languages, selectors)` with `payload(urls) -> dict`.
- `workers.service.WorkerService(database, secrets, now)`: `list_workers() -> list[WorkerView]`, `add(name, base_url, key, max_pages, ip_group)`, `update(id, ...)` (an empty key keeps the old one), `remove(id)`, `set_enabled(id, enabled)`, `client_data(id)`, `record_check(id, CheckResult)`; async `check(base_url, key) -> CheckResult` (info plus resolved address). `normalize_base_url(raw) -> str`: http or https, host required, no credentials, query or fragment; strips a trailing slash and a trailing `/v1`, `/ui` or `/docs`; keeps another path prefix.
- `WorkerView.group`: the given `ip_group`, else the resolved address, else `worker-<id>`.
- `tests/fakes/worker.py`: `FakeWorker` runs the routes in a thread under uvicorn on a free port, checks every body against the stored OpenAPI, and has switches: per-URL outcome, latency, `die()`, `revive()`, `forget_jobs()`, `rate_limit_per_minute`, `role`, `features`; it records the time of every page per host.

- [ ] **Step 1: Failing tests.** Secrets: round trip, file mode, two processes opening at once share one key, tampered value raises, the raw value is not in the database file. Client: every error kind from a real fake answer (refused connection, 401, 403, 429 with `Retry-After`, 503, 404 job, 200 with HTML, body over the cap, redirect not followed). Service: URL normalization table; duplicate name (casefold) and URL; empty key keeps; the view has no key; `localhost` and private addresses are allowed. Contract: every route, field and enum value the client uses exists in `worker-openapi.json`. Backup and restore round trip with a worker key that is readable afterwards; a tar with `../x` or an extra member is refused; restore beside a running server is refused.
- [ ] **Step 2: Fail, implement, full check, commit** `feat: worker registry and client`

### Task 2: Queue

**Files:**
- Create: `src/harvester/queue/{__init__,models,planner,store,dispatcher,limits}.py`, `src/harvester/migrations/versions/0003_queue.py`
- Modify: `src/harvester/{server,app,internal}.py`
- Test: `tests/queue/test_{planner,store,limits,dispatcher,recovery,done_when}.py`

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - Tables: `runs(id, title, kind, state 'active'|'paused'|'finished'|'cancelled', options JSON, contract, pages_per_minute, pages_at_once, created_by fk null, created_at, finished_at null)`; `tasks(id, run_id fk cascade, position, url, host, state 'queued'|'sent'|'done'|'partial'|'failed'|'cancelled', attempts, not_before null, worker_id fk null, job_row_id fk null, item_index null, error_code null, error_message null, upstream_status null, mode_used null, sent_at null, finished_at null)` with indexes for (state, not_before), (run_id, state), (worker_id, finished_at); `worker_jobs(id, worker_id, run_id, job_id null, created_at, closed_at null)`; `site_pauses(host pk, until, step)`.
  - `queue.store.QueueStore(database, now)`: `create_run(title, urls, options, *, kind="harvest", contract=False, pages_per_minute=60, pages_at_once=8, created_by=None) -> int` (inserts in chunks; same URL once), `pause(run_id)`, `resume(run_id)`, `cancel(run_id)`, `retry_failed(run_id, error_code=None, task_id=None) -> int`, `runs(...) -> list[RunView]` (counters by state), `tasks(filter: TaskFilter, page) -> TaskPage`, `worker_stats() -> dict[int, WorkerStats]` (in work, finished today, pages per minute over 10 minutes, average seconds, error share over the last 200, last error).
  - `queue.store.ResultHandler` protocol: `__call__(session: Session, task: Task, result: PageResult) -> None`, called in the transaction that finishes a task. Default: does nothing. Package 3 stores records there.
  - `queue.planner.plan(state: PlanInput) -> list[Assignment]`: pure function.
  - `queue.dispatcher.Dispatcher(database, workers, store, handler, *, now, sleep)`: `start()`, `async stop(timeout=8.0)`, `wake()`.
  - Metrics: tasks by state, pages by outcome, worker state.

**Rules for `plan`:** skip paused runs, paused sites, tasks before `not_before`, workers that are off, limited, faulty, unreachable or full (`max_pages`, 4 jobs). Runs take turns; within a run sites take turns. For a site choose the IP group that has sent it a page least recently, then in the group the worker with the most room. A token bucket per (site, group) holds at most 10 s worth of `pages_per_minute` (at least 1), so a batch never carries a burst. Contract runs only to capable workers; when none exists, the run shows that reason instead of waiting silently.

**Rules for the dispatcher:** write the `worker_jobs` row and mark the tasks `sent` first, then call the worker, then store the job id. At the start a row without a job id gives its tasks back, one with a job id is polled on. Poll interval per job: at least 2 s, and all requests of one worker together use at most 70 % of its `rate_limit_per_minute`. Items are taken over as they are done, each once: a task accepts a result only while it is `sent` with that job row and index. A job answered 404 is lost: its open tasks go back and count an attempt. A worker that fails 3 calls in a row is `unreachable`; after 60 s in that state its tasks go back without an attempt. A finished or abandoned job is deleted at the worker (best effort). Every enabled worker is checked every 60 s, a broken one too, so it returns by itself. An error in one worker's loop never stops the others: it is logged and the loop goes on.

- [ ] **Step 1: Failing tests**, with a controlled clock where possible:
  - planner: every rule above as its own case; a run of 5,000 pages and one of 10: the small one gets its pages in the first rounds; three workers, two in one group: the site's pages split about evenly between the two groups.
  - store: counters, filters, paging; cancel and retry; 20,000 URLs in one run are stored in under 5 s; `worker_stats` on 100,000 finished tasks in under 200 ms.
  - dispatcher against fake workers: Review Focus 1 to 4; retry waits; `bot_protection` is asked for once; site pause 60, 120, 240 s and reset; a worker's 429 holds only that worker; wrong key makes it `faulty` until the key is changed; `stop()` ends within its time with batches open.
  - recovery: SIGKILL of a real server process mid-run and a new start: every URL ends exactly once with a result.
  - `test_done_when.py`: 500 URLs on 5 hosts, 3 fake workers in 2 groups, one dies half-way: all 500 done, no task failed, and for every (host, group) no 60 s window holds more than the limit plus the bucket (use raised limits and a scaled clock so that the test takes under 60 s).
- [ ] **Step 2: Fail, implement, full check, commit** `feat: queue with fair distribution, rate limits and recovery`

### Task 3: Pages for workers and queue

**Files:**
- Create: `src/harvester/ui/routes_{workers,queue}.py`, templates `workers.html`, `worker_form.html`, `_worker_cards.html`, `queue.html`, `_queue_live.html`, `static/htmx-2.0.11.min.js`
- Modify: `ui/templates/{base,start}.html`, `ui/templating.py`, `ui/static/{ui.css,ui.js}`, locales
- Test: `tests/ui/test_{workers,queue,errors_i18n}.py`, `tests/ui/test_browser.py`

**Interfaces:** Consumes `WorkerService`, `QueueStore`, `Dispatcher.wake`. Produces the message keys `error.<code>.what` and `error.<code>.do` for every error code of the worker API, used by all later pages.

**Behaviour:**
- `/workers` (admin): cards with name, state in words and since when, address, group, version, features as words, in work and most at once, finished today, pages per minute, average time, error share, last error. Buttons: check now, edit, switch off or on, remove (second step; its pages go back). The form checks the connection first and shows the result (version, role, features, limits); it can be saved although the check fails. A key without the admin role: "Volle Erschließung ist mit diesem Schlüssel nicht möglich."
- Two workers in one group get the note that they count as one address for websites.
- `/queue` (all users): runs with progress bar, counts, state, reason when nothing moves; pause, resume, cancel (second step), retry failed; below it the tasks with filters run, worker, state, error and text in the address, 50 per page, filters in the URL. An error shows what happened and what to do.
- Live parts refresh with htmx every 5 s, only while the tab is visible, without losing focus, scroll, open menus or the filter; without JavaScript a reload does the same. An expired session leads to the login, not to a login form inside the page.
- Start page: workers by state (admin), running runs, failed pages, and the next step when there is no worker yet.
- [ ] **Step 1: Failing tests** for the above, plus: role `user` gets 403 on `/workers`; a sealed or raw key is in no answer; foreign text (worker name, error message, URL with markup, `javascript:` URL) is inert; every error code of the contract file has both texts in both languages; browser test with a fake worker: add a worker, start a run through the store, watch it finish, 1440 and 390 px, axe clean.
- [ ] **Step 2: Fail, implement, full check, screenshots reviewed, commit** `feat: pages for workers and the queue`

## Done when

500 URLs over 3 fake workers finish although one dies, and the limits per IP group hold (`tests/queue/test_done_when.py`), and the pages show it.
