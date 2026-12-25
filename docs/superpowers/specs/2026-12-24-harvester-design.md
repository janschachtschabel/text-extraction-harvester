# text-extraction-harvester: design

Status: approved by Jan 2026-12-24 00:48 (whole plan), with his additions: search orders over many
websites, a tree for choosing pages, chat help for weeding out misfits (sections 4, 7, 10). Corrected
2026-12-25 to what was built (package 8): sections 3 to 5, 8, 10, 12 and 13.
Source: Jan's brief of 2026-12-24. "Jan" marks what he asked for; everything else is a proposal.

## 1. Intent

Jan needs one simple place from which several [text-extraction](https://github.com/janschachtschabel/text-extraction)
services ("workers") open up websites: pick the right pages, read them, describe them with
metadata, keep the data, and refresh it later. It must be usable with or without a chat, show
what happens and where it fails, and run as one Docker container on a Hostinger VPS.

**Success:** a layperson enters "alle Artikel dieser Seite", checks a proposed page list, picks a
metadata set, presses start, and downloads a JSON or CSV file. Four weeks later one click brings
only what is new or changed.

**Goals (Jan)**

- Login, first visitor becomes main admin, admins create users.
- Several workers with status, load and errors; the whole queue visible.
- Output as text or Markdown, exported as JSON or CSV.
- Metadata from the page itself (hard-coded) or by an LLM with freely defined fields and
  vocabularies; the output says which of the two produced a value.
- Any OpenAI-compatible endpoint (base URL, model, key); default OpenAI `gpt-6-luna`.
- URL lists by hand, CSV, JSON; a chat that finds and proposes the right pages; review by the user.
- Preview images. Saved sources with settings and metadata set that can be crawled again,
  incrementally. Short statistics. Maximum extraction for contract partners. Rate limits.
- Results kept on the server for download. Domain and port changeable (Hostinger rules).

**Later (Jan: "später"):** collect a topic from web search and write a report with the pages
attached. The design leaves room for it (package 9).

**Non-goals:** writing into the WLO repository, Kubernetes/Helm, several harvester instances
sharing one database, fetching websites itself (workers do that), billing.

**Anti-goals:** guessed licences, values without a visible origin, an LLM bill nobody expected,
a chat that starts large runs without a click.

## 2. Approaches considered

| | A: one container, SQLite (proposed) | B: container set with PostgreSQL and Valkey | C: extend metadata-agent-harvester |
|---|---|---|---|
| Shape | FastAPI app with a dispatcher in the same process, one volume | app, dispatcher, LLM workers, database, queue | existing Next.js app |
| Gain | smallest to run and back up: one file, one container | many app instances | some screens exist |
| Cost | one instance only | five services beside the 6 GiB text-extraction stack | other stack than our services, tied to the old extraction service; Jan named a new repository |

A fits: the heavy work happens in the workers and at the LLM endpoint; the harvester only
coordinates. All database access goes through SQLAlchemy, so PostgreSQL stays possible.

## 3. Shape of the system

```
Browser ── HTTPS ──> harvester (one container)
                     ├─ web UI + API  (FastAPI, Jinja, htmx)
                     ├─ dispatcher    (asyncio, same process)
                     ├─ metadata      (rules, then LLM calls)
                     └─ /data         (SQLite WAL, previews, exports, secret key)
                          │                         │
             text-extraction workers A, B, C     OpenAI-compatible endpoint(s)
```

- Python 3.13, uv, FastAPI, SQLAlchemy 2 + Alembic, Jinja + htmx (no JavaScript build), the design
  tokens of the text-extraction playground, `openai` SDK, httpx, structlog.
  Quality: ruff, mypy strict, pytest, Playwright for UI checks. Same conventions as
  text-extraction: English code and developer docs, UI and user guide German and English.
- A page that shows something at work asks for its part again every few seconds; there is no open
  connection for it (SSE).
- Exactly one process. A restart resumes: every task and every job id at a worker is in the
  database; running worker jobs are polled on, lost ones are queued again.
- Public port 8080 in the container; internal port 9090 with `/health`, `/ready`, `/metrics`.

### Units

| Unit | Does | Depends on |
|---|---|---|
| `accounts` | users, first setup, sessions | db |
| `workers` | registry, health, capability, client for the worker API | httpx |
| `sources` | sources, discovery, page groups, review list, import | workers, db |
| `queue` | runs, tasks, distribution, rate limits, retries | workers, db |
| `records` | current record per page, change history | db |
| `metadata` | sets, fields, vocabularies, rule mapping, origins | db |
| `llm` | profiles, structured calls, chat calls, cost counter | openai |
| `previews` | page image or screenshot | workers |
| `exports` | JSON, JSONL, CSV, ZIP, stable links | records, metadata |
| `chat` | tool loop over the units above | llm |
| `ui` | pages; calls the units, holds no logic | all |

## 4. Domain model

- **User**: name, password hash, role `admin` or `user`, language, active.
- **Worker**: name, base URL, encrypted API key, on/off, most pages at once, IP group.
- **LLM profile**: name, base URL, encrypted key, model, reasoning effort, calls at once, prices
  per million tokens. One is the default for metadata, one for the chat and page selection.
- **Vocabulary**: name, open or closed, entries (label de/en, value or URI, synonyms).
- **Metadata set**: name, fields, optional extensions per content type. Every save makes a new
  version; a record remembers the version it was made with.
- **Source**: name, kind (`website`, `list` or `search`, section 7), start URL(s) or search terms,
  selection rules, extraction settings, metadata set, fixed values,
  output format, rate limit, schedule. This is Jan's "Quelle mit zugeordneten Settings".
- **Page**: a URL of a source: title, guessed type, group, first and last seen. It has no single
  state but three things side by side: a decision (take, leave or still open, made by a rule or
  a user; the reason of an LLM that doubts it lies beside it), how its last reading went, and since when
  it is gone.
- **Run** ("Vorgang"): one execution for a source: `discover`, `harvest`, `update`, `metadata`,
  with a frozen copy of the settings, counters, cost.
- **Task**: one page in a run: stage, state, worker, attempts, next attempt, error.
- **Record**: the current data of a page: text, page metadata, values with origins, preview,
  content hash, status since the last run. **Change**: old and new value per field and run.

All users see all sources, runs and records (one team). Only admins manage users, workers, LLM
profiles and contract mode; only they change or delete a source in contract mode or give it a new
list.

## 5. Login

As in text-extraction: while no account exists the start page offers to create the main admin
(open 60 minutes after a start, optional `SETUP_CODE`). Difference: name and password instead of a
pasted API key, because people log in here, not programs. Argon2 hashes, HttpOnly session cookie,
CSRF protection, a limit on failed logins. An admin creates a user and gets a one-time start
password to pass on; the user sets an own one. A user can be deactivated and then removed: the chats go
with the account, sources and results stay. A lost admin password is reset with
`harvester-admin reset-password <name>` in the container.

## 6. Workers

- Register by URL and key; "Verbindung prüfen" calls `GET /v1/info` and shows version, role,
  features (browser, OCR, transcription, search, unblock) and limits. A key without the admin role
  is accepted with the note that maximum extraction is not possible there.
- A check every 60 s and every real request feed the state: ready, busy, limited (429), faulty,
  unreachable, switched off. The page shows pages in work, waiting, finished today, pages per
  minute, average time, error rate, last error.
- **Limit of the view:** the worker API does not tell its total queue. The harvester shows its own
  share per worker (`progress` of its jobs). A small endpoint `GET /v1/queue` in text-extraction can
  add the total; that is a separate proposal for that repository, nothing here depends on it.

### Distribution and rate limits

- Pages go out as `POST /v1/batch` with at most 20 URLs, so a worker's failure loses little and
  progress is fine-grained. At most 4 open batches per worker (the service allows 5 per key; one
  stays free for discovery). Polling adapts to the key's requests per minute from `/v1/info`.
- **IP group:** workers on the same server share an address, so more of them do not lower the rate
  a website sees. The harvester sets the group from the resolved address; the admin can correct it.
- Per source: most pages per minute and per IP group, and most at once. Pages of one website are
  spread over the IP groups in turn. Runs take turns, so a large run never starves a small one.
- The workers' own per-host limits stay in force below that.
- A website's 429 or 503 pauses that website in the whole harvester: for `retry_after_seconds` when
  the worker reports it, else 60 s, doubling up to 15 minutes (the worker does not pass on a target's
  own `Retry-After`).
- Retry: only `error.retryable`, at most 3 attempts with growing pauses. A worker that is down
  gives its tasks back without using up an attempt. A bot refusal (`bot_protection`) is never tried
  from another address, in contract mode neither: spreading load is allowed, evading a refusal is
  not (rule 6 of text-extraction). The page is listed with the advice to ask the site for access.
- `robots.txt` and TDM opt-outs are respected by default. **Contract mode** per source (admins
  only, with a note on the agreement) sends `compliance: ignore`, with `unblock: true` where the route
  has it (pages and screenshots, not the site structure), and uses only workers with an admin key and
  unblock mode.

### Queue page

All waiting, running and failed tasks over all runs; filter by source, worker, state and error;
pause, resume and cancel a run; retry failed ones singly or by error type. Error codes are
translated into a sentence and a next step.

## 7. Finding and selecting pages

> **Changed on 2026-12-25:** the [design of the user interface rework](2026-12-25-ui-rework-design.md) changes this
> section (its parts 3 and 4). Where the two differ, the new one counts.

**Three kinds of source (Jan):**

| Kind | Holds | Pages come from |
|---|---|---|
| `website` (default) | one start URL | the subpages of that one domain |
| `list` | URLs by hand or from a file, any domains | the list; a new upload adds and removes |
| `search` ("Suchauftrag") | search terms, language, period, allowed and blocked domains, most new hits per run | `POST /v1/search` of the workers, any domains, repeated on a schedule |

A search order collects news or acquires material across the web. Each run merges the hits of all
terms, drops addresses it already knows (compared without tracking parameters), judges title and
snippet against the wish, and puts new ones into the review list; or it takes fitting ones over on
its own when the user switches that on, up to the limit per run. A domain that keeps giving good hits is offered as a
new `website` source. Rate limits, robots.txt and pauses always count per website, never per source,
so mixed sources need no special case. Contract mode is not offered for search orders.

For a website:

1. **Input:** a start URL; a pasted list; CSV, JSON, JSONL, TXT or XLSX with a choice of the URL
   column (other columns can fill metadata fields); a sitemap URL.
2. **Discovery** uses `POST /v1/site-structure` (`sitemap_first`, with `apis`: feeds, WordPress,
   Drupal), falling back to following links. It yields URLs, often `lastmod`, and
   a guessed type; real titles and content types only from feeds and the WordPress or Drupal API.
   The site structure cannot pass a bot protection. For such a contract site the user gives a list
   or names overview pages, whose links are read with `POST /v1/extract` (`links: true`) in unblock
   mode. A full unblock crawl would be a change in text-extraction, not a crawler here.
3. **Page groups.** URLs are grouped by address pattern (`/artikel/*`), sitemap file and content
   type of the site's API. A site with 5,000 URLs becomes some 10 to 40 groups.
4. **Selection in a tree.** The groups are shown as a tree along the address path, each node with its
   number of pages and sample titles. Ticking a node takes everything below it; a node below can be
   taken out again (three states: all, some, none). Large nodes load their pages when opened; a
   filter and "only unsure" narrow the view. A ticked node is saved as a rule, the most specific
   rule wins. Without a chat the user ticks nodes and single pages. With an LLM, one call
   judges all groups from up to 8 samples each (the title, or without one the readable words of
   the address) against the user's wish ("alle Artikel") and answers take, leave or unsure with a
   reason. For unsure groups, and for groups whose addresses say nothing (`/node/1234`), three pages
   are read first. A mixed group is judged page by page, 100 per call, answered by number.
   As a second check the metadata call later also answers "fits the wish?" for each page; misfits
   go to the review list instead of the export.
   This makes the unreliable type guess of the extraction only a hint, never the decision, and
   costs a few calls instead of one per page.
5. **Review.** The proposal is a list with reasons. The user takes it over, corrects, filters, or
   sends it back to the chat. Nothing is harvested before that.
6. **Rules stay.** The accepted groups are saved as rules of the source. An update applies them to
   new URLs; what no rule covers lands in the review list as "neu, bitte entscheiden".

## 8. Metadata

### Field definition

Name (de/en), key for the export (for example `cclom:title`), type (short text, long text, number,
yes/no, date, date and time, URL, list, vocabulary single or multiple, object with sub-fields),
required, vocabulary, instruction for the LLM, and the **order of origins** it may use.

### Origins, cheapest first

| Origin | Meaning | LLM cost |
|---|---|---|
| `import` | from the user's file | none |
| `fixed` | the same for the whole source, for example the contract licence or the publisher | none |
| `page` | from the page's own data: schema.org, LRMI, OpenGraph, meta tags, licence link | none |
| `selector` | a CSS selector the user writes for this source, tested on a sample page (the worker applies it) | none |
| `llm` | read or written by the model | per page |
| `manual` | corrected by a user; an update never overwrites it | none |

The worker's `structured` option is used with the strategies `metadata` and `selectors` only, never
`auto`, which could call the worker's own LLM. A selector that a user wrote for a source counts
directly before `page` for its field, whatever order the set has, since the user asked for it. An
LLM that proposes selectors is left out: the worker returns no original page markup to derive them
from.

Every value carries its origin, the detail as far as the worker names it (the licence source, the
page field; for the LLM the model and set version) and, where asked for, the evidence. The UI shows a badge per value; exports carry it.

### LLM calls: fast and cheap

- **One call per page** for all fields still empty, instead of one call per field as in the
  metadata agent. Answer as strict JSON schema built from the set.
- **Constant part first** (instructions, fields, vocabularies: the same for every page of a run),
  page text last, so the endpoint's prompt cache serves the constant part.
- Vocabularies are offered as labels, not URIs, and mapped to URIs here. A list above 250 entries
  (occupations: 894) is not sent: the model answers in words and the harvester matches label and
  synonyms; no safe match leaves the field empty with the raw answer as a note.
- Text is trimmed to a budget per profile (default 8,000 tokens: start, headings, end).
- Many calls in parallel per profile, slowed down on 429. `reasoning_effort` low or none.
- Unchanged pages never cause a call. After a change of set or model the source shows how many
  records still have the old version and offers "Neu berechnen" with a cost estimate; an update
  never does that silently.
- Two-step only where needed: if a set has extensions (event, organisation ...) and the source has
  no fixed content type, the first call also names the type and a second fills its fields. With a
  fixed type it stays one call.
- Endpoints without strict schemas get JSON mode, then plain JSON in the prompt; each answer is
  validated here and repaired once at most. The profile test finds out which mode works.
- No extra library: instructor was checked; it is built around Python classes, while our schemas
  are user data, and the `openai` SDK takes a JSON schema directly.
- **Cost is visible:** estimate before the start, tokens and money during and after, an optional
  cap per run that pauses it. At the list price of `gpt-6-luna` (0.10 USD input, 0.01 cached, 0.50
  output per million tokens) a page with 3,000 tokens of text, a 4,000 token constant part and 600
  tokens of answer comes to about 0.0006 USD, so roughly 0.60 USD per 1,000 pages. This is
  arithmetic, not a measurement; package 5 measures it.
- **Licences are never guessed.** Licence, licence version, image licence and author from the LLM
  need a verbatim quote that occurs in the page text; without it the field stays empty. This holds in
  every set, also in one that a user or the chat has made: a field whose key or label says licence or
  author needs the quote, whether or not its definition asks for one.

### Templates delivered

- **WLO Basis** (Jan's list): title, short title, description, keywords, subject, education level,
  content type, learning resource type, target audience, language, author, publisher, licence,
  licence version, image licence, preview image, URL, dates of publication and change.
- **WLO Basis plus extensions** from metadata-agent-10-2026, schema version 2.0.0 (Apache-2.0):
  event, organisation, learning material, education offer, person, tool, occupation, didactic
  planning, source, prompt. Keys, prompts and vocabularies are taken over by an import script, so a
  newer version can be imported again. The import replaces the prompt that assumes licence version
  4.0. Source and prompt are inactive there and missing from its list of content types, so they can
  only be chosen by hand. The content type field is filled here although the agent marks it as not
  for the LLM. Its quality and legal checks come as fields, switched off.
  Short title, image licence and preview origin do not exist there and are added here.
- **Nur Seitendaten**: only what the page says itself, no LLM.
- The templates are defaults, not rules: an admin marks one set, of whatever origin, as the one for new
  sources (at first WLO Basis) and may hide templates. No text or logic names a certain set.

Sets can be copied, edited, imported and exported as JSON. "Neu berechnen" applies a changed set
to stored texts and stored page data without fetching the pages again. Only a new selector or a
new page field that was not requested at the time needs a new fetch; the UI says so.

## 9. Preview images

Per source: the page's own image (`og:image` or main image), else a screenshot; or always a
screenshot; or none. Screenshots come from `POST /v1/screenshot` (first viewport, WebP, 800 px
wide), are stored in the volume and served at a stable, unguessable URL without login (so exports
work elsewhere, `noindex`); a source can keep them behind the login instead. The page's own image stays a link: the
harvester never fetches foreign URLs itself, and copying it is a rights question. The export names
the URL (`preview:url`) and its origin. Screenshots stand behind harvest pages: at a worker with a
request limit they get 10 % of the requests while it could read pages, else 30 %, so that the next
harvest can begin at once. Only a failure of the page costs an attempt.

## 10. Chat

> **Changed on 2026-12-25:** the [design of the user interface rework](2026-12-25-ui-rework-design.md) changes this
> section (its parts 2 and 3). Where the two differ, the new one counts.

On every source and as a start page entry. The model gets tools: list the groups of a source, read
sample pages, propose a selection, find misfits
in it, choose or draft a metadata set, set format and settings, show
status and errors, search the web (when a worker offers it), prepare a run or an update.

- The chat prepares, the user confirms: starting a run, saving a set and changing a selection
  appear as a card with a button and the cost estimate. Reading needs no confirmation.
- **Weeding out:** "da sind noch Terminseiten dabei" makes the chat look through the current
  selection, list the misfits with a reason each, and offer to take them out, singly, as a whole
  node or as a rule for later runs. The tree beside the chat shows the change at once.
- A website is looked at only once it is a source: the first card creates one and looks for its
  pages.
- Sets are named in the text ("nimm WLO Basis"). "Erstelle ein Metadatenset für Rezepte" drafts one on
  a card with all its fields; the button creates it, and it is edited after that. Lists of values are
  not drafted.
- Page content reaches the model marked as foreign data, and tools carry the user's own rights, so
  a page's text cannot start or change anything.
- The chat makes no file itself: a kind of file that the user names goes onto the card for the reading,
  and at the end of the reading a button makes it.
- Everything the chat does is also possible by hand; without an LLM profile the chat is hidden.
- Chat Completions with tool calls, because other endpoints offer that; `reasoning_effort: none`,
  which OpenAI requires there for tool calls with this model.

## 11. Updating a source

"Aktualisieren" (button, chat, or schedule daily/weekly/monthly):

1. Discover again: new URLs, URLs gone, `lastmod`.
2. Read new pages and those with a newer or missing `lastmod` (option: read all again).
3. Compare the text hash. Unchanged: only "last checked" changes, no LLM call. Changed: compute
   again with the source's current set, keep `manual` values, write a change per field.
4. A page is marked gone only when it answers 404 or 410 or is missing in two runs in a row; its
   record is kept.
5. The run ends with a report: new, changed, unchanged, gone, failed.

Exports can hold everything or only what changed since a run or a date.

## 12. Results and exports

- Record table per source: search, filter by status, origin, missing fields, vocabulary value; a
  detail view with text beside metadata, editing, history.
- Formats: JSON (with a head: source, run, set, time), JSONL, CSV (UTF-8 with BOM, separator
  semicolon or comma, lists joined with ` | `, one extra column `<field>__origin` each, formula
  characters neutralised), each with or without full text. The CSV that a person orders has only the
  address, the title, the fields and a few columns in the words of the page; origins and texts are a
  tick away, and technical names or a stable link give every column. ZIP with one Markdown or text file per
  page, `metadata.json` and the screenshots.
- Large exports are built in the background and stay on the server for 30 days.
- A stable link per source gives the newest data to other systems, with a revocable token.

Shape of a JSON record:

```json
{
  "url": "https://example.org/artikel/bruchrechnung",
  "status": "changed", "first_seen": "2027-01-04", "last_changed": "2027-02-01",
  "content_format": "markdown", "content": "# Bruchrechnung ...",
  "metadata": {"cclom:title": "Brüche addieren", "ccm:commonlicense_key": "CC_BY"},
  "origins": {
    "cclom:title": {"origin": "llm", "model": "gpt-6-luna", "set": "WLO Basis v3"},
    "ccm:commonlicense_key": {"origin": "page", "detail": "rel-license"}
  }
}
```

**Statistics:** per source and overall: pages by status, pages per day (per minute: on the card of each
worker), errors by kind, fill rate per field, share per origin, distribution by subject, level and type,
tokens and cost per run.

## 13. Screens

> **Changed on 2026-12-25:** the [design of the user interface rework](2026-12-25-ui-rework-design.md) changes this
> section (all of its parts). Where the two differ, the new one counts.

Start (running, needs attention, last results, "Neue Quelle") · Sources (list; a source with tabs
Pages, Settings, Results, Runs, Chat) · Queue · Metadata sets and vocabularies ·
Admin (workers, LLM, users). Files and stable links are on the tab "Results" of their source.
"Neue Quelle" is a guided path in four steps: address or file, pages, metadata and format, check and
start.

```
Neue Quelle   1 Adresse ─ 2 Seiten ─ 3 Metadaten ─ 4 Start
┌ Gefunden: 4.812 Seiten in 14 Gruppen ───────────────────────┐
│ [x] /artikel/*      2.310  "Brüche addieren", "Der Satz ..."│
│ [ ] /autor/*          118  Vorschlag: weglassen (Personen)  │
│ [?] /thema/*           96  unsicher: 3 Seiten ansehen       │
└ 2.310 gewählt · ca. 1,40 USD · ca. 50 min bei 3 Workern ────┘
```

## 14. Security

- Keys for workers and LLM are encrypted with a key created on first start in the volume, never
  shown again, never logged. Only admins enter URLs that the server calls.
- Rendered Markdown and all foreign text are escaped; strict CSP; foreign images without referrer.
- Uploads: size and row limits, no formulas evaluated.
- No AGPL or GPL dependencies.

## 15. Deployment

One image `ghcr.io/janschachtschabel/text-extraction-harvester`, root `docker-compose.yml` by the
Hostinger rules: starts without any variable, no build, no bind mounts, no external network,
Traefik labels. `.env.example` offers `DOMAIN` (bare host name), `HARVESTER_PORT` (default 8090, so
it can sit beside text-extraction on 8080) and `HARVESTER_VERSION`. A worker on the same VPS is
reached through its domain. The container creates its own secrets, so no init service is needed.
Backup: `harvester-admin backup` writes one consistent file.

## 16. Testing

- A fake worker (the routes and answers of the text-extraction API, with errors on demand) and a
  fake LLM endpoint drive the whole flow in CI without a network.
- A contract test compares the client against a stored copy of the worker's `openapi.json`.
- Before each release: a live run with a real worker and `gpt-6-luna` on three sites, with measured
  time and cost, and a UI check at 1440 and 390 px in both languages.

## 17. Packages

One branch and one pull request each; usable versions after 3, 5, 7 and 8.

| # | Package | Done when |
|---|---|---|
| 1 | Base: repository, CI, image, Hostinger compose, login, users, app frame | a fresh deploy without variables lets the first visitor create the admin and a second user |
| 2 | Workers and queue: registry, status, distribution, rate limits, retries, queue page | 500 URLs over 3 fake workers finish although one dies; limits per IP group hold |
| 3 | Sources and results: websites, lists, files, discovery, selection tree, review, records, JSON/CSV/ZIP export | **v0.1:** a site goes from address to a downloaded file by hand |
| 4 | Metadata sets: editor, vocabularies, WLO templates, page data, fixed values, selectors, origins | the WLO Basis set fills what a page declares, with origins, without an LLM |
| 5 | LLM metadata: profiles, one-call extraction, evidence, cost, previews | **v0.2:** 100 real pages with all WLO Basis fields; time and cost measured |
| 6 | Updates: incremental runs, schedule, search orders, history, statistics, stable links | a changed test site yields exactly the new, changed and gone pages; a daily search order adds only new hits |
| 7 | Chat, LLM selection (sites and search hits), weeding out | **v0.3:** "erschließe alle Artikel" on three real sites leads to a correct proposal |
| 8 | Audit, user guide de/en, release | **v1.0** |
| 9 | Later: topic research by web search with a report and attached pages | separate design |

## 18. Left to the builder

Table layout, module names inside a unit, exact polling intervals, wording and small layout
choices, the choice of helper libraries within the licence rule.
