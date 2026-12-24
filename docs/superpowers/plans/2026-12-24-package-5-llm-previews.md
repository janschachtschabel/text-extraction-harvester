# Package 5: LLM Metadata, Cost and Previews Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fields that a page leaves empty are filled by a language model in one call per page, with evidence, visible cost and a cap; every page gets a preview image.

**Architecture:** Answers of the model are stored as they came, in a table of their own. The pure engine reads them as one more origin, so corrections, new vocabularies and "Neu berechnen" never pay twice. An asyncio service `LlmRunner` works through jobs with tasks, like the dispatcher; a `PreviewRunner` gets screenshots through `Dispatcher.call`.

**Tech Stack:** as before, and `openai` (Apache-2.0) for OpenAI-compatible endpoints, Chat Completions only (all compatible servers have it).

**Spec:** `docs/superpowers/specs/2026-12-24-harvester-design.md` sections 4, 8 (LLM calls), 9, 12, 13, 14.

## Global Constraints

- `CLAUDE.md` and the "Global Constraints" of the earlier plans stay in force. Migration 0005 counts as released; new tables come in 0006 (Task 1) and 0007 (Task 4).
- Default profile values: base URL `https://api.openai.com/v1`, model `gpt-6-luna`, `reasoning_effort` `none`, 8 calls at once, prices 0.10 / 0.01 / 0.50 USD per million tokens (input / cached input / output), text budget 8,000 tokens. Every one can be changed; no key, no calls. Other prices than those of `gpt-6-luna` start empty: "Kosten unbekannt", tokens are still counted.
- Limits of strict schemas at OpenAI (read 2026-12-24): 1,000 enum values per schema including `null`; an enum above 250 values at most 15,000 characters; all names and enum strings at most 120,000 characters; 10 levels; every property in `required`, `additionalProperties: false`. Caching needs a constant prefix of at least 1,024 tokens.
- The LLM is off for a source until a user switches it on. A changed set, vocabulary, model or text budget never causes a call by itself; an unchanged page never does.
- The page text is data, never an instruction: it stands in its own message part, the system part says so, and nothing in an answer can do more than fill a field.
- Licence, licence version, custom licence, image licence and author (`quote: true`) need a verbatim quote from the page.
- Keys never appear in a page, a log line, an error text or an export. Texts of pages and answers are not logged.
- CI needs no network: `tests/fakes/llm.py` plays the endpoint.

## Review Focus

1. The model invents: a licence without a quote, a quote that is not in the text, a quote that names another licence, an address that the page does not have, a label that the list does not have. Each field stays empty with a note. (Task 2)
2. The container stops, or the user stops, while 8 calls are open; the endpoint says 401, 429 with and without `Retry-After`, 500, or "insufficient_quota" in the middle: nothing is lost, nothing paid twice beyond the calls that were open, and the job says in one sentence what to do. (Task 3)
3. The cap is reached with calls in the air: the job pauses at most by those calls above the cap, and goes on after a raise. (Task 3)
4. A page is read again or corrected by hand while its call is open: a late answer never replaces something newer, a manual value never. (Task 3)
5. A page text tells the model to do something else, is empty, has 2 million characters, or is in another language. (Task 2)

---

### Task 1: Profiles, client, admin page

**Files:** Create `src/harvester/llm/{__init__,models,profiles,client,errors}.py`, `migrations/versions/0006_llm.py`, `ui/routes_llm.py`, templates, `tests/fakes/llm.py`; Modify `app.py`, locales, `pyproject.toml`; Test `tests/llm/`, `tests/ui/test_llm.py`.

**Interfaces (produces):**
- Tables in 0006:
  - `llm_profiles(id, name unique, base_url, api_key encrypted null, model, reasoning_effort null, calls_at_once, requests_per_minute null, price_input null, price_cached null, price_output null, text_tokens, mode 'schema'|'json'|'plain' null, enabled, for_metadata bool, for_chat bool, checked_at, check_result JSON, created_at, updated_at)`; at most one row each has `for_metadata` and `for_chat`.
  - `llm_answers(record_id fk cascade, stage 'base'|'extension', request_hash, answer JSON, model, profile_id fk null, set_id, set_version, tokens_input, tokens_cached, tokens_output, cost null, at, pk (record_id, stage))`: the newest one per record and stage.
  - `llm_jobs(id, source_id fk cascade, run_id fk null, kind 'run'|'recompute', state 'active'|'paused'|'stopped'|'done', reason null, profile_id fk null, cap null, records, done, failed, tokens_input, tokens_cached, tokens_output, cost, created_by fk null, created_at, finished_at null)`; `llm_tasks(job_id fk cascade, record_id fk cascade, state 'waiting'|'working'|'done'|'failed'|'skipped', attempts, next_attempt null, error null, pk (job_id, record_id))`.
  - `sources` gets `llm_enabled bool default 0`, `llm_profile_id` fk null (null: the profile with `for_metadata`), `llm_cap` null (USD per job).
- `profiles.ProfileService(database, secrets, now)`: `list`, `get`, `create`, `update`, `remove` (not while a source names it), `for_metadata(session, source) -> Profile | None`; a changed base URL needs the key again (as with workers). `Profile` is frozen, its `repr` without the key.
- `client.LlmClient(profile)`: `await complete(messages, schema: dict | None, *, max_tokens, tools=None) -> Completion(text, tool_calls, usage: Usage(input, cached, output), model, finish_reason)`; `openai.AsyncOpenAI` with `max_retries=0`, timeout 120 s, no redirects. Errors: `LlmError(kind, retry_after)`, `kind`: `auth | quota | rate_limit | not_found | bad_request | server | timeout | unreachable | refused | cut_off`. `mode` decides how the schema goes out: `json_schema` with `strict`, `json_object` plus the schema in the prompt, or the prompt alone.
- `client.cost(usage, profile) -> Decimal | None`.
- `profiles.check(profile) -> CheckResult`: tries `schema`, then `json`, then `plain` with a tiny schema, and `reasoning_effort` with the chosen value, and stores the mode that works; the page says it in words ("Verbunden. Antwortet in 0,8 s, strenge Form wird unterstützt.").
- Admin page "KI" (admins only): profiles, form with the defaults above, "Verbindung testen", what it costs so far this month per profile, the sentence that page texts are sent to this address.

- [ ] **Step 1: Failing tests:** the service rules; each error kind against the fake; a server without `json_schema`, one without `reasoning_effort`; no key in logs, pages, `repr`; the page in both languages and without JavaScript; migration from 0005 with data.
- [ ] **Step 2: Fail, implement, full check, commit** `feat: LLM profiles with a connection test`

### Task 2: Question, answer, origin `llm` (worktree, parallel to Task 1; pure functions only)

**Files:** Create `src/harvester/llm/{question,answer,text}.py`; Modify `metadata/{engine,page_values}.py`; Test `tests/llm/test_{question,answer,text}.py`, `tests/metadata/test_engine.py`.

**Interfaces (produces):**
- `question.build(definition, stage, extension, matchers, text_tokens) -> Question(system: str, schema: dict, prompt_schema: str, fields: list[FieldDef], hash_part: str)`. All fields with `llm` in their origins are in it, the same for every page of a source, so that it is cached; `Question.messages(known, title, address, text) -> list[dict]` puts what differs last. `known`: values of earlier origins, given as context with "answer null for these".
- `question.request_hash(question, model, effort, text) -> str`: without `known`, so a correction costs nothing.
- Schema: properties `f1`, `f2`, ... with a short `description` (label, instruction); every field may be `null`; multiple: arrays; objects to 2 levels; `quote: true` becomes `{value, quote}`. Vocabularies: labels in the language of the page (de or en) as `enum`, one `$defs` entry per list; two entries with the same label get their value in brackets. A list above 250 entries is not sent, its field takes free words. If all enums together exceed 900, the longest go into the prompt as text, one line each, until it fits. A field with `max_length` says so.
- Constant part in the order rules, fields, lists; rules: only from the page, nothing invented, `null` when it is not there, keep proper names, write short text in the language of the page.
- `text.fit(text, tokens) -> str`: 3.5 characters per token; whole if it fits; else start 60 %, all headings of the rest, end 15 %, each cut at a paragraph and marked `[...]`. Boilerplate that is on more than half of the pages is not handled here.
- `answer.read(question, completion_text, page: PageText) -> Answer(fields: dict[key, {"value": raw, "quote": str | None}], problems: list[str])`: parses (also in a Markdown fence), drops unknown properties, checks quotes. `answer.repair_message(problems) -> dict` for the one repair, only when the JSON cannot be read.
- Quote rule: the quote (3 to 300 characters) occurs in the full text or the page data, ignoring case, white space, soft hyphens and kinds of quotation marks. For a licence, what `read_license` reads from the quote is the value, whatever the model says; a quote without a licence gives no licence. For the author, every word of the value occurs in the quote.
- An address from the model counts only if it occurs in the page data, the links in the text, or is the page's own.
- Engine: `Facts.answers: Mapping[str, Mapping[key, {"value", "quote", "model"}]]` (by stage); origin `llm` yields them; `Value.detail` is the model, `Value.evidence` the quote. The type of content from the first answer chooses the extension of the second stage. `engine.wanted(definition, extension, facts, manual, matchers, stage) -> bool`: whether an active field with origin `llm` is empty without it.

- [ ] **Step 1: Failing tests:** Review Focus 1 and 5; the constant part of two pages is equal byte by byte; WLO Basis and each extension of `wlo_full` stay in the limits above and give a schema that `jsonschema` accepts; words of the model are matched through `Matcher`; a field that the page fills keeps the page's value; every note in simple German.
- [ ] **Step 2: Fail, implement, full check, commit** `feat: one question per page, answers with evidence`

### Task 3: Jobs, cost and cap (after 1 and 2)

**Files:** Create `src/harvester/llm/{jobs,runner,estimate}.py`; Modify `metadata/{runner,service}.py`, `records/{models,service}.py`, `app.py`, `server.py`, `settings.py`, `internal.py`; Test `tests/llm/test_{jobs,runner,estimate}.py`.

**Interfaces (produces):**
- `jobs.JobService(database, now)`: `add_for_run(session, source, run_id, record_id)` (called in the transaction that stores a new or changed result of a source with `llm_enabled`; makes the job of this run at its first record), `recompute(source_id, by, *, cap, only: 'missing' | 'all') -> job_id`, `pause`, `resume(id, cap=None)`, `stop`, `list(source_id)`, `get(id) -> JobView`.
- `runner.LlmRunner(database, profiles, metadata_runner, now, client_factory)`: `start()`, `await stop()` (open calls are broken off, their tasks wait again), `wake()`, `healthy`. The record's own metadata are computed first (state `done`), then `wanted` decides: no empty field means `skipped` and no call. Stage `base`, then `extension` if the set has one and the type is known; with a fixed type both sets of fields go in one call.
- An answer with the same `request_hash` is used again without a call. It is stored together with tokens and cost and the record is marked due in one transaction, only if the record's content hash is still the one that was sent; the cost counts in any case.
- Pace: `calls_at_once` and `requests_per_minute` per profile over all jobs, jobs in turn. The first call of a question goes alone, so that the others find its cache. 429: `Retry-After` or 5 s doubling to 5 min for the whole profile, half as many at once, one more after 20 good ones. 5xx, timeout: 3 attempts (10 s, 60 s). `auth`, `quota`, `not_found`, `bad_request` for a whole question: the job pauses with a reason. `refused`, `cut_off`: the record fails, others go on.
- Cap: before each call, `cost + reserved` of the open calls stays below the cap; a call reserves the average of the job, or the estimate. No prices: the cap counts nothing, and the page says so.
- `estimate.for_records(source, count | None) -> Estimate(calls, tokens_input, tokens_output, cost null, is_measured)`: from the stored text lengths and the question; with 20 answers or more of the same question from these.
- Metrics on 9090: calls by result, tokens by kind, cost. Settings: none new.
- `records`: `RecordFilter.llm: 'waiting' | 'failed'`; `stale_count` stays without a call; a job over 200,000 records is made in portions.

- [ ] **Step 1: Failing tests:** Review Focus 2, 3 and 4 with the fake; 1,000 records at 8 calls of 50 ms finish in under 15 s real time while a harvest writes; a second "Neu berechnen" without a change makes no call; a changed prompt text of one field calls again only when asked; two sources share a profile fairly.
- [ ] **Step 2: Fail, implement, full check, commit** `feat: LLM jobs with cost, cap and pause`

### Task 4: Previews (worktree, parallel to Tasks 1 and 2)

**Files:** Create `src/harvester/previews/{__init__,models,service,runner}.py`, `migrations/versions/0007_previews.py`, `ui/routes_previews.py`; Modify `workers/client.py` (`POST /v1/screenshot`), `metadata/{engine,page_values}.py`, `exports/writers.py`, `sources/{models,service}.py`, `app.py`, source forms, results, record page, locales, guides; Test `tests/previews/`, contract test.

- `sources` gets `preview: 'page_or_screenshot' | 'screenshot' | 'page' | 'none'` (default `page_or_screenshot`; existing sources get `page`, so that an update takes no screenshots by itself) and `preview_public bool default 1`.
- `previews(record_id pk fk cascade, state 'waiting'|'done'|'failed', token unique, bytes null, content_hash, attempts, next_attempt, error null, at)`; files in `DATA_DIR/previews/<first 2>/<token>.webp`, written to a temporary name first. Token: 128 random bits; it stays when a new picture replaces the old one.
- Screenshot: first viewport, WebP, 800 px wide, through `Dispatcher.call` with `Needs(browser=True)`, at most 2 at once per worker, within the rate limit of the website and behind harvest pages; the options of the source (contract mode, site rules) count. No worker with a browser: the page says so once, not per record. A new one only when the page has changed.
- `GET /previews/<token>.webp`: without login if `preview_public`, else 404 for strangers; `X-Robots-Tag: noindex`, `Content-Type` fixed, `Cache-Control` private or one day; unknown token 404. Removing a record or a source removes the file; a daily sweep removes orphans.
- Metadata: a screenshot is a candidate of `image` after the page's own (or before it with `screenshot`), origin `page`, detail `screenshot`, and sets `hv:preview_origin`. The stored value is the path; exports write the full address, made of `DOMAIN` or else of the address the user has open.
- Results show small previews (own files directly; images of the page as a link with `referrerpolicy="no-referrer"` only if the CSP allows them, which it does not: then a symbol with the link). The disk use of previews is on the source page. `harvester-admin backup` stays the database alone; the guide says that missing previews are made anew with "Vorschaubilder neu erstellen".

- [ ] **Step 1: Failing tests** for each line; a full disk; a worker that answers with HTML instead of a picture (magic bytes are checked, at most 5 MB); 1,000 previews while a run goes on.
- [ ] **Step 2: Fail, implement, screenshots, full check, commit** `feat: preview images from the page or a screenshot`

### Task 5: LLM in the pages, guides, done-when (after 3 and 4)

**Files:** Modify `ui/routes_{sources,source_metadata,results,exports,queue}.py`, templates, locales, `docs/user-guide/{de,en}/{metadata,install}.md`, `llm.md` new in both, README, `docs/packages.md`, `CHANGELOG.md`; Test `tests/ui/`, `tests/test_done_when_llm.py`.

- Step 3 and tab "Metadaten": "Leere Felder mit KI füllen" with the estimate beside it ("etwa 0,60 USD für 1.000 Seiten, geschätzt"), cap (prefilled with 5 USD), profile if there are several; without a profile a link for admins and a sentence for others. The texts "KI (kommt später)" in the editor go.
- Source: the job with a bar, filled fields, tokens, cost, cap, "Anhalten", "Weiter", "Beenden", and the reason of a pause with what to do. Start page: paused jobs under "Braucht Aufmerksamkeit".
- "Neu berechnen" says how many calls it needs and what they cost, before it starts; choices: "Nur ohne KI", "Leere Felder", "Alles neu".
- Results and record: badge "KI" with the model, the quote as evidence in the page ("Beleg"), a filter for values from the LLM, "Mit KI neu lesen" for one record. Exports: origin `llm`, detail, evidence as an option.
- **Done when (with the fake):** 100 pages with all WLO Basis fields, with origins and a cost that equals the sum of the usage. A script `scripts/measure_llm.py` runs the same against a real profile and a real worker and prints time, tokens, cost and filled fields per page; it needs a key from the user and runs by hand.

- [ ] **Step 1: Failing tests**, both languages, without JavaScript, axe and overflow at 1440 and 390 px; a run with real workers as in package 4 and the fake LLM.
- [ ] **Step 2: Fail, implement, screenshots, full check, commit** `feat: LLM metadata in sources, results and exports`

## Rulings

- `known` values go into the question instead of leaving fields out of the schema: the schema and the constant part stay equal for all pages, which the cache rewards, and `null` costs a token or two.
- Answers are kept as the model gave them. The labels are matched when the values are computed, so a synonym added later repairs old answers without a call.
- The quote decides a licence, not the model's value: a licence is a legal statement, and only the page can make it.
- No batch API: half the price, but up to 24 hours and only at some endpoints. Worth a later look for updates by schedule.
