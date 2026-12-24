# Changelog

All notable changes to this project are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project follows
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). A release is the Git tag `vX.Y.Z` on
`main`, with the same version in `pyproject.toml` and as the image tag.

## [Unreleased]

### Added

- First setup: the first visitor creates the main admin, within an hour after a start.
  `SETUP_CODE` protects this page with a code.
- Login, a password and a language of your own, in German and English.
- Admins add users, change their role, deactivate them and give out new start passwords.
- One container for Docker Compose and Hostinger's Docker Manager that starts without any setting,
  and an [installation guide](docs/user-guide/en/install.md) in English and German.
- `harvester-admin backup` writes a backup; `harvester-admin reset-password` helps a locked-out
  admin.
