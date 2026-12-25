# Packages

The packages of the [design](superpowers/specs/2026-12-24-harvester-design.md), section 17. One branch
and one pull request each; usable versions after 3, 5, 7 and 8.

| # | Package | Done when | Status |
|---|---|---|---|
| 1 | Base: repository, CI, image, Hostinger compose, login, users, app frame | a fresh deploy without variables lets the first visitor create the admin and a second user | done |
| 2 | Workers and queue: registry, status, distribution, rate limits, retries, queue page | 500 URLs over 3 fake workers finish although one dies; limits per IP group hold | done |
| 3 | Sources and results: websites, lists, files, discovery, selection tree, review, records, JSON/CSV/ZIP export | **v0.1:** a site goes from address to a downloaded file by hand | done |
| 4 | Metadata sets: editor, vocabularies, WLO templates, page data, fixed values, selectors, origins | the WLO Basis set fills what a page declares, with origins, without an LLM | done |
| 5 | LLM metadata: profiles, one-call extraction, evidence, cost, previews | **v0.2:** 100 real pages with all WLO Basis fields; time and cost measured | built and tested with 100 pages and a fake endpoint; open: the same with 100 real pages and a real key, whose time, cost and filled fields per page the page of the run shows |
| 6 | Updates: incremental runs, schedule, search orders, history, statistics, stable links | a changed test site yields exactly the new, changed and gone pages; a daily search order adds only new hits | built and reviewed, tested against fake workers and a fake endpoint; never run: a search order with a real search engine, and a schedule with a real model |
| 7 | Chat, LLM selection (sites and search hits), weeding out | **v0.3:** "erschließe alle Artikel" on three real sites leads to a correct proposal | built and reviewed, tested with three test sites of 300 pages and a scripted model; open: a real model and three real sites |
| 8 | Audit, user guide de/en, release | **v1.0** | built and reviewed, tested with simulated models and test websites; open: the [check](user-guide/en/release-check.md) with a real model and real websites, then the tag v1.0.0 |
| 8a | Rework of the user interface after the first real use ([design](superpowers/specs/2026-12-25-ui-rework-design.md)): one wide frame, the goal before the search, one tree, all jobs in one place, workers per source, an editor for sets, the chat beside the work | a lay user gets from a wish to a file without leaving the chat, and by hand | built, tested with simulated models and test websites; open: the check of package 8 with it |
| 9 | Later: topic research by web search with a report and attached pages | separate design | later |
