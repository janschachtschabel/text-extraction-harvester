# CLAUDE.md

Guidance for Claude (and humans) working in this repository.

## What this is

A web app that opens up websites through one or more
[text-extraction](https://github.com/janschachtschabel/text-extraction) services ("workers"):
pick the right pages, read them, describe them with metadata, keep the data, refresh it later.
One container, SQLite in one volume, a user interface in German and English.

- Design: [docs/superpowers/specs/2026-12-24-harvester-design.md](docs/superpowers/specs/2026-12-24-harvester-design.md);
  its section 17 lists the packages and when each is done.
- Plans: `docs/superpowers/plans/`; status of the packages: [docs/packages.md](docs/packages.md)

## Rules

1. **Language:** English code, comments, commits and developer docs. Every UI text comes from
   `src/harvester/ui/locales/en.json` and `de.json`, with identical keys and placeholders. German
   addresses the reader with "du". `README.md` and `docs/user-guide/en/` have German partners with
   the same structure (tested).
2. **Dependencies:** Python `>=3.13,<3.14`, uv `>=0.11` (0.13 in CI and the
   image; no upper bound, or Dependabot stops). No dependency younger than 14 days
   (`exclude-newer`). No AGPL or GPL dependency; `scripts/check_licenses.py` proves it.
3. **Two ports:** public 8080; internal 9090 with `/health`, `/ready` and `/metrics`, which never
   appear on the public port.
4. **Settings:** every setting is an env var with a documented default (`settings.py`); the
   service starts without any. The default is also in both install guides (tested).
5. **Logs:** JSON on stdout. Passwords, session tokens, keys and `SETUP_CODE` never appear in a
   log line.
6. **Database:** exactly one process. All access goes through `Database.read()` and
   `Database.write()`; routes that use it are plain `def`. A schema change is a new migration in
   `src/harvester/migrations/versions/`, equal to the models (tested). The dispatcher of the
   queue (`src/harvester/queue/`) runs in the same process and calls the database in one thread of
   its own; keep write transactions short, and parse and compute outside them.
7. **CSP:** `default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:;
   connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'`. No inline
   script or style. Every main action works without JavaScript.
8. **Deployment:** works at `http://<ip>:8090` and at `https://<domain>` behind Traefik.
   The root `docker-compose.yml` follows the rules of Hostinger's Docker Manager
   (`tests/test_compose_files.py`) and stays in step with `docker-compose.build.yml`.
9. **GitHub Actions** are pinned to a commit SHA, the same ones as in text-extraction.
10. **text-extraction** is the model for style and conventions: adapt its code, never import it.

## Workflow

- Superpowers skills: a plan per package (`writing-plans`), `subagent-driven-development` with
  `test-driven-development`, `requesting-code-review`, `verification-before-completion`.
- One branch and one pull request per package.
- Models: Opus 5.6 and Sonnet 5.6, never Fable.

## Commands

```bash
uv sync                      # install dependencies into .venv
uv run harvester             # run the service; data in ./data
uv run pytest                # run the tests, without those that need a browser, on all cores
uv run pytest -n 0 <file>    # in one process: quicker for a few tests, and with a debugger. A test
                             # that measures time gets `@pytest.mark.xdist_group("measured")`
uv run pytest -m browser     # run these; HARVESTER_CHROMIUM=<path> uses another Chromium than
                             # Playwright's, HARVESTER_SCREENSHOTS=<dir> keeps pictures
uv run ruff check .          # lint
uv run ruff format .         # format
uv run mypy                  # type-check (strict)
uv run python scripts/check_licenses.py --lock uv.lock  # licence gate
LLM_KEY=... uv run python scripts/evaluate_selection.py --base-url <url> --model <name>
                             # how well a real model chooses pages; with --chat, how well it
                             # understands users. Costs money, so it is no part of CI
uv run pre-commit install    # install the git hooks
docker compose -f docker-compose.build.yml up -d --wait --build  # build and run the image
tests/image/check_image.sh text-extraction-harvester:dev         # check it as a new server runs it
```
