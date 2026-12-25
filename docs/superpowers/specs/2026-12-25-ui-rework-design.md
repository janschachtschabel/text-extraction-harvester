# User interface rework: design

After the first real use (2026-12-25) the owner judged the interface not usable enough and asked for a
thorough rework. This document changes sections 7, 10 and 13 of
[the first design](2026-12-24-harvester-design.md); where the two differ, this one counts.

## What was wrong

1. The pages use 720, 1,120 or 1,440 px of a wide screen, and the width jumps from page to page.
2. The first message of a chat becomes a huge heading.
3. The app reads the addresses of a whole website before it asks what is wanted.
4. The proposal in the chat is a flat list with technical names (`portal-sitemap2.xml`), no tree.
5. No "select all" and "deselect all".
6. Jobs are spread over the start page, the queue and the source; a search for pages can be stopped only
   in the head of its source. Workers cannot be assigned.
7. A deleted chat leaves its jobs running, without a word.
8. Metadata sets look as if they could not be edited: the shipped ones only have "copy".
9. The chat sends people to other pages for many things, and there the chat is gone.

## Goals and limits

- One frame for all pages, made for 1920 px and more, still good at 1440, 1024 and 390 px.
- The user says what they want first; the app then reads only as much as that needs.
- One tree component, one place for jobs, one editor for metadata sets, one chat that stays beside the work.
- Stays: every main action without JavaScript, the CSP, both languages, 25 rows and a pager, lists that
  scroll in their own card, confirmation before the chat changes anything, colours and controls.
- Not now: dragging, resizing panes, a new visual identity, topic research (package 9).

## Approaches

- **A. A new single-page front end:** most freedom, but a second code base, a build step and no use
  without JavaScript. Rejected.
- **B. Only repair the nine points where they are:** quick, but the chat would still lose its place
  whenever somebody opens another page. Rejected.
- **C. A workspace frame in the present stack (chosen):** the server renders the same pages into one wide
  frame, and the chat becomes a part of the frame that walks along.

## 1. The frame

- Header, content and footer share one width: the whole window up to 2,560 px, less the gutters. No page
  sets a width of its own. Long text lines and single fields keep a readable measure (about 75 characters,
  fields 560 px), but their cards fill the page: forms stand in two or three columns from 1,200 px on, with
  what belongs together in one card. Sign-in and first setup stay a small card in the middle.
- Page titles are 24 px. A title made of user text takes one line and ends in "…".
- Menu: Start · Chat · Quellen · Vorgänge · Metadaten, then for admins, set apart: Worker · KI · Nutzer.

## 2. The chat stays beside the work

- From 1,200 px on an open chat is a column of the frame at the left (about 30 % of the width, 400 to
  560 px), on every page after sign-in. The content is at its right. Its state (which chat, open or closed) is
  a cookie, set by plain forms, so it works without a script; the column itself loads by htmx.
- Opening a chat that has a source opens the page of this source with the chat beside it. A new chat has
  the whole frame: the conversation at the left, examples and earlier chats at the right. When a card in it
  creates the source, the work area turns into the page of this source and the chat stays where it is.
- Below 1,200 px the chat is a page of its own, and while one is open every page has a button "Zum Chat".
- What is typed and not sent, and the place in the conversation, survive a change of page.
- The title of a chat is one small line. The message that began it is always the first message of the
  conversation.
- What a card says about the past goes with its state: a pressed card does not stand beside a sentence that
  asks to press it.
- What could only be done elsewhere gets a card in the chat: stop or pause what runs, change an own metadata
  set (add, change, remove fields), make a file from what is read. Values, users, workers and connections stay
  outside; then the chat links the page, and stays beside it.
- A job that runs for the chat's source shows in the chat with its progress and "Stoppen", which stops the
  job and not only the waiting.

## 3. First the goal, then the search

"Neue Quelle" and the chat ask what is wanted before anything is read:

| Choice | What happens |
|---|---|
| Ganze Website | as today: all addresses are looked for |
| Ein Bereich | an address with a path; only what lies below it (`scope: path`) |
| Einzelne Seiten zu einem Thema | words to search for; the workers' search engine is asked for this website only (`site:`), and nothing else is read |
| Ich habe die Adressen | the list or file of today |

- "Einzelne Seiten" is a search order (kind `search`) with this one website allowed, so nothing new is needed
  below. It is offered only while a worker can search; else the choice says why not and what to do.
- From its pages one can go on: other words, or the whole website after all.
- A search order over the whole web stays as the fifth, folded choice.
- An optional field "Was brauchst du?" is stored as the wish and used when the AI judges.
- In the chat: with only an address and no goal the model asks once which of these it is, before it shows the
  card for the source. The card names the extent and lets the user switch it.

## 4. The tree

- One component for the source and for a proposal: nodes with three states, their number of pages, samples;
  ticking a node takes everything below it.
- Above it: "Alle auswählen", "Alle abwählen", and how many are chosen. With a filter or search they act on what
  is shown, and say so.
- A click on "Nur diese" at a node leaves out everything else and takes this node.
- A proposal is shown as this tree with its choices as ticks and its reasons at the nodes, unsure ones marked
  and first. "Auswahl übernehmen" applies it. In the chat beside the work the card is short (numbers, wish,
  buttons) and the tree is in the work area; where there is no work area beside it, the card has the tree.
- Names are for people. Pages found by a sitemap or an interface are named by what they are: files that differ
  only by a number are one node (`portal-sitemap.xml`, `portal-sitemap2.xml` → "Portal"), `post`, `page`,
  `category` and the like are translated. The technical name is in the tooltip.

## 5. Vorgänge

- One page, `/jobs`, in place of the queue in the menu: every job of every kind in one table: search for pages,
  reading, update, AI selection, AI metadata. Columns: source, what, state and progress, worker, begun,
  actions. Running ones first, then what ended.
- Each has what it can do: pause and go on (reading, AI metadata), stop (all). "Alle stoppen" with a
  confirmation. Every signed-in user may do this, as today.
- A row opens its details: pages, errors, retry. The list of single pages (today `/queue`) is below, for the
  chosen job; old addresses lead here.
- The start page shows the same rows for what runs, with the same buttons.
- Workers: each source has "Alle Worker" (default) or a choice of some. It applies to finding, reading,
  updates and pictures, from the next batch on, and can be changed at the job, too. If none of the
  chosen ones can work, the job waits and says so.
- Deleting a chat whose source has running jobs asks: the box "Laufende Vorgänge auch stoppen" is ticked.

## 6. Metadata sets

- The page shows all sets in one table: name, fields, used by, buttons "Bearbeiten", "Kopieren",
  "Löschen". "Neues Set" is the main button at the top.
- "Bearbeiten" at a template makes an own copy and opens it, and says so. A source that is being set up
  can take it at once.
- The editor has two panes: the fields at the left, the chosen field at the right; saving keeps the place.
  A row at the end adds a field with only its name and type.
- "Neues Set" offers: from a template, empty, from a file, or described in words (the draft of the AI).

## Left to the builder

Exact spacing, texts, icons, names of modules, and how details open, within the rules of `CLAUDE.md`.
