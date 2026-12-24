# Changelog

All notable changes to this project are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project follows
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). A release is the Git tag `vX.Y.Z` on
`main`, with the same version in `pyproject.toml` and as the image tag.

## [Unreleased]

## [0.1.0] - not released yet

The first usable version: from the address of a website to a downloaded file.

### Added

- Enter the address of a website, and the harvester finds its pages. Or paste addresses, or upload
  them as Excel, CSV, TXT or JSON.
- Choose pages by ticks in a tree of the website. A tick also counts for pages that are found later;
  pages in new parts wait for a decision.
- Start the reading with a format and a pace, and see first how long it takes at least. Only admins
  set the full extraction that needs an agreement with the owners, and change such a source.
- Look at what was read, page by page, and download it as CSV for Excel, JSON, JSONL or ZIP.
- A [guide](docs/user-guide/en/sources.md) from the address to the file, in English and German.
- First setup: the first visitor creates the main admin, within an hour after a start.
  `SETUP_CODE` protects this page with a code.
- Login, a password and a language of your own, in German and English.
- Admins add users, change their role, deactivate them and give out new start passwords.
- One container for Docker Compose and Hostinger's Docker Manager that starts without any setting,
  and an [installation guide](docs/user-guide/en/install.md) in English and German.
- Limits on failed logins; a flood of logins does not keep others from using the harvester.
- `DOMAIN` is checked at the start: anything but a bare host name is refused with an explanation.
- `harvester-admin backup` writes the database and the secret key into one file, and
  `harvester-admin restore` puts it back; `harvester-admin reset-password` helps a locked-out admin.
- Keys for other services are stored encrypted, with a secret key that the first start creates.
- `harvester-admin forget-worker-keys` lets the harvester start again after the secret key is lost.
- A queue spreads the pages of all runs over the workers: fairly between runs and websites, within
  a limit per website and server address, with retries, pauses for websites that ask for one, and
  without losing a page when a worker or the harvester stops.
- Admins connect workers on a page of their own: the form checks the connection first, and cards show
  how each worker does.
- The queue page shows all runs and pages, says in plain words what went wrong and what to do, and
  lets everybody pause, resume, cancel and retry. Both pages keep themselves up to date.
- A run that waits says which website asked for a break and when it goes on.
- A worker that answers but returns only unreadable results is marked as not working and tried
  again with a single page every 5 minutes.
- "Check now" shows its result, also for a worker that is switched off.
- A second harvester on the same data does not start.
- Files to download stay for `EXPORT_DAYS` (30). The compose files have this new setting.

### Security

- The stored key of a worker goes only to its stored address: to check or save another address, an
  admin enters the key again.
- A worker key that was typed into the form is forgotten once the worker is saved or the admin logs
  out.
