# Package 4: Metadata Sets Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Users define which metadata a source gets, with own fields and vocabularies or ready templates; every value says where it came from. No LLM yet.

**Architecture:** A set is one JSON definition with versions. A pure engine turns the stored data of a record (page data, imported columns, selector values, fixed values) into values with origins. A runner in the server process computes records that are due, outside of write transactions; package 5 adds the LLM stage to the same runner.

**Tech Stack:** as before, and `google-re2` (BSD-3) for the patterns of users: Python's `re` can stop the whole process.

**Spec:** `docs/superpowers/specs/2026-12-24-harvester-design.md` sections 4, 8, 12, 13. **Model of fields and vocabularies:** `/home/claude/metadata-agent-10-2026` at `afb0d1c`, `src/schemata/default/v2.0.0/` (Apache-2.0; name it in `NOTICE`).

## Global Constraints

- `CLAUDE.md` and the "Global Constraints" of the earlier plans stay in force. Migration 0004 counts as released: the new tables come in 0005.
- Origins: `import`, `fixed`, `page`, `selector`, `llm`, `manual`. `manual` always wins and is never overwritten. The order of the others is the field's own; the default is that of the design. `llm` can be chosen in a field already, but does nothing before package 5; the UI says so.
- Licences are never guessed: `CC-BY-SA` without a version leaves the version empty.
- Bounds: 200 fields for one record (those of the set and of one extension) and 1,000 in a set with all extensions and sub-fields, 5,000 entries per vocabulary, set file 5 MB, sub-fields at most 2 levels deep, instruction 4,000 characters.
- Set and vocabulary editing is open to all users; contract sources still change only through admins.
- A changed set never recomputes by itself. The source shows how many records are out of date and offers "Neu berechnen".

## Review Focus

1. A set is edited while a run writes records: every record says which version it was made with; none mixes two. (Task 2)
2. A field is removed or its type changed, although manual values exist: the manual value is kept, and shown again when the field comes back; a value that no longer fits the type is not exported silently. (Task 2)
3. A page declares "Mathe", "mathematik ", an http or an https URI of the vocabulary, or something unknown: matched, or left empty with the raw text as a note. (Task 1)
4. A set file from elsewhere: unknown types, missing vocabularies, cycles, 100,000 entries, a key twice: a sentence, never half an import. (Task 1)
5. The names of two fields in a CSV, `a` and `a__origin`, or an imported column of the same name, do not collide. (Task 2)

---

### Task 1: Definitions, vocabularies, templates

**First, own commit** `fix: pasted addresses with a semicolon stay whole`: `sources/files.py` `read_pasted` treats `;` as a separator only if at least one line is no address as a whole. And `SourceService.update` respects `changing_sources` (an admin switches contract mode on while an upload is still stored).

**Files:** Create `src/harvester/metadata/{__init__,models,definition,vocabulary,values,service,errors}.py`, `src/harvester/metadata/templates/*.json`, `scripts/import_wlo_schema.py`, `migrations/versions/0005_metadata.py`; Modify `sources/{models,service}.py`, `app.py`, `NOTICE`; Test `tests/metadata/`.

**Interfaces (produces):**
- Tables in 0005:
  - `vocabularies(id, key unique, name JSON {de,en}, closed bool, builtin bool, entries JSON, fingerprint, updated_at)`; an entry is `{value, label: {de, en}, synonyms: [...]}`.
  - `metadata_sets(id, name unique, description, builtin_key null unique, version, definition JSON, created_by fk null, created_at, updated_at)`; `metadata_set_versions(set_id fk cascade, version, definition JSON, created_at)`.
  - `record_metadata(record_id pk fk cascade, state 'due'|'done', set_id fk null, set_version, fingerprint, "values" JSON, notes JSON, computed_at null)`; `manual_values(record_id fk cascade, key, value JSON, by fk null, at, pk (record_id, key))`.
  - `sources` gets `metadata_set_id` (fk, null: the template "Nur Seitendaten"), `extension` null, `fixed_values JSON`, `import_map JSON {column: key}`, `selectors JSON {key: {css, attr, all}}`; `records` gets `selected_values JSON`.
- `definition.FieldDef(key, label, type, multiple, required, group, active, vocabulary, instruction, origins, page_sources, quote, pattern, max_length, fields)`; `type`: `text | long_text | number | integer | boolean | date | datetime | time | url | vocabulary | object`. `quote`: package 5 accepts an LLM value only with a verbatim quote. `Extension(key, label, type_value, by_llm, fields)`, `SetDefinition(groups, fields, extensions, type_field)`; `SetDefinition.fields_for(extension) -> list[FieldDef]`. pydantic, frozen, `extra="forbid"`; every problem becomes `DefinitionError(problems: list[Problem(path, code)])`.
- `vocabulary.Matcher(vocabulary).match(raw: str) -> Entry | None`: value or URI (http and https are the same, trailing slash ignored), label in both languages, synonyms; case, surrounding space, soft hyphen and dash variants ignored; two entries with the same label: no match unless the value decides. No fuzzy guess.
- `values.normalize(field, raw, matchers) -> Normalized(value, note)`: per type; dates `2024-03-01`, `01.03.2024`, `2024-03-01T10:00:00+01:00`, a year or a month only stays as given for text and is refused for `date`; numbers with a decimal comma; booleans de/en; URLs http(s) only; lists are split only at `|` and line breaks, and at `,` and `;` for imported columns when the field is multiple.
- `service.MetadataService(database, now)`: sets: `list_sets`, `get_set`, `create(definition, name, description, by)`, `save(id, definition, name, description, *, expected_edits)` (`SetChangedError` when someone else saved; `edits` rises with every save, renames too), `copy(id, name, by)`, `remove(id)` (not while a source uses it), `export_file(id) -> bytes` (definition with its vocabularies), `import_file(content, by) -> int`; the same for vocabularies (CSV or JSON of entries as well). Builtin ones are read-only. `sync_builtin()` at every start brings them to the state of the package and keeps their ids.
- Templates: `page_data` "Nur Seitendaten", `wlo_base` "WLO Basis", `wlo_full` "WLO Basis mit Erweiterungen"; built by the script from the schema files into JSON that is checked in (a test runs the script's transformation on small copies of the schemas; the output is reproducible).

**Rules for the templates:**
- `wlo_base` in this order: `cclom:title`, `hv:short_title` (at most 40 characters), `cclom:general_description`, `cclom:general_keyword`, `ccm:taxonid`, `ccm:educationalcontext`, `ccm:oeh_extendedType`, `ccm:oeh_lrt`, `ccm:educationalintendedenduserrole`, `cclom:general_language`, `cm:author`, `ccm:oeh_publisher_combined`, `ccm:commonlicense_key`, `ccm:commonlicense_cc_version`, `ccm:custom_license`, `hv:image_license`, `preview:url`, `hv:preview_origin`, `ccm:wwwurl`, `schema:datePublished`, `schema:dateModified`. Labels, instructions and vocabularies come from the schema; texts for the `hv:` fields and for `schema:dateModified` are ours, in both languages.
- `wlo_full` = `wlo_base`, the quality and legal fields and the AI provenance of `core.json` as inactive fields, and one extension per type of `ccm:oeh_extendedType`, plus `source` and `prompt` with `by_llm: false`. A field that the base already has is left out of the extension.
- Object fields: the variants of `items` or of the field become one list of sub-fields; with more than one variant an `@type` sub-field with a vocabulary of the variants comes first.
- The instruction for the licence version is replaced: no version visible, no value. Phrases that ask for URIs or JSON are cut from instructions, since the harvester sends labels and a schema.
- `quote: true` for licence, licence version, custom licence, image licence and author.
- `page_sources`: title, description, keywords, language, authors, publisher (`site_name`), licence, dates, image, address, and the LRMI properties for education level, resource type and audience.

- [ ] **Step 1: Failing tests** for every rule; Review Focus 3 and 4; templates load, every vocabulary named exists, no instruction contains "4.0 als Standard" or "URI"; export then import of `wlo_full` gives an equal definition; migration from 0004 with data.
- [ ] **Step 2: Fail, implement, full check, commit** `feat: metadata sets, vocabularies and WLO templates`

### Task 2: Engine, runner, records and exports (worktree, parallel to Task 3)

**Files:** Create `src/harvester/metadata/{engine,runner,page_values}.py`; Modify `records/{service,models}.py`, `exports/{service,writers}.py`, `sources/service.py` (options with selectors), `app.py`, `server.py`; Test `tests/metadata/test_{engine,runner}.py`, `tests/exports/`, `tests/records/`.

**Interfaces (produces):**
- `engine.compute(definition, extension, facts: Facts, manual, matchers) -> Computed(values: dict[key, Value], notes: dict[key, str])`; `Value(value, label, origin, detail)`; pure. `Facts(url, final_url, page_data, imported, selected, fixed)`.
- `page_values.read(source_name, facts) -> tuple[raw, detail] | None`: the names of `page_sources`. Licence: id to WLO key and version (`CC-BY-SA-4.0` to `CC_BY_SA` and `4.0`, `CC0-1.0` to `CC_0` and `1.0`), any other licence as `ccm:custom_license`; a licence with low confidence is a note, not a value.
- `runner.MetadataRunner(database, metadata, now)`: `start()`, `stop()`, `wake()`, `recompute(source_id) -> int`. It takes due records in portions, computes without a transaction, and stores only if the record and the set are still those it read; else the record stays due.
- `records.service`: `store_result` marks the metadata as due when the record is new or changed or its page data or selected values differ; `RecordFilter` gets `missing: key`, `origin`, `field_value: (key, value)`; `RecordView.metadata`; `RecordService.set_manual(record_id, key, raw, by)`, `clear_manual(record_id, key)`; `stale_count(source_id)`.
- Reading: selector rules of a source go out with the run's options (names `f1`, `f2`, ... for the keys) and come back into `records.selected_values`.
- Exports: JSON as in section 12 of the design (`metadata`, `origins`, plus `labels` for vocabulary values; `page` stays); CSV columns `<key>` and `<key>__origin`; options `vocabulary: 'labels' | 'values'` (default labels in CSV) and `origins: bool`; objects in a cell as JSON.

- [ ] **Step 1: Failing tests:** each origin and order; Review Focus 1, 2 and 5; 50,000 records recomputed in under 2 minutes here while a run writes, `/ready` stays 200; a crash in the middle; the filters at 50,000 records under 1 s; **done when:** a page with schema.org, LRMI, a licence link and og:image fills title, description, keywords, level, resource type, author, publisher, licence, version, image and dates of WLO Basis with the right origins, without an LLM.
- [ ] **Step 2: Fail, implement, full check, commit** `feat: metadata values with origins`

### Task 3: Editor for sets and vocabularies (worktree, parallel to Task 2)

**Files:** Create `ui/routes_{sets,vocabularies}.py`, templates; Modify locales, `ui.css`, `ui.js`; Test `tests/ui/test_{sets,vocabularies}.py`, `test_browser.py`.

- Main navigation "Metadaten". List of sets: templates and own ones, what they hold in one line, which sources use them, buttons "Kopieren und anpassen", "Neu", "Importieren".
- A set: its fields as a list by group with type, required, origins as small marks; switch a field on or off, move, change, remove, add; extensions as sections that open. One form per field: name in German and English, kind of value in plain words ("Kurzer Text", "Auswahl aus einer Liste"), several values, required, list, instruction ("Was soll hier stehen?"), origins in their order, page data to use; rarely needed things (key, pattern, longest text, quote) under "Weitere Einstellungen". The key is made from the name when left empty.
- Vocabulary: entries as a table with search and paging, add, change, remove, paste or upload (CSV, JSON), open or closed list.
- Every change is a new version at once; someone else's change in between is not overwritten but shown.

- [ ] **Step 1: Failing tests:** each action in both languages and without JavaScript; a foreign set file; axe and overflow at 1440 and 390 px.
- [ ] **Step 2: Fail, implement, screenshots, full check, commit** `feat: editor for metadata sets and vocabularies`

### Task 4: Metadata in the source, results and guides

**Files:** Modify `ui/routes_{sources,results,exports}.py`, templates, locales, guides (`metadata.md` new in both languages), README, `docs/packages.md`, `CHANGELOG.md`; Test `tests/ui/`, `tests/test_done_when_metadata.py`.

- Guided path: 1 Adresse, 2 Seiten, 3 Metadaten, 4 Start. Step 3: choose a set (cards with what it holds; "Nur Seitendaten" is preselected), content type for sets with extensions, "Gleich für alle Seiten" (fixed values, a form by type), columns of the file to fields, selectors under "Für Fortgeschrittene" with "An einer Seite testen" (`Dispatcher.call` with `extract`). The same as a tab "Metadaten" of the source.
- Results: up to four fields of the set as columns, chosen by the user; filters for missing fields, origin and vocabulary value; the record page shows every field with its value, a badge for the origin with its detail in words, notes ("Auf der Seite stand 'Mathe LK', das kennt die Liste nicht"), and lets the user correct or reset a value.
- "n Ergebnisse sind mit einer älteren Fassung berechnet" with "Neu berechnen"; a new selector says that the pages must be read again.
- Export form: which text for vocabulary values, with or without origins.

- [ ] **Step 1: Failing tests**, the done-when through the pages; a real-service run as in package 3 (`.superpowers/sdd/real-worker/`) with a selector and WLO Basis.
- [ ] **Step 2: Fail, implement, screenshots, full check, commit** `feat: metadata for sources, results and exports`

## Rulings

- Values of a record are one JSON document, not one row per value: 200,000 records with 30 fields stay small, and filters are fast enough.
- New keys that the WLO schema does not have use the prefix `hv:`, so nobody takes them for fields of the repository.
- Keywords are not used to guess the subject: "Sport" as a keyword of a news page is no school subject.
