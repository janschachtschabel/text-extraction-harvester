# Package 3: Sources and Results Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A user enters a website, a list or a file, picks pages in a tree, starts the reading and downloads the result as JSON, JSONL, CSV or ZIP. This is v0.1.

**Architecture:** `sources` holds sources, their pages and the selection rules; the state of every page is stored, so tree and lists are plain SQL. Discovery is a service of its own that talks to a worker through one new entry of the dispatcher (`call`), which respects budget and pauses. Records are written by the queue's result handler; exports are built from them in a background thread.

**Tech Stack:** as before, plus `python-multipart` (Apache-2.0), `openpyxl` (MIT) and `defusedxml` (PSF).

**Spec:** `docs/superpowers/specs/2026-12-24-harvester-design.md` sections 4, 7, 11 to 14, 16. Search orders come with package 6, the LLM selection with 7, metadata sets with 4, previews with 5.

**Worker API:** `tests/contract/worker-openapi.json`; source read only in `/home/claude/text-extraction/src/text_extraction/site/`.

## Global Constraints

- Everything in `CLAUDE.md` and under "Global Constraints" of the plans of packages 1 and 2 stays in force.
- Discovery sends `discovery: sitemap_first`, `apis: true`, `metadata: false`; `compliance: enforce` where the key may choose, `ignore` for a contract source (only admins switch contract mode on, with a note on the agreement). At most one discovery at a time per worker: it uses the fifth job slot, which batches never take.
- The harvester fetches no foreign address itself.
- Bounds: file 20 MB, 100,000 rows, 50 columns, cell 2,000 characters, XLSX at most 200 MB unpacked, 200,000 pages per source, address 2,048 characters. Beyond a bound: a sentence that names it, never a silent cut. No formula is evaluated.
- Page text and everything a site or file says is foreign: always escaped, never as HTML, links with `rel="noopener noreferrer"`.
- All users see and steer all sources and results; only admins set contract mode or change a source that has it on.
- Every main action works without JavaScript.

## Review Focus

1. A flat site (5,000 pages directly under `/`) and a deep one (`/2024/01/02/x/`): both trees are usable and answer within a second. (Tasks 1, 4)
2. The user ticks a node, unticks one below, unticks a single page, then discovery runs again: new pages follow the most specific rule, hand decisions stay, pages without a rule wait for a decision. (Task 1)
3. A worker dies or restarts in the middle of a discovery: it goes on elsewhere or says why it ended; what was found is kept. (Task 2)
4. A CSV from Excel (UTF-8 with BOM or Windows-1252, semicolon) with addresses without `http://`, blank lines and duplicates: right column proposed, a clear count of what was taken and what not. (Tasks 1, 4)
5. A page fails on the second reading: the earlier record stays, marked as old; exports keep it. (Task 3)

---

### Task 1: Sources, pages, tree, files

**Files:** Create `src/harvester/sources/{__init__,models,urls,tree,files,service,errors}.py`, `src/harvester/records/{__init__,models}.py`, `src/harvester/exports/{__init__,models}.py`, `src/harvester/migrations/versions/0004_sources.py`; Modify `queue/{models,store}.py`, `app.py`, `pyproject.toml`; Test `tests/sources/test_{urls,tree,files,service}.py`.

**Before the feature, own commit** `fix: small findings of the package 2 re-review`: (a) `ui/routes_workers.py` `_submit`: a new kept token replaces the one that came with the form; (b) `queue/worker_loop.py`: a trial of a distrusted worker that ends as LOST also waits 5 minutes for the next; (c) `queue/store.py` `_why_it_waits`: the time shown for a paused site is not earlier than the page's own `not_before`.

**Interfaces (produces):**
- Tables (all in 0004, also for Tasks 2 and 3):
  - `sources(id, name, kind 'website'|'list'|'search', start_url null, overview_urls JSON, max_pages, depth, scope 'host'|'path', mode, format, languages JSON, contract, contract_note null, pages_per_minute, pages_at_once, created_by fk null, created_at, updated_at)`
  - `pages(id, source_id fk cascade, url, url_key, node, origin, title null, type_guess null, lastmod null, extra JSON null, decision 'open'|'selected'|'rejected', decided_by 'rule'|'user'|null, first_seen_at, last_seen_at, gone_at null, read_at null, read_state 'success'|'partial'|'failed'|null, error_code null)`, unique `(source_id, url_key)`, indexes `(source_id, node)`, `(source_id, decision)`.
  - `selection_rules(id, source_id fk cascade, node, origin default '', take)`, unique `(source_id, node, origin)`.
  - `discoveries(id, source_id fk cascade, worker_id fk null, job_id null, state 'waiting'|'running'|'finished'|'failed'|'cancelled', stage JSON, found, added, outside, blocked, error_code null, warnings JSON, created_by, created_at, finished_at null)`
  - `records(id, page_id fk cascade unique, source_id fk cascade, run_id fk null, status 'new'|'changed'|'unchanged', state 'success'|'partial', final_url, title, language, word_count, format, content_type, mode_used, content_hash, warnings JSON, page_data JSON, first_read_at, last_changed_at, last_checked_at, content)`; `content` is the last column, since SQLite reads through it to reach later ones.
  - `exports(id, source_id fk cascade, format 'json'|'jsonl'|'csv'|'zip', options JSON, state 'waiting'|'running'|'ready'|'failed', file_name, size, rows, error_code null, created_by, created_at, finished_at null, expires_at null)`
  - `runs.source_id` (fk null, set null), `tasks.page_id` (fk null, set null).
- `sources.urls`: `clean_url(raw) -> str | None` (adds `https://` to a bare host name, drops the fragment unless `#/` or `#!`, IDNA host, length bound); `url_key(url) -> str` (without scheme, `www.`, default port, trailing slash, tracking parameters `utm_*`, `fbclid`, `gclid`, `mc_cid`, `mc_eid`; the order of other parameters stays); `node_of(url) -> str`: host without `www.` plus the directory of the path, always ending in `/`: `https://www.example.org/artikel/x` gives `example.org/artikel/`, and `/artikel/` itself belongs to `example.org/artikel/`; at most 8 levels, deeper ones count to the eighth.
- `origin` of a page: a short stable string of where it came from: `sitemap:<file name>`, `wordpress:<post type>`, `drupal:<type>`, `feed`, `link`, `overview`, `file`, `hand`. The first one that was seen stays, except that `link` gives way to any other.
- `sources.service.FoundPage(url, origin, title=None, type_guess=None, lastmod=None, extra=None)`.
- `sources.service.SourceService(database, now)`: `create(draft: SourceDraft, by) -> int`, `update(id, draft, by)`, `get(id) -> SourceView`, `list_sources() -> list[SourceCard]` (counts: found, selected, read, failed; last run; running), `remove(id)` (not while a run or discovery is active; deletes pages in portions), `add_found(session, source_id, pages: Iterable[FoundPage], *, decision=None) -> Added(added, known, invalid, over_limit)`, `replace_list(source_id, pages)` (missing ones get `gone_at`, returning ones lose it), `tree(source_id, node=None) -> list[TreeNode]`, `pages(source_id, filter: PageFilter, page) -> PagePage` (filter: node with or without what is below, origin, decision, read state, text, gone), `decide_node(source_id, node, origin, take: bool)`, `decide_pages(source_id, page_ids, take: bool)`, `decide_filtered(source_id, filter, take)`, `start_run(source_id, by, *, only_unread: bool) -> int` (selected pages that are not gone; `NothingToReadError`).
- `queue.store.QueueStore.create_run(..., source_id=None, page_ids: Sequence[int | None] | None = None)`; run views name their source.
- `sources.tree.TreeNode(key, origin, label, depth, total, selected, rejected, open, gone, samples: list[str], state 'all'|'some'|'none', has_children)`.
- `sources.files.read_table(name: str, content: bytes) -> Table(columns: list[str], rows: list[list[str]], url_column: int | None, title_column: int | None)`; CSV and TSV (separator and encoding guessed: UTF-8 with or without BOM, else Windows-1252), TXT (one address per line), JSON (list of strings, list of objects, or an object with exactly one such list), JSONL, XLSX (first sheet with content, values only). `FileError(code)` with codes `too_large, too_many_rows, too_many_columns, unknown_format, unreadable, no_rows`. `found_pages(table, url_column, title_column, keep: Sequence[int]) -> tuple[list[FoundPage], list[int]]` (the second: numbers of the rows without a usable address). `extra` maps column name to value.

**Rules for the selection:** a tick on a node writes one rule for `(node, origin)`, removes the rules below it, clears the hand decisions below it, and sets every page below in one statement. The most specific rule wins: the longest node first, then one with an origin before one without. A single page's hand decision beats every rule. A page no rule covers is `open`. A new list source selects everything (`decision='selected'`, `decided_by='rule'`, one rule per host).

**Rules for the tree:** the roots are the hosts. A chain of nodes with one child and no own pages is shown as one row (`2024/01/02/`). When a node directly holds pages of more than one origin and at least 20 pages, its own pages appear as child rows per origin; ticking such a row writes a rule with that origin. Children are sorted by size, at most 200 are listed and the rest as one row "and n more" that leads to the filtered list. `samples`: up to 3 titles, else the readable words of the address.

- [ ] **Step 1: Failing tests.** Every rule above as a case of its own; `url_key` and `node_of` as tables (IDN, port, query, `index.html` stays, percent-encoding case); hypothesis is not a dependency, so a seeded random test compares the stored decisions after 200 random ticks and additions with a slow reference written in the test. Files: each format, BOM, Windows-1252, semicolon, quoted line breaks, a header row recognised or not, blank lines, a zip bomb, a macro file, a broken XLSX, a JSON nested 10,000 deep, a 100,001st row. Service: a second discovery (Review Focus 2), 50,000 pages: `tree` and `pages` under 0.5 s, `decide_node` on the root under 2 s here. Migration from 0003 with data.
- [ ] **Step 2: Fail, implement, full check, commit** `feat: sources with pages, selection tree and files`

### Task 2: Discovery (parallel to Task 3, in a worktree)

**Files:** Create `src/harvester/sources/{discovery,site}.py`; Modify `workers/client.py`, `queue/{dispatcher,worker_loop}.py`, `app.py`, `server.py`; `tests/fakes/worker.py`; Test `tests/sources/test_{discovery,site}.py`, `tests/queue/test_call.py`, `tests/workers/test_contract.py`.

**Interfaces:**
- Produces `queue.dispatcher.Dispatcher.call(function: Callable[[WorkerClient], Awaitable[T]], *, needs: Needs = Needs(), worker_id: int | None = None) -> T` and `Needs(contract=False, browser=False, search=False)`: runs one request at a suitable ready worker (the one named, else the one with the most free requests), after the budget allows it, and feeds health and holds like every other request. `NoWorkerError(reason: WaitReason)`; a `WorkerError` passes through. Packages 5 to 7 use it for screenshots, sample pages and search.
- `workers.client.WorkerClient.site_structure(url, options: SiteOptions) -> str` (job id), `extract(url, options) -> PageResult`; `JobItem` results carry `site: SitePart | None` with only the fields used.
- `sources.site.Collector(start_url, scope)`: pure; `take(items) -> list[FoundPage]`, counters `outside`, `blocked`, `warnings`. Pages come from page items (title of the page), internal links with crawl `queued`, `seen`, `depth`, `max_pages`, `sitemap_first`, file links on the same host, and sitemap entries. Kept is what lies on the start host or below it (`www.` ignored), with scope `path` only below the start directory. Navigation repeats: each address once, the longest title from an API or feed first, then the page's own, then the link text.
- `sources.discovery.DiscoveryService(database, sources, dispatcher, now, sleep)`: `start()`, `stop()`, `begin(source_id, by) -> int`, `cancel(id)`, `latest(source_id) -> DiscoveryView | None`. One asyncio task; its database work goes through one thread of its own.

**Rules:** stages: site structure, then the overview pages one by one with `extract(links=True)` (unblock for contract sources). Pages are stored as they come, so the tree grows. Polls: 2 s, slower when the budget is small. The job is deleted at the end. A restart goes on with the stored job. A lost job or a worker that is gone for more than 2 minutes: once more from the start at another worker, then `failed` with a code. No suitable worker: it waits and says so. `max_pages` and `depth` are cut to what the worker allows (422: once more with 1,000 and 5, with the warning `limits_lowered`). A start address of a sitemap (`.xml`, `.xml.gz`): start at the root of the host and keep only the entries of that sitemap and its children; when the site does not list it, the code is `sitemap_not_listed` with the advice to upload it as a file. A start page that answers `bot_protection` or `robots_disallowed` ends as failed with that code and the advice of the design (section 7, step 2). After a finished discovery of a website, pages not seen in it are only counted (`missing`), not marked gone: package 6 decides that.

- [ ] **Step 1: Failing tests** with the fake worker (a small site with robots, sitemap index, WordPress lists, links; switches for each rule above) and `call`: budget respected, hold after 429, worker removed while waiting, cancel, fifth slot while four batches run, no worker. Contract test covers the new models.
- [ ] **Step 2: Fail, implement, full check, commit** `feat: discovery of a website's pages`

### Task 3: Records and exports (parallel to Task 2, in a worktree)

**Files:** Create `src/harvester/records/service.py`, `src/harvester/exports/{service,writers}.py`; Modify `app.py`, `server.py`, `settings.py` (`EXPORT_DAYS=30`), install guides; Test `tests/records/test_service.py`, `tests/exports/test_{writers,service}.py`.

**Interfaces:**
- `records.service.store_result(session, task, result)`: the `ResultHandler`. Only stores: upsert by `task.page_id`, sets `pages.read_at`, `read_state`, `error_code`. Hash of the text with whitespace collapsed; same hash: `unchanged` and only `last_checked_at`; other: `changed`. A failure leaves an existing record untouched. No page id or no such page: nothing.
- `records.service.RecordService(database, now)`: `records(source_id, filter: RecordFilter, page) -> RecordPage` (text in title and address, status, state; without the content), `get(record_id) -> RecordView`, `counts(source_id) -> RecordCounts`.
- `exports.writers`: `write_json`, `write_jsonl`, `write_csv`, `write_zip(records: Iterable[ExportRecord], head: ExportHead, target: BinaryIO, options: ExportOptions)`. `ExportOptions(content: bool = True, separator: ';' | ',' = ';', only: 'all' | 'selected' = 'selected')`.
- `exports.service.ExportService(database, data_dir, now, keep)`: `start()`, `stop()`, `begin(source_id, format, options, by) -> int`, `list_exports(source_id=None)`, `file(export_id) -> tuple[Path, str]`, `remove(export_id)`. One thread, one export at a time, a temporary file in `data_dir/exports` renamed at the end, disk full gives `disk_full`; a restart begins waiting and running ones again; expired ones go hourly.

**Formats:** the JSON record is that of the design (section 12) with `page` in place of `metadata` and `origins`, which package 4 adds: `url, final_url, title, status, state, first_seen, last_checked, last_changed, content_format, content, language, word_count, page {title, description, keywords, authors, language, license, license_url, license_source, image, published, modified, site_name, canonical_url}, import {column: value}`. JSON has the head `{"source", "run", "exported_at", "count", "records": [...]}`, written as a stream. CSV: UTF-8 with BOM, line end CRLF, lists joined with ` | `, columns `page.title` and so on and `import.<column>`; a text cell that begins with `=`, `+`, `-`, `@`, tab or CR gets a leading `'`, numbers of our own do not. ZIP: `texte/0001-<slug>.md` or `.txt` with the address in the first lines, and `metadata.json` that names each file. The file name is `<source slug>-<date>.<ending>`.

- [ ] **Step 1: Failing tests:** each rule; an export of 20,000 records of 5 KB stays under 100 MB more memory; a CSV read back with the `csv` module equals the input except for the leading `'`; ZIP names are unique and safe (`..`, umlauts, 300 characters); an export while a run writes; Review Focus 5.
- [ ] **Step 2: Fail, implement, full check, commit** `feat: records and exports`

### Task 4: Pages for sources, results and exports; v0.1

**Files:** Create `ui/routes_{sources,selection,results,exports}.py`, templates, `ui/uploads.py`; Modify `ui/{forms,security,routes_public,routes_queue}.py`, `ui.css`, `ui.js`, locales, `README(.de).md`, `docs/user-guide/{de,en}/` (new: `sources.md`), `docs/packages.md`, `CHANGELOG.md`; Test `tests/ui/test_{sources,selection,results,exports}.py`, `test_browser.py`, `tests/test_done_when_v01.py`.

**Screens:**
- Main navigation: Start, Quellen, Warteschlange, and Worker for admins. "Neue Quelle" on the start page and on "Quellen".
- Guided path: 1 Adresse (one field for an address; "Liste oder Datei" as the second way: text box or upload, then the choice of columns with the first 5 rows) - 2 Seiten - 3 Format und Start (text or Markdown, mode, languages, rates; for admins contract mode with its note; the number of pages and the least time they need at these rates and IP groups).
- A source: tabs Seiten, Ergebnisse, Vorgänge, Einstellungen. Head: name, address, counts, the buttons "Seiten suchen" and "Lesen starten" with the number of pages.
- Seiten: the tree on the left (a list of nested `details`/links; a node opens by htmx or, without JavaScript, by a normal link), the pages of the chosen node on the right as a table with check boxes, filter and paging. Every tree row has a three-state box as a button with `aria-checked`, its number and samples. A banner "n Seiten warten auf deine Entscheidung". While a discovery runs, tree and counter refresh every 5 s without closing opened nodes.
- Ergebnisse: table with search and filters; detail with the text beside the page's data, warnings and links to the site; "Herunterladen" with format, separator, with or without text; the list of finished files with size, age and "Löschen".
- Every error code of discovery, files and exports has a sentence and a next step in both languages.
- `SecurityMiddleware` gets a bound per path (uploads 20 MB plus 64 KiB), and the login is checked before the body is read. Uploaded files wait in `data_dir/uploads` for the column choice, one hour at most, only for the same user.
- `ui.forms.Form.all(name)` for repeated fields; at most 500 fields; two path ids are possible.
- Paths of links in logs hold no secret (there is none yet; stable links come with package 6).

- [ ] **Step 1: Failing tests:** each screen in both languages, without JavaScript as well; rights (a user cannot set contract mode by hand-made form); upload refused without login before its body is read; an escaped title `<script>`; the browser flow at 1440 and 390 px without overflow; **done when:** address, discovery, a node ticked, one below unticked, reading, CSV and JSON downloaded and compared with the fake site; the same with an uploaded file.
- [ ] **Step 2: Fail, implement, screenshots of every new screen, full check, commit** `feat: pages for sources, results and downloads (v0.1)`

## Rulings

- Pages have the states `open`, `selected`, `rejected` and a mark for "gone"; the design's `new` and `proposed` become a date and, with package 7, a proposal beside the decision. Cheaper queries, same meaning.
- The design's groups by sitemap file and content type are child rows in the one tree instead of a second view, so one rule order decides.
- Values from the page appear as `page` in exports until metadata sets exist.
- Rows of old tasks are kept; package 6 adds the clean-up with the history.
