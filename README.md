# text-extraction-harvester

Deutsch: [README.de.md](README.de.md)

A web app that opens up whole websites: choose the right pages, have them read, describe them with
metadata, download the result and keep it up to date. The pages themselves are read by one or more
[text-extraction](https://github.com/janschachtschabel/text-extraction) services, which the Harvester
calls workers.

## Features

- **From a list to the texts in four steps.** Hand in a file with addresses, press "Read", and download one Markdown or
  text file per page, all in one file, a table or JSON. No AI, no metadata and no chat needed.
- **Read once or keep up to date.** An order is read once. A source is read again and again, and an order becomes one
  with a click.
- **First what you want, then the search.** Take a whole website, one area of it, single pages on a topic, or a
  list of addresses (Excel, CSV, TXT, JSON). The Harvester reads only as much as that needs. The whole web
  can be searched, too.
- **Choose in a tree.** A tick counts for everything below it. Choose all, none, or only this one part.
- **With or without a chat.** Say "Get all articles of www.example.org". An AI proposes the pages, helps to
  weed out what does not fit, and changes nothing until you confirm. The chat stays beside your work on every
  page. Every step also works by hand.
- **Metadata as you need them.** Title, description, keywords, subject, educational level, author, licence,
  preview image and more. Sets for learning materials, events, organisations and others are included. In the
  editor you change them, sort the fields into groups and edit the values of a list right at its field. Schemas of the
  schemata editor and lists from SkoHub can be taken over.
- **Every value shows its origin:** the page itself, your list, a fixed value, the AI or a person. For a
  licence and an author the AI has to quote the page.
- **Any AI with an interface like OpenAI's.** The address and the model are free, `gpt-6-luna` is the
  preset. You see the estimated cost before the start and set a limit. Without an AI everything else works.
- **Always up to date.** Read a source again by a click, daily, weekly, monthly or yearly. You see what is new, changed
  or gone. Search orders collect new pages on a subject from the whole web.
- **Data for people and programs.** A table for Excel, JSON, JSONL or a ZIP with a text or Markdown file for
  each page. Stable links always deliver the newest data.
- **All jobs in one place.** You see what runs, waits or has failed, and you pause or stop it right there.
- **Several workers.** The Harvester spreads the pages over them and retries. An admin can give a source workers of its
  own. Limits per website keep the load low; robots.txt counts unless you have an agreement with the website.
- **Easy to run.** One container, all data in one volume, users with two roles, HTTPS through Traefik, backups
  before updates, pages in English and German.

## Screenshots

**Read a list once.** Hand in addresses and download the texts.

![The page New order: on the left a field with four pasted addresses and the choice of a file, on the right the format of the texts and what you need, below them the button Read](docs/user-guide/images/en/new-order.webp)

**Say what you want.** Then only what is needed is looked for.

![The page New source: four choices from a whole website to a list of addresses; single pages on a topic is chosen, with fields for the address, the topic and what you need](docs/user-guide/images/en/new-source.webp)

**Choose the pages.** On the left the parts of the website, on the right the single pages.

![The pages of a made-up website: on the left its parts, two of them ticked, on the right the single pages, at the top the button Continue with 7 pages](docs/user-guide/images/en/tree.webp)

**Or say it in the chat.** The AI proposes, you confirm. The chat stays beside the pages.

![On the left the chat with the wish to get all recipes and a card with the button Use this selection, on the right the proposed pages as a tree with ticks and reasons](docs/user-guide/images/en/chat.webp)

**The result of a page.** Beside each value you see where it comes from.

![The metadata of a page about tomato soup: each value with its origin, such as from the page or by AI, and the link Correct](docs/user-guide/images/en/record.webp)

**All results.** Filter them, choose the columns and download them.

![The results of a made-up website: seven pages with some of their metadata, above them the filters and the button Download](docs/user-guide/images/en/results.webp)

**The jobs.** What is running, what waits and what has ended, with the buttons to pause and stop.

![The page Jobs: at the top three jobs that are running, with their progress and the buttons Pause and Stop, below them four that are over, with the button Delete](docs/user-guide/images/en/jobs.webp)

## Installation

You need two programs: the Harvester and at least one worker. Install them in any order, on the same server or
on different ones.

### With Docker

For a server or your own computer (Linux, macOS, or Windows with Docker Desktop and Git Bash):

```bash
mkdir text-extraction-harvester && cd text-extraction-harvester
curl -fsSLO https://raw.githubusercontent.com/janschachtschabel/text-extraction-harvester/main/docker-compose.yml
curl -fsSL https://raw.githubusercontent.com/janschachtschabel/text-extraction-harvester/main/.env.example -o .env
docker compose up -d --wait
```

Then open http://localhost:8090 (on a server its address instead of `localhost`) at once: the first visitor
becomes the main admin. The port, the domain and all other settings are in the file `.env`.

On a VPS at Hostinger you need no command line: "Docker Manager", "Compose from URL", and the address of this
repository. The [installation guide](docs/user-guide/en/install.md) goes through it step by step, with a domain,
HTTPS, updates and backups.

### Local, without Docker

For Linux, macOS and Windows with WSL. You need [git](https://git-scm.com) and
[uv](https://docs.astral.sh/uv/), which also brings the right Python.

```bash
git clone https://github.com/janschachtschabel/text-extraction-harvester
cd text-extraction-harvester
uv sync --no-dev
PUBLIC_HOST=127.0.0.1 PUBLIC_PORT=8090 INTERNAL_HOST=127.0.0.1 uv run --no-dev harvester
```

Then open http://localhost:8090. The data are in the folder `data`. `Ctrl+C` ends the program.

### The worker

The worker is a service of its own:
[text-extraction](https://github.com/janschachtschabel/text-extraction). Its README says how to install it. The
guide [Workers](docs/user-guide/en/workers.md) shows how to get a key there and connect it. A server for it should
have at least 8 GB of memory.

## Usage

1. **Connect a worker.** Open "Workers", press "Connect a worker" and enter its address and key.
2. **Connect an AI, if you like.** Open "AI" and enter the address, the model and your key. This is needed only for the
   chat, for suggestions which pages to read, and for filling empty fields.
3. **Say what you want to read.** For a list that is read once, press "Read a list once" on the start page. For data that stay
   up to date, press "New source" and choose: a whole website, one area, single pages on a topic, or a list of your own. Or
   write it in the chat.
4. **Choose the pages** in the tree and press "Continue with … pages".
5. **Choose the metadata,** or only the texts. The metadata come from the pages themselves, by rules for this website, or
   from the AI. For the AI you see beforehand roughly what it will cost, and you set a limit.
6. **Start reading.** "Jobs" shows the progress; there you can also pause and stop. You can close the browser meanwhile.
7. **Check and download.** Correct values where needed and create a table, JSON or ZIP.
8. **Keep it up to date.** Set a schedule at the source, or press "Update".

[The first hour](docs/user-guide/en/first-hour.md) leads you through these steps with a small website and says after
each one what you should see.

## Guides

- [All guides](docs/user-guide/en/index.md) at a glance
- [Installation](docs/user-guide/en/install.md), with all settings, updates and backups
- [The first hour](docs/user-guide/en/first-hour.md): from the empty server to a table in Excel
- [Workers](docs/user-guide/en/workers.md): install, connect and understand what their card says
- [Harvest websites](docs/user-guide/en/sources.md), from the address to the file
- [The chat](docs/user-guide/en/chat.md): say what you want, and confirm
- [Metadata](docs/user-guide/en/metadata.md): sets, lists, corrections and where a value comes from
- [Fill empty fields with AI](docs/user-guide/en/llm.md): what it costs and what it may do
- [Keep sources up to date](docs/user-guide/en/updates.md), at the press of a button or on a schedule
- [Help](docs/user-guide/en/help.md), when something does not work

## Status

All functions above are built and tested with real workers, simulated AI models and test websites. The
[check with a real AI and real websites](docs/user-guide/en/release-check.md) is still to come; version 1.0
follows after it. Until then you use the newest build. The [changes](CHANGELOG.md) say what is new.

## Development

Python 3.13, FastAPI, Jinja, htmx and SQLite. [CLAUDE.md](CLAUDE.md) has the rules and commands, the
[design](docs/superpowers/specs/2026-12-24-harvester-design.md) says how it works and why, and the
[packages](docs/packages.md) show what is tested.

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

## Licence

[Apache-2.0](LICENSE)
