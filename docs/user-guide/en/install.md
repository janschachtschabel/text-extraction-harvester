# Install the harvester

Deutsch: [Installation](../de/install.md)

This guide takes you from an empty server to your first login. You need no programming skills. It
takes about ten minutes.

## Before you start

- A server with Docker, for example a VPS at Hostinger with the "Docker Manager". The other way,
  with a command line, is [further down](#install-on-another-server).
- If you like, a domain. Without one you can use the name of your VPS, for example
  `srv123456.hstgr.cloud`.

**The first visitor becomes the main admin.** After the installation the harvester has no account
yet. Whoever opens the page first creates the main admin and is in charge from then on. So open the
page right after the installation, or set a `SETUP_CODE` that only you know (step 2).

## Install on Hostinger

### 1. Deploy

1. Open your VPS at Hostinger, then "Docker Manager", "Compose" and "Compose from URL".
2. Enter this address as the URL: `https://github.com/janschachtschabel/text-extraction-harvester`
3. Keep the suggested name `text-extraction-harvester` and deploy.

The harvester starts without any further input. After a minute or two you reach it at
`http://<IP address of your VPS>:8090`.

### 2. Set your domain

With a domain the connection is encrypted (HTTPS). Without one, passwords travel over the internet
unprotected, so do this step before you create your account.

1. If you use a domain of your own: create an A record at your domain provider that points to the
   IP address of your VPS. The VPS name `srv….hstgr.cloud` needs nothing.
2. Edit the project in the Docker Manager. In the environment variables (`.env`), enter your
   domain at `DOMAIN`, without `https://` and without a slash, for example `srv123456.hstgr.cloud`.
3. If you like, enter a code of your choice at `SETUP_CODE`, made of letters and digits. The first
   page then asks for it, and nobody else can take the main admin away from you.
4. Deploy again.

The certificate for HTTPS arrives by itself. That can take a minute.

### 3. Create the main admin

1. Open `https://<your domain>` now. You see "Welcome!".
2. Enter a name and your password twice. If you have set a `SETUP_CODE`, enter it at "Setup code".
3. Press "Create account". You are logged in.

![The first page: under Welcome! there are fields for the name and twice the password, and the button Create account](../images/en/first-account.webp)

You should see the page "Start" now, with your name at the top.

This page is open for 60 minutes after each start. If the time is over, restart the project in the
Docker Manager.

If you see "Log in" instead of "Welcome!" although you have not created an account, somebody else
was faster. Then delete the project together with its data (the volume), deploy it again and set a
`SETUP_CODE` this time.

### 4. Add more users

1. Open "Users" and enter a name under "Add a user". Choose the role: an admin can manage users.
2. Press "Add user". You see a start password. It is shown only now, so copy it.
3. Pass it on. At the first login it is replaced by a password of the user's own.

Who leaves is first deactivated there. After that you can also delete the account: the chats go with
it, and sources, schedules and results stay. So do the
[stable links](sources.md#stable-links-for-other-programs), which need no login: switch off those that
this person knows, and create new ones.

The harvester remembers for 90 days from which IP addresses somebody has logged in. This way failed
attempts of strangers cannot lock out anybody who has logged in from there before.

### 5. What comes next

To read pages, the harvester needs at least one worker. That is the service
[text-extraction](https://github.com/janschachtschabel/text-extraction), which opens the pages. How you
install and connect it is in [Workers](workers.md).

Best go on with [The first hour](first-hour.md). It takes you step by step to a table in Excel, the worker
included. All other guides are in the [overview](index.md).

### 6. Close the port

Do this step as soon as your domain works. Port 8090 is a second way in from the internet, without
encryption. The harvester stops an address that guesses too many passwords, but at this port Docker can
hide the real address. Then a stranger can pretend to be another computer each time and go on guessing. Set
`HARVESTER_PORT` to `127.0.0.1:8090` in the `.env` and deploy again. Then only `https://<your domain>` is
left.

## Install on another server

You need Docker with Compose. Get the two files and start:

```bash
mkdir text-extraction-harvester && cd text-extraction-harvester
curl -fsSLO https://raw.githubusercontent.com/janschachtschabel/text-extraction-harvester/main/docker-compose.yml
curl -fsSL https://raw.githubusercontent.com/janschachtschabel/text-extraction-harvester/main/.env.example -o .env
docker compose up -d --wait
```

Then open `http://<server>:8090` and create the main admin as in step 3. On your own computer that
is `http://localhost:8090`.

For HTTPS the file brings settings for the proxy Traefik. If you use another proxy, let it send
your domain to port 8090. It has to pass on the headers `Host`, `X-Forwarded-For` and
`X-Forwarded-Proto`.

Once your domain works, close port 8090 to the outside, as in [step 6](#6-close-the-port). A proxy that
runs on the same server, and not in a container, still reaches it. If yours runs on another server, let the
firewall of your provider admit only that one.
Without this, strangers can guess passwords there more often than the harvester means to allow.

## Run it on your own computer without Docker

This is for trying it out and for working on the code. It works on Linux, macOS and in WSL on Windows. You
need [git](https://git-scm.com) and [uv](https://docs.astral.sh/uv/), which also brings the right Python.

```bash
git clone https://github.com/janschachtschabel/text-extraction-harvester
cd text-extraction-harvester
uv sync --no-dev
PUBLIC_HOST=127.0.0.1 PUBLIC_PORT=8090 INTERNAL_HOST=127.0.0.1 uv run --no-dev harvester
```

Then open `http://localhost:8090` and create the main admin as in step 3. Only this computer reaches the
harvester. All data are in the folder `data`. `Ctrl+C` ends it, and the last of the four commands starts it again.
Settings go before the command, like the ports here; a file `.env` is not read.

To update, end it, run these commands in its folder and start it again:

```bash
git pull
uv sync --no-dev
```

## Settings

You can leave everything as it is. To change a setting, enter it in the `.env` as `NAME=value` and
deploy again (on a command line: `docker compose up -d`).

### In the .env file

| Name | Default | What it does |
|---|---|---|
| `DOMAIN` | empty | Your domain for HTTPS, only the name, without `https://`, slash and port. The harvester does not start with anything else |
| `HARVESTER_PORT` | `8090` | The port on the server; `127.0.0.1:8090` closes it to the outside |
| `HARVESTER_VERSION` | `latest` | `latest` for the newest version. Or the number of a [release](https://github.com/janschachtschabel/text-extraction-harvester/releases), without the "v"; as long as none is there, see [Go back to the version from before](#go-back-to-the-version-from-before) |
| `SETUP_CODE` | empty | Secret. The code that the first page asks for |
| `SETUP_WINDOW_MINUTES` | `60` | How many minutes after a start the main admin can be created (1 to 1440) |
| `SESSION_DAYS` | `14` | How many days a login lasts (1 to 90) |
| `EXPORT_DAYS` | `30` | How many days a file built for a download stays on the server (1 to 365) |
| `KEEP_TASKS_DAYS` | `90` | How many days the list of the pages of a finished run stays, and so the suggestions of the AI that are done with (0 to 3650, 0 for ever). Figures, costs and your results stay in any case. Below 30 the statistics per day and per worker go back only that far |
| `KEEP_CHANGES_DAYS` | `365` | How many days the history of the results stays: what an update has changed (0 to 3650, 0 for ever) |
| `HARVESTER_MEMORY` | `1g` | How much memory the harvester may take, such as `2g`. When it needs more, only the harvester starts again, and the other programs on the server go on |
| `TIME_ZONE` | `Europe/Berlin` | The time zone of the times at which sources are updated, and of the days of "Changed since a certain day", such as `Europe/Vienna` |
| `UI_DEFAULT_LANGUAGE` | `de` | `de` or `en`, for browsers that ask for neither |
| `LOG_LEVEL` | `INFO` | How much the log says: `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL` |
| `LOG_FORMAT` | `json` | `json` or `text` |
| `TRAEFIK_ENTRYPOINT` | `websecure` | Only for a Traefik of your own: its entry point for HTTPS |
| `TRAEFIK_CERTRESOLVER` | `letsencrypt` | Only for a Traefik of your own: where it gets certificates |
| `TRAEFIK_ROUTER` | `text-extraction-harvester` | Only for a second harvester on the same server: a name of its own |
| `TRAEFIK_NETWORK` | `text-extraction-harvester-web` | The Docker network that Traefik uses |

### Without Docker Compose

These settings are fixed in the compose file. They only matter when you run the harvester in
another way.

| Name | Default | What it does |
|---|---|---|
| `DATA_DIR` | `data` | The folder for all data; in the container it is `/data` |
| `PUBLIC_HOST` | `0.0.0.0` | The address on which the pages are served |
| `PUBLIC_PORT` | `8080` | The port of the pages |
| `INTERNAL_HOST` | `0.0.0.0` | The address for health checks and metrics |
| `INTERNAL_PORT` | `9090` | The port for health checks and metrics; never publish it |
| `SHUTDOWN_DRAIN_SECONDS` | `0` | How many seconds it keeps serving pages after it was told to stop |

## Update

Deploy the project again in the Docker Manager. The newest version is fetched, and your data stays.
If the new version changes the database, the harvester first writes a backup by itself, as
`before-update-DATE.tar.gz`, and keeps the last three of these. [Copy it to your own
computer](#backup) all the same: the server could fail. If there is no room for it, nothing is
updated, and the log says how much is missing.

After an update, log in and look at the start page. The version stands at the very bottom,
for example `0.0.1 (0cc4a20)`. Write it down before every update: the part in brackets leads you
[back to the version from before](#go-back-to-the-version-from-before).

On a command line:

```bash
docker compose pull && docker compose up -d --wait
```

Hostinger keeps the `docker-compose.yml` of your first installation. If the
[list of changes](../../../CHANGELOG.md) says that this file has changed, replace its text in the
Docker Manager with the [current one](../../../docker-compose.yml).

### Go back to the version from before

Something does not work any more since an update? Then you can go back. What has been added since the update is
lost. An older version cannot use the data of a newer one, so the backup from before the update belongs to it.

1. Find the old version. If you have written down `0.0.1 (0cc4a20)`, it is called `sha-0cc4a20`. Otherwise it is
   on the page of the [releases](https://github.com/janschachtschabel/text-extraction-harvester/releases) or,
   as long as none is there, in the
   [list of images](https://github.com/janschachtschabel/text-extraction-harvester/pkgs/container/text-extraction-harvester).
2. Enter it at `HARVESTER_VERSION` in the `.env` and deploy again. The harvester may not start now, and the log
   says `database_from_newer_version` or, with older versions, `database_start_failed`. That is all right.
3. Open the web console and have the backups shown:

```bash
cd /docker/text-extraction-harvester
docker compose stop
docker compose run --rm harvester ls -lh /data/backups
```

Is a file `before-update-DATE.tar.gz` there with the day of the update? Then put its name into the second
command. If there is none, the update has not changed the database, and you leave this command out:

```bash
cd /docker/text-extraction-harvester
docker compose run --rm harvester harvester-admin restore /data/backups/before-update-DATE.tar.gz
docker compose up -d --wait
```

You should be able to log in again now and find everything as it was before the update. The old version stays until you enter `latest` again.

## Backup

The backup before an update comes by itself. It lies on the same server, though, and it is only as new as the
last update. So write one of your own once a week, and [download it](#download-a-backup). An
entry in your calendar helps.

All data is in one Docker volume. Every stable link of a source has a file of its own there, as large as
a download of all its pages, and for a minute after each renewal a second one. A source can have 10. Deleting the project with its volume deletes the data. A backup is
one file with everything in it, except for the files built for downloads and the screenshots of the
pages: you can create both again at any time. The commands below run in the folder of the project. At
Hostinger, open the web console of the VPS and go there first:

```bash
cd /docker/text-extraction-harvester
```

### Write a backup

This also works while the harvester is in use. The first command shows the name of the new file. The
second one copies all backups from the volume into the folder `backups` in the folder of the project:

```bash
docker compose exec harvester harvester-admin backup
docker compose cp harvester:/data/backups .
```

### Download a backup

Download the file to your own computer, since losing the server would also lose the backup. Open a
command line there (on Windows "PowerShell"). Put the IP address of your server in place of `SERVER`
and the name of the file in place of `harvester-DATE.tar.gz`:

```bash
scp root@SERVER:/docker/text-extraction-harvester/backups/harvester-DATE.tar.gz .
```

Keep the file in a safe place and do not pass it on. It holds the names of all users, their password
hashes and the keys that you have stored in the harvester.

### Restore a backup

This replaces the current data with a backup that is still in the volume. Put the name of your backup
in place of `harvester-DATE.tar.gz`:

```bash
docker compose stop
docker compose run --rm harvester harvester-admin restore /data/backups/harvester-DATE.tar.gz
docker compose up -d --wait
```

The harvester has to be stopped for this, else the command refuses. It keeps the replaced files and
shows their names. When all is well, delete them to save room:

```bash
docker compose exec harvester harvester-admin delete-replaced --yes
```

Everybody has to log in again. The users, roles, passwords and stable links are those of the day of the
backup: check "Users" and the stable links, and switch off what has been ended since.

If preview images are missing then, open "Results" at the source and press "Create missing
preview images". This is the same on a new server.

### Move to a new server

First install the harvester there as above; you need not create an account. Then copy the backup
from your computer to the new server:

```bash
scp harvester-DATE.tar.gz root@SERVER:/docker/text-extraction-harvester/
```

The next commands run on the new server, in the folder of the project. The `-` stands for the file
after the `<`, which need not be in the volume:

```bash
docker compose stop
docker compose run --rm -T harvester harvester-admin restore - < harvester-DATE.tar.gz
docker compose up -d --wait
```

Log in with the name and password you had before. Then delete the copy of the backup in the folder of
the project.

## Lost password

Another admin can help: "Users", then "New start password" next to the name.

If you are the only admin, set a new start password in the web console. Put your name in place of
`NAME`:

```bash
cd /docker/text-extraction-harvester
docker compose exec harvester harvester-admin reset-password NAME
```

The command shows the start password. Log in with it and choose your own. After many failed
attempts you may have to wait up to an hour first, or restart the project.

## Lost secret key

The file `secret.key` in the volume encrypts the keys of your workers and language models. If it is
lost or damaged and you have no backup, delete the stored keys, so that the harvester starts again:

```bash
cd /docker/text-extraction-harvester
docker compose stop
docker compose run --rm harvester harvester-admin forget-worker-keys --yes
docker compose up -d --wait
```

Everything else stays. Then enter the key of each worker and each language model again.

## How much storage it needs

| What | For 1,000 pages, roughly |
|---|---|
| Texts and details of pages with about 900 words each | 10 MB |
| Screenshots of simple pages | 40 MB |
| A finished file with the texts | 6 MB |

We have measured this with about 170 pages and 30 screenshots of our own. Pages with long texts or many pictures need more. Every
[stable link](sources.md#stable-links-for-other-programs) and every backup comes on top. The worker needs much
more than the harvester: its models alone have about 3 GB.

## Make room

When little storage is left, admins see on the start page what takes it. Below 100 MB nothing is
read, and no file is built, until there is room again. Then everything goes on by itself. These
commands show the backups and delete one of them, once you have a
[copy on your own computer](#download-a-backup):

```bash
cd /docker/text-extraction-harvester
docker compose run --rm harvester ls -lh /data/backups
docker compose run --rm harvester rm /data/backups/harvester-DATE.tar.gz
```

Old images of Docker can take much more: `docker image prune` deletes those that nothing uses.

## When something does not work

| What you see | What helps |
|---|---|
| Hostinger only says that the deployment failed | The real reason is in the web console: `cat /docker/text-extraction-harvester/.build.log` |
| `404 page not found` at your domain | Does `DOMAIN` hold exactly this name? Deploy again after a change |
| The harvester restarts again and again, and the log names `DOMAIN` | `DOMAIN` must be the bare name, for example `srv123456.hstgr.cloud`, without `https://`, slash, port or blanks |
| The harvester restarts again and again, and the log names `secret.key` | This file is missing or damaged, and the stored keys cannot be read without it. [Restore a backup](#restore-a-backup), or [give the stored keys up](#lost-secret-key) |
| The harvester restarts again and again, and the log says `restore_unfinished` | A restore was interrupted. Stop the harvester and [restore the backup](#restore-a-backup) once more |
| The harvester restarts again and again, and the log says `data_folder_in_use` | A second harvester uses the same data. Stop one of the two |
| The harvester restarts again and again, and the log says `backup_before_update_failed` | There is no room for the backup before an update. The log says how much is missing. Nothing has been changed: [make room](#make-room), and it goes on by itself |
| "The storage is full", or a note about it on the start page | [Make room](#make-room). Then everything goes on by itself |
| The harvester restarts now and then in the middle of its work | It may need more memory than it is allowed: enter `2g` at `HARVESTER_MEMORY`, if the server has that much |
| A warning about the certificate | Wait a minute. Does the A record of your domain point to the VPS? |
| At `http://<your domain>:8090` the login page comes back after the login | You have logged in there over HTTPS before, and the browser keeps the secure cookie. Use `https://<your domain>` |
| The harvester restarts again and again, and the log says `database_from_newer_version` | An older version has the data of a newer one. Nothing has been changed: enter the newer one again, or [go all the way back to the version from before](#go-back-to-the-version-from-before) |
| The harvester restarts again and again, and the log says `database_start_failed` | The database cannot be opened. [Restore a backup](#restore-a-backup). With a version that you have just gone back to, it is as in the line above |
| "The time for the setup is over" | Restart the project, then create the account within 60 minutes |
| The page does not open at all | The web console shows the messages: `cd /docker/text-extraction-harvester && docker compose logs --tail 50` |
