# Workers

Deutsch: [Worker](../de/workers.md)

A worker opens websites and gives their text to the Harvester. Without one nothing is read. It is a program
of its own with the name [text-extraction](https://github.com/janschachtschabel/text-extraction). You
install it once, get a key there and enter both in the Harvester. Only admins can do that.

Has somebody given you an address and a key already? Then go on at [Connect the worker](#connect-the-worker).

## Install a worker

These are the steps for a VPS at Hostinger. The full guide, also for other servers, is at text-extraction:
[Installation](https://github.com/janschachtschabel/text-extraction/blob/main/docs/user-guide/en/installation.md).

1. Look at how much memory your server has: 8 GB or more are needed. See
   [Both on one server](#both-on-one-server).
2. Open "Docker Manager", "Compose" and "Compose from URL".
3. Enter this address: `https://github.com/janschachtschabel/text-extraction`
4. Keep the suggested name `text-extraction` and deploy. This takes several minutes, since about 3 GB of
   models are downloaded.
5. Open `http://<IP address of your VPS>:8080/ui`.

You should see "Create the first admin key" now. Go on with the next section at once: the page is open for
60 minutes after each start, and whoever is first there gets the key.

If you have a second domain, enter it in the `.env` of this project at `DOMAIN` and deploy again. Then the
address is `https://<second domain>`, and the connection is encrypted.

## Get a key

A key is a long secret word. With it the Harvester proves to the worker that it may come in. You make two:
one for yourself, to manage the worker, and one for the Harvester.

1. Open the page of the worker, `http://<IP address of your VPS>:8080/ui`.
2. Under "Create the first admin key" enter a name and press "Create admin key".
3. Copy the key into your password manager. It is shown only once.
4. Press "Log in now" and open the tab "Access".
5. Enter the name `harvester` and choose the role; see the table below. Leave "Rate limit" empty.
6. Press "Create key" and copy this key, too.

You should see the name `harvester` in the list "Keys" now.

Does the page want a key instead, because the 60 minutes are over? Then have the first one shown in the web
console of the VPS. Log in with it and go on at step 4:

```bash
cd /docker/text-extraction
docker compose run --rm -T init text-extraction-init --show-admin-key
```

### Which role

| What you want | Role of the key |
|---|---|
| Read websites, take screenshots, search the web | `user` |
| Also read websites in full with which you have an agreement | `admin` |

Take `user` if you are not sure. A key with the role `admin` can also manage the worker and create new
keys. You can exchange it at any time: make a new one there, and enter it here with "Edit".

## Connect the worker

1. In the Harvester open "Workers" and press "Connect a worker".
2. Enter a name of your choice.
3. Enter the address of the worker without `/ui`, for example `https://extract.example` or
   `http://<IP address of your VPS>:8080`.
4. Paste the key and press "Check connection".
5. When it says "The connection works", press "Save".

![The card of a worker: at the top its name and the word Ready, below it the figures of today, the details behind a fold, and the buttons Check now, Edit, Switch off and Remove](../images/en/worker.webp)

You should see a card like this one now. "In work" counts the pages that it is reading at the moment.

If the Harvester runs in Docker, `localhost` does not work as the address, even if both programs run on the
same computer: for the Harvester this word means itself. On a server take its IP address. On your own computer
with Docker Desktop take `http://host.docker.internal:8080`. If you run the Harvester
[without Docker](install.md#run-it-on-your-own-computer-without-docker), `http://localhost:8080` is right.

## What the card says

The Harvester asks every worker once a minute how it is. "Check now" asks at once.

| State | What it means | What you do |
|---|---|---|
| Ready | It works and has room for more pages | Nothing |
| Fully busy | It works, and at present it cannot take more | Nothing |
| Not checked yet | It has just been added or changed | Wait a moment |
| Taking a break | It got too many requests | Nothing; it goes on by itself |
| Does not work | It answers, but something is wrong | Read the sentence in the box and follow the table below |
| Not reachable | It has not answered three times | Is the worker running? Is the address right? |
| Switched off | Somebody has pressed "Switch off" | Press "Switch on" when it is to read again |

If a worker fails while it is reading, you lose nothing. After a minute its pages wait again, and
another worker reads them, or the same one later.

These sentences can stand on the card:

| Sentence | What helps |
|---|---|
| The worker does not accept this key | Copy it again, without blanks. Or [make a new one](#get-a-key) |
| This key may not do enough at the worker | Make a key with the role `admin` |
| There is no text-extraction service at this address | Is there a `/ui` too much at the end? Is it `https://` or `http://`? |
| The worker takes no jobs with several pages | Set `JOBS_ENABLED=true` in the `.env` of the worker and deploy it again |
| The worker is overloaded or has an error of its own | Wait a few minutes. Then restart its project |
| Not full extraction, with a hint at a key with the admin role | Nothing, unless you need [full extraction](#agreements-with-a-website) |
| Not full extraction; it is switched off at this worker | Only if you need it: set `BROWSER_UNBLOCK_ENABLED=true` there |

## Both on one server

The Harvester and the worker can run on the same VPS, as two projects in the Docker Manager.

- **Address:** a domain can lead to only one of the two. Give yours to the Harvester, because you log in
  there. Enter the worker with `http://<IP address of your VPS>:8080`, or give it a second domain.
- **Port:** in the `.env` of the worker leave `API_PORT` at `8080`. With `127.0.0.1:8080` the Harvester can
  reach it only through a domain.
- **Memory:** the worker needs about 6 GB with all its parts, even when it has nothing to do. The Harvester
  takes 1 GB at most. So 8 GB are just enough.

If 8 GB are tight, switch off what the Harvester does not use anyway: the parts for speech, for personal data
and for AI. That saves about 3 GB. Write these three lines into the `.env` of the worker:

```text
ASR_ENABLED=false
PII_ENABLED=false
LLM_ENABLED=false
```

Then start it in the web console without these parts:

```bash
cd /docker/text-extraction
docker compose up -d --wait --scale asr-models=0 --scale asr-worker=0 --scale nlp-models=0 --scale nlp-worker=0 --scale llm-worker=0
```

When you deploy the worker in the Docker Manager later, the parts start again. Then repeat this command.
The AI of the Harvester has nothing to do with them; it goes on working.

## How long 1,000 pages take

The website sets the pace, not the server. Without any change the Harvester opens at most 60 pages a minute of
one website. The calculation is simple: pages divided by pages per minute.

| Setting | 1,000 pages take at least |
|---|---|
| 20 pages a minute, for a small website | 50 minutes |
| 60 pages a minute, as it is set at first | 17 minutes |
| 120 pages a minute, the most that one worker does | 9 minutes |
| 60 pages a minute with two workers on two servers | 9 minutes |
| The website itself asks for 10 seconds between two pages | almost 3 hours |

In our test 151 pages took two and a half minutes at 60 a minute. That website was quick. If yours answers
slowly or needs a browser, it takes longer. Before the start you always see the least time.

You find the pace at the source under "Settings", "More settings", "Pages per minute". Raise it only if the
website can stand it. If it asks for a break, the Harvester waits by itself.

Screenshots come on top. One worker takes about 5 a minute, so 1,000 need a good 3 hours. This goes on in the
background, and you can use the results before. If you do not need any, choose "None" at the
[preview images](sources.md#preview-images).

## Several workers

Connect a second worker in the same way as the first one. The Harvester shares out the pages by itself.
If a source is to use only some of them, [choose its workers](sources.md#choose-the-workers).

- **It helps** if you read many websites at the same time, or if one server fails now and then.
- **It helps with a single website** only if the second worker runs on another server. For websites, what
  counts is the address on the internet from which they are visited.
- **It does not help** if both run on the same server. Then the website sees one visitor and gets no
  more pages a minute. The card of the worker says so, too, under "Details".

The Harvester knows the internet address from the name of the worker. Sometimes this is wrong, for example when
two servers in an office go out through the same connection. Then press "Edit" at both workers and
enter the same word at "Group", under "More settings". From then on they count as one.

## Agreements with a website

Some websites forbid programs to read them, and the Harvester keeps to that. If the owners allow it to you,
"Full extraction" reads them all the same. Four things are needed:

1. The permission, best in writing.
2. A worker whose key has the role `admin`: [Which role](#which-role).
3. At this worker `BROWSER_UNBLOCK_ENABLED` must not be `false`. After an installation with Docker Compose it
   is switched on.
4. An admin ticks "Full extraction" at the source and writes down who has agreed and when:
   [When a website wants no programs](sources.md#when-a-website-wants-no-programs).

You should see "Full extraction" under "Details" at "Can do" on the card of the worker. If the pages wait all the same, it
says under "Jobs" what is missing.

When the agreement ends, an admin takes the tick away. From this moment the Harvester keeps to the rules of
the website again, also with what has begun before: readings and searches for pages that are still going on,
preview images, and "Try again" at an old job. Pages that a worker is reading just then are cancelled and
asked for again by the rules. What was read before stays. It works the other way round, too: once the tick is
set, "Try again" uses full extraction for pages that were refused before.

Full extraction does not open everything. It solves no picture puzzles and does not log in anywhere. Ask
the owners to let the address of your server through; that often helps more.

## Search the web

For [a search of the web](sources.md#search-the-whole-web) a worker asks search engines. For this it brings
the program SearXNG, and with Docker Compose it is switched on. You should see "Searches the web" on its card
under "Details".

- It asks Wikipedia and other free sources, some of them for science, and also Bing and DuckDuckGo.
- Bing and DuckDuckGo sometimes block a server for a while. Then there are fewer hits, above all German ones.
  Wait a day and search again.
- If "Searches the web" is missing, set `SEARCH_ENABLED=true` in the `.env` of the worker and deploy it
  again.
- If it is still missing, only keys with the role `admin` may search there (`SEARCH_ALLOW_USERS`).

What each engine finds is at text-extraction:
[Search](https://github.com/janschachtschabel/text-extraction/blob/main/docs/user-guide/en/search.md).

## When something does not work

| What you see | What helps |
|---|---|
| Hostinger says that the worker could not be deployed | Often the download broke off. Deploy it again. The reason is in the web console: `cat /docker/text-extraction/.build.log` |
| The page `/ui` does not open | It can take some minutes after the first start. Is `:8080` in the address? |
| `/ui` wants a key, and you have none | [Have it shown](#get-a-key) in the web console |
| The key is lost | Make a new one under "Access", and enter it in the Harvester with "Edit" |
| "Not reachable", but you can open the page yourself | Is there `localhost` in the address? Use the IP address or the domain |
| The worker stops now and then | The server has too little memory: [Both on one server](#both-on-one-server) |
| "Finished today" does not grow | Look at "Jobs": it says what the pages are waiting for |
