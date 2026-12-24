# Package 6: Updates, Schedule, Search Orders Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A source stays current: it is updated by a button or on a schedule, says what is new, changed and gone, and gives its data to other systems at a fixed address. Search orders collect new pages from the whole web.

**Architecture:** An update is a row that leads through three known steps: discovery, run, LLM job. An `UpdateService` in the server process moves it on and starts those that are due; it does no work of its own. A search order is a source of the kind `search` whose discovery asks `POST /v1/search`.

**Tech Stack:** as before; no new dependency.

**Spec:** `docs/superpowers/specs/2026-12-24-harvester-design.md` sections 4, 7 (table of kinds, "Rules stay"), 11, 12, 13.

## Global Constraints

- `CLAUDE.md` and the "Global Constraints" of the earlier plans stay in force. Migration 0007 counts as released; new ones: 0008 (Task 1), 0009 (Task 2), 0010 (Task 3).
- An unchanged page never causes a call to the LLM. A `manual` value is never overwritten.
- An update of a source with the LLM keeps to the source's limit per job. A schedule never spends more than that per update.
- A page counts as gone only after 404 or 410, or when two complete discoveries in a row did not have it. A discovery that failed, was cancelled or hit a limit (`max_pages_reached`, `links_truncated`, blocked pages) proves nothing about missing pages. Pages of a list or a search order go only by 404 or 410.
- The record of a page that is gone stays.
- New setting `TIME_ZONE` (default `Europe/Berlin`), for schedules and shown times without a browser.
- After an upgrade nothing starts by itself: every source has the schedule "never".

## Review Focus

1. The server was off when an update was due, or was off for a week; clocks change in March and October; the 31st in a month with 30 days: one update, not seven, at a sensible time. (Task 1)
2. A site is down or blocks for a day: no page is marked gone, no record loses its text, the report says what happened. (Task 1)
3. An update is due while the source is being read, searched, changed or removed, or another update still waits: it waits or is left out, and never runs twice. (Task 1)
4. A feed link is guessed, revoked, or fetched every second by a machine; the source is a contract source; the file is 500 MB. (Task 3)
5. A search order whose terms bring the same hits every day, tracking parameters, 1,000 domains, one engine down: only new addresses, never above the limit. (Task 2)

---

### Task 1: Updates, changes, schedule, clean-up (service)

**Files:** Create `src/harvester/updates/{__init__,models,service,schedule,report}.py`, `migrations/versions/0008_updates.py`; Modify `sources/{models,service,discovery}.py`, `records/{models,service}.py`, `queue/store.py`, `metadata/runner.py`, `settings.py`, `app.py`, `server.py`; Test `tests/updates/`.

**Interfaces (produces):**
- Tables in 0008:
  - `updates(id, source_id fk cascade, trigger 'user'|'schedule', read_all bool, state 'waiting'|'finding'|'reading'|'describing'|'done'|'failed'|'cancelled', reason null, discovery_id fk null, run_id fk null, llm_job_id fk null, counts JSON {new, changed, unchanged, gone, failed, undecided}, created_by fk null, created_at, finished_at null)`.
  - `changes(id, record_id fk cascade, update_id fk null, run_id fk null, key, old JSON, new JSON, at)`: key `content` (word counts and the first 300 characters around the first difference), `title`, or the key of a metadata field; index on `(record_id, at)`.
  - `pages` gets `missed int default 0`, `read_lastmod` null; `sources` gets `schedule 'never'|'daily'|'weekly'|'monthly'`, `schedule_at` (`HH:MM`), `schedule_day` null (0 to 6, or 1 to 31), `next_update_at` null, `schedule_by` fk null; `runs` gets `counts JSON` null (written when its tasks are cleaned up).
- `schedule.next_after(schedule, moment, zone) -> datetime | None`, pure. A day that a month lacks is its last day; a time that the clock change leaves out is the next one that exists; one that comes twice counts once.
- `service.UpdateService(database, sources, discovery, llm_jobs, now, zone)`: `start()`, `stop()`, `begin(source_id, by, *, read_all=False) -> int` (`UpdateOpenError` if one is open), `cancel(id)`, `list(source_id)`, `get(id)`, `set_schedule(source_id, schedule, at, day, by)` (contract sources: admins). Missed updates are made up once, at the start of the server spread over 10 minutes.
- What is read (`_wanted`): selected pages that are new or never read; whose `lastmod` differs from `read_lastmod`; without `lastmod` all; failed ones; with `read_all` all. A page without `lastmod` on a site where others have one counts as without.
- `records.store_result` writes changes for the content and the title; the metadata runner writes a change for every field whose value (not origin alone) differs from the last computed one, never for the first computation and never for "Neu berechnen" (its cause is a new set, not the page): `mark_due` gets the cause.
- 404 and 410 mark a page gone at once; a page that answers again is no longer gone.
- Clean-up once a day: tasks of runs that ended more than 90 days ago (setting `KEEP_TASKS_DAYS`, 0: for ever) go in portions, their counts stay in `runs.counts`, and every page that shows figures of a run uses these; discoveries and updates of the same age keep only their rows, `changes` stay 365 days (`KEEP_CHANGES_DAYS`).

- [ ] **Step 1: Failing tests:** Review Focus 1, 2, 3; **done when:** a changed test site (3 new, 2 changed, 1 gone with 410, 1 missing twice, 94 unchanged) gives exactly these figures and changes, and reads no page whose `lastmod` is the same; a manual value survives; 200,000 pages and 5,000 due sources stay fast; restart in every state.
- [ ] **Step 2: Fail, implement, full check, commit** `feat: updates with a schedule and a history`

### Task 2: Search orders (worktree, parallel to Task 1)

**Files:** Create `sources/search.py`, `migrations/versions/0009_search.py`; Modify `workers/client.py` (`POST /v1/search`), `sources/{models,service,discovery}.py`, `ui/routes_{sources,selection}.py`, templates, locales, guides; Test `tests/sources/test_search.py`, `tests/ui/`, contract test, fake worker.

- `sources` gets `search JSON` null: `{terms: [1..20], language, period 'any'|'day'|'week'|'month'|'year', allowed: [domains], blocked: [domains], most_new: 1..500 (default 50), take: 'review'|'all'}`; what the worker's route cannot do (check its schema) is filtered here or left out with a word to the user.
- `pages` gets `snippet` null; `origin` is `search:<term>`. Hits of all terms are taken in turn (best of each first), addresses compared by `url_key` without tracking parameters (`utm_*`, `gclid`, `fbclid`, `mc_*`), known ones dropped, at most `most_new` per run. `take: 'all'` selects them, `review` leaves them open. A page that a user rejected never comes back; a blocked domain neither.
- The same discovery service, states, waits (`Needs(search=True)`), errors and cancel; one term failing is a warning, all failing an error. At most one request per 2 seconds, since the workers ask search engines.
- "Neue Quelle" offers three kinds in plain words: "Eine Website", "Eine Liste", "Eine Suche im Netz" with the sentence what each is good for. The review list shows title, domain, snippet, term; the tree has the domains as its first level; "Diese Domain nie" blocks a domain; "Als eigene Quelle anlegen" on a domain. Contract mode is not offered.
- No worker with search: a sentence for admins and one for others, before the user fills in the form.

- [ ] **Step 1: Failing tests:** Review Focus 5; both languages, without JavaScript, heights with 1,000 hits on 300 domains; a real worker as far as it goes without a network (SearXNG is not here: the error path).
- [ ] **Step 2: Fail, implement, screenshots, full check, commit** `feat: search orders`

### Task 3: Stable links and statistics (worktree, parallel to Tasks 1 and 2)

**Files:** Create `src/harvester/feeds/{__init__,models,service}.py`, `src/harvester/statistics.py`, `migrations/versions/0010_feeds.py`, `ui/routes_{feeds,statistics}.py`, templates; Modify `exports/{service,writers}.py`, locales, guides; Test `tests/feeds/`, `tests/test_statistics.py`, `tests/ui/`.

- `feeds(id, source_id fk cascade, name, token_hash unique, format 'json'|'jsonl'|'csv', options JSON as for exports, created_by fk null, created_at, revoked_at null, last_used_at null, uses int)`. Token: 256 random bits, shown once; the address is `/feeds/<token>`. Contract sources: only admins make a link.
- `GET /feeds/<token>`: no login, no cookie; 404 for unknown and revoked ones alike; `X-Robots-Tag: noindex`, `Cache-Control: private`, `ETag` and `Last-Modified` with 304; `?since=2026-12-01` or `?since=<ISO moment>` gives only what changed since. It serves a file that is built when it is older than the data and at most every 10 minutes; while the first is built, 503 with `Retry-After`; the old one is served while a new one is built. At most 60 requests a minute per link (429). Removing the source or the link removes the file. The token never appears in a log line (tested, also in the access log).
- Export form: "Nur was sich geändert hat seit" with a date or "seit dem letzten Export"; JSON has `status`, `first_seen`, `last_changed`, and pages that are gone as `"status": "gone"` when asked for.
- Statistics tab of a source and page "Statistik" over all: pages by state, read per day (30 days), errors by kind, fill rate per metadata field with its origins, cost per month, by worker. Plain HTML tables with bars by CSS classes or `<progress>` (no inline style); computed in under 1 s at 200,000 records, else kept for 10 minutes with the time of its making.

- [ ] **Step 1: Failing tests:** Review Focus 4; 50,000 records as a feed while a run writes; figures against hand-counted data; heights.
- [ ] **Step 2: Fail, implement, screenshots, full check, commit** `feat: stable links and statistics`

### Task 4: Updates in the pages, guides, done-when (after 1 to 3)

**Files:** Modify `ui/routes_{sources,results}.py`, `ui/routes_start.py` or what serves the start page, templates, locales, guides (`updates.md` new in both), README, `docs/packages.md`, `CHANGELOG.md`; Test `tests/ui/`, `tests/test_done_when_updates.py`.

- Source head: "Aktualisieren" as the main button once a source has been read, with "Alles neu lesen" beside it, folded; the next update and the last report in one line ("Heute 6:00: 3 neu, 2 geändert, 1 verschwunden").
- Tab "Vorgänge" lists updates with report, their steps and what each found; a figure leads to its pages. Schedule in "Einstellungen": Nie, Täglich, Wöchentlich, Monatlich with time and day in words; for sources with the LLM the most it may cost a month.
- "Neu, bitte entscheiden" for pages that no rule covers, on the start page as well.
- Record page: "Verlauf" with old and new values, the newest first, 25 per page; results filter "geändert seit".
- Start page: running, needs attention, due next, last reports; short with 1,000 sources.
- **Done when:** the changed test site and a daily search order over two days, through the pages, with a clock that is moved.

- [ ] **Step 1: Failing tests**, both languages, without JavaScript, axe, heights; a run with real workers and a test site that changes between two updates.
- [ ] **Step 2: Fail, implement, screenshots, full check, commit** `feat: updates, schedules and history in the pages`

## Rulings

- One table `updates` leads through the existing steps instead of a new kind of queue: each step already survives restarts, waits and errors.
- Changes of metadata after "Neu berechnen" are not in the history: they say something about the set, not about the page.
- Feeds serve a built file, not a query: 100 readers cost no more than one.
