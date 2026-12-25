# text-extraction-harvester

Deutsch: [README.de.md](README.de.md)

A web app that opens up whole websites with the help of
[text-extraction](https://github.com/janschachtschabel/text-extraction): pick the right pages, read
them, describe them with metadata, keep the data and refresh it later. One container, all data in
one volume, pages in German and English.

## Status

Complete, and tested with simulated models and test websites. The
[check](docs/user-guide/en/release-check.md) with a real model and real websites is still to come; version
1.0 follows after it. You enter the address of a website or a list, or have the web
searched for a subject, and choose the pages, or say in a chat which ones you want. They are read
and described with metadata, by AI if you like, and you download the result as a table, JSON or ZIP.
On a schedule the Harvester catches up with what is new, changed or gone, and other programs fetch
the newest data at a stable link. The [packages](docs/packages.md) show what is tested so far and
what comes next.

## Start

You need Docker with Compose. In a checkout of this repository:

```bash
docker compose up -d --wait
```

Then open http://localhost:8090 at once: the first visitor becomes the main admin.

For a server, HTTPS, updates and backups see the
[installation guide](docs/user-guide/en/install.md). It also covers Hostinger, step by step.

To read pages you need a running
[text-extraction](https://github.com/janschachtschabel/text-extraction) service. The guide
[Workers](docs/user-guide/en/workers.md) shows how to install and connect it.

## More

- [All guides](docs/user-guide/en/index.md) at a glance
- [The first hour](docs/user-guide/en/first-hour.md): from the empty server to a table in Excel
- [Harvest websites](docs/user-guide/en/sources.md), from the address to the file
- [Say what you want in the chat](docs/user-guide/en/chat.md): an AI suggests, you confirm
- [Keep sources up to date](docs/user-guide/en/updates.md), at the press of a button or on a schedule
- [Metadata](docs/user-guide/en/metadata.md): sets, lists, corrections and where a value comes from
- [Fill empty fields with AI](docs/user-guide/en/llm.md): what it costs and what it may do
- [Workers](docs/user-guide/en/workers.md): install, connect and understand what their card says
- [Help](docs/user-guide/en/help.md), when something does not work
- [Installation guide](docs/user-guide/en/install.md), with all settings
- [Changes](CHANGELOG.md)
- [Packages](docs/packages.md) and [design](docs/superpowers/specs/2026-12-24-harvester-design.md)
- [Working on the code](CLAUDE.md)
- License: [Apache-2.0](LICENSE)
