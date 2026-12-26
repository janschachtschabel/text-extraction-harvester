# Changelog

All notable changes to this project are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project follows
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). A release is the Git tag `vX.Y.Z` on
`main`, with the same version in `pyproject.toml` and as the image tag.

## [Unreleased]

### Added

- "Orders" in the menu, for pages that are read once: hand in a file or paste addresses, press "Read", and download the
  texts as one file per page (ZIP), all in one file, a table or JSON. The column with the addresses is found by itself.
  A whole website or an area can be an order, too. "Keep up to date" makes a source of an order, and the settings of a
  source lead back. All sources that exist stay sources, and no address changes.
- "Only the texts" at a source or an order: no metadata, no set and no AI, and no empty columns in the results, the files
  and the statistics. `.txt` files hold plain text, also of pages that were read as Markdown.
- Sources can be updated yearly, too. A new source asks how often in its last step.
- "Current data" at the top of a source: when it was updated and when it will be next, the download, and a stable link
  with one click.
- The start page has two ways beside the chat: "Read a list once" and "Create a source". The chat knows the difference
  between an order and a source, and can make files with all texts in one.
- "Jobs" in the menu, in place of the queue: every search for pages, reading, update and work of the AI, of all
  sources, in one table with "Pause", "Go on" and "Stop". "Stop all" ends everything after a question. The start
  page, the source and the chat show the same rows with the same buttons. "Pause" at a reading holds the AI that
  fills its fields, too, and both count the same pages.
- Jobs that are over can be deleted from the list: each one with "Delete", or all of them with "Delete ended ones", which
  asks first. Only the entry goes. The pages that were read, metadata, reports, statistics and costs stay, and a job
  whose failed pages are tried again is back in the list.
- An admin can choose which workers find and read the pages of a source, at the job or in the settings of the
  source. If none of them can, the job waits and says so.
- "New source" asks first what you want: a whole website, one area, single pages on a topic, or a list of
  addresses. For a topic only this website is searched, what is found is selected at once, and nothing else is
  read; a click takes the whole website after all. The chat asks the same if you name only an address, and its card
  can be switched.
- The tree of the pages has "Choose all", "Choose none" and "Only this", and says how many pages are chosen. A
  suggestion of the AI is the same tree, with the reasons and with what is not clear at the top. Parts that were
  found by a sitemap or an interface have names for people, such as "Posts".
- The chat can stop or pause what is running, change a metadata set (a template becomes a set of your own) and make a
  file that you download on its card.
- An editor for metadata sets with the fields on the left and the chosen one on the right. "Edit" at a template
  makes a copy of your own. It asks before unsaved input is lost. A new set begins from a template, empty, from a
  file or with a description in words.
- The set editor works at the place itself: every row of a field has copy and delete beside its arrows, every group its
  name, arrows and "Add field", and a field can be dragged, also into another group. New fields go in one after the other
  from the keyboard. The settings of a field are in parts, with "Save" always in sight and a word when something is not
  saved yet. The name of the set is the title, and "Open another set" leads from one to the next.
- A template says that it stays as it is, and one click opens a copy of your own with the same field.
- The set editor shows the values of a list right at its field: change, move, add and remove them there, start a new
  list with one value per line, or take a copy of a list that belongs to others. Groups can be added, renamed, moved
  and removed, and a field can have good examples, which the AI follows.
- Values of lists have URIs: they stand beside the word at a page, and in the files as a column "Subject (URI)" (JSON:
  `uris`). A Creative Commons licence gets its address from its version. An entry of your own list can keep a value and
  a URI, typed as `Mathematics | https://...` or from a column `uri`. The AI still sees only the words, and stable links
  that exist stay as they are.
- "New set" and "From a file" take schemas of the schemata editor, one, several or its whole export (zip), and say what
  could not be taken over. Such an upload may have 20 MB. Lists can come from SkoHub (SKOS), as a file or pasted.
- "Check report" at the statistics, for admins: what a source has done, in numbers alone, for the people who
  build the harvester. The page shows all that the file holds. A [guide](docs/user-guide/en/release-check.md)
  leads through the check with a real AI and three real websites that comes before version 1.0.
- Guides for the start: "The first hour" leads from the empty server to a table in Excel, "Workers" shows how
  to install and connect one, and "Help" says what to do about what you see. The installation guide shows
  how to go back to the version from before and how much storage 1,000 pages take.
- Chat: say in one sentence what you want, such as "Get all articles of www.example.org". An AI looks at
  the website and suggests the next step on a card; nothing changes before you press its button. In a wide
  window it is a column that stays beside every page; in a narrow one it has a page of its own. With this, all that v0.3 is to
  bring is there; it was not tried with a real model yet.
- Cards for a new source, a selection of pages, metadata, a new metadata set, settings and the start of
  the reading. Each one says what it changes and what it costs, and leads to the page where you can do the
  same yourself.
- "Suggest pages" and "Find misfits" at a source: the AI judges all pages by their titles and addresses, and
  you see the result before it counts. A search of the web can take the new hits that fit by itself.
- While it reads for the fields, the AI can check whether each page fits. What may not fit stays out of the
  results until you decide.
- When everything is read, the chat says so, with the figures and a link to the results. If you have named a kind
  of file in the chat, such as a table for Excel, it is made by itself and waits there with "Download".
- The table for Excel has only what a person reads: the address, the title, the metadata, and in words what has
  changed. The text of the pages and the origin of each value are one tick away, and "Technical names" brings back
  every column. Stable links stay as they are.
- "Suggest pages" does not count the time that a website is busy with other pages, and says of pages that had no
  turn that they were not tried. "Go on checking" looks at them.
- Only you see your chats. Each one says to which address its texts go and what it has cost, and stops at
  0.50 USD until you allow more.
- Everybody who can log in may use the chat and "Suggest pages", and so spends through the AI that is
  connected. The page "AI" says what a chat and a suggestion cost at most; there is no limit over all chats.
  After an update nothing new costs money by itself: an AI that was connected before is used for the chat only
  after an admin has pressed "Use for chat and selection", and "Do not use for chat and selection" ends it.
- An admin chooses the metadata set that new sources get, on the page "Metadata"; at first it is the template
  WLO Basic, and not page data only as before. Sources that are already there keep theirs, and the AI stays
  off until somebody switches it on. If the default is deleted, which only an admin can do, page data only takes its
  place.
- The statistics show the most frequent values of every field with a list, such as the subjects.
- The single pages of all jobs can be filtered by source, and the page of a result says since when its page is gone. The start
  page no longer counts such pages among those that could not be read.
- The version of the harvester stands at the end of every page for everybody who is logged in, with the
  commit it was built from, such as `0.0.1 (0cc4a20)`: the image `sha-0cc4a20` is this one.
- An older version that finds the data of a newer one says so in the log, with the way out, and changes
  nothing. `harvester-admin delete-replaced --yes` deletes the files that a restore has set aside.
- Two clicks on the form for a new website or search make one source, also without a script.
- An admin can hide a template, so that nobody is offered it any more. In the choice of a source your own sets
  come first, the default is marked, and of more than six sets the rest is folded.
- A licence that a page names is also found in a list of your own that has it as people write it, such as
  "CC BY-SA".
- A [guide](docs/user-guide/en/chat.md) to the chat, in English and German, with a command that measures how
  well a model of your own does.
- Updates: "Update" looks for pages again and reads only what is new or may have changed. A report in
  one line says what is new, changed and gone, and every figure leads to its pages. A schedule does
  this by itself, daily, weekly or monthly, and says what the AI costs at most in a month.
- "New, please decide" for new pages that none of your ticks covers, at the source and on the start
  page. Pages that were there from the beginning and got no tick do not ask any more.
- The start page says what needs you, what is running, what has changed and what comes next.
- The history of a page with the values before and after, and "Changed since" for the results.
- A [guide](docs/user-guide/en/updates.md) to updates, in English and German.
- A search of the web is a third kind of source: write what you are looking for, and a worker with a
  search engine brings pages from anywhere. Searching again adds only what is new, never what you
  have left out, and at most as many hits as you allow. "Never this domain" keeps a website out, and
  one that brings good hits becomes a source of its own.
- Stable links: another program fetches the newest data of a source at an address that is shown only
  once, without logging in, and with `?since=` only what has changed, with every page that has come,
  gone or been left out. The data renew themselves, and a link can be switched off at any time. When
  an agreement is entered for a source, its links stop until an admin switches them on again.
- A website that shows the same text at every address, such as "We will be back soon", replaces at
  most three texts in an update. The other pages keep theirs and are read again by the next one.
- Files with only what has changed since the last file or a certain day, and with the pages that no
  longer exist. The JSON files say when a page was first read and last changed.
- Statistics for a source and for all of them: pages by state, pages read per day, reasons of errors,
  how often every field is filled and by whom, cost per month, and pages by worker.
- Admins connect language models on the page "AI": any endpoint with an interface like OpenAI's. A
  test shows whether the key, the model and the form of the answers work, and the page shows the cost
  of the month.
- AI fills empty fields: one tick at the source, with what it will cost and where the texts of the
  pages are sent, and a limit of 5 USD that you can change. It never replaces what your list, the
  page or a person says. A licence or an author needs a sentence of the page as evidence.
- The work of the AI has a bar with its cost, time and filled fields per page. It can be paused and
  stopped. When it stops by itself, such as at the limit, the source and the start page say why and
  what to do.
- A source whose AI has paused is among those that need you. Of two who raise the limit of the same
  work, the second one hears of the first and overwrites nothing. With an agreement, users who are no
  admins compute again only up to the limit of the source.
- "Compute again" says how many requests it takes and what they cost, and lets you choose between
  the empty fields, everything, and no AI at all. A single page can be read again by itself.
- The page of a result shows the evidence in its text; the files can have it, too. The list of
  results finds the pages that the AI has not read yet, or could not evaluate.
- A [guide](docs/user-guide/en/llm.md) to the AI, in English and German.
- Metadata sets say what you learn about every page. Three templates come with the harvester: page
  data only, WLO Basic, and WLO Basic with extensions for events, persons and more. Copy one and
  change its fields, or make, export and import sets of your own.
- Lists of values, such as subjects and educational levels, with your own lists beside the built-in
  ones. A value that is not in its list is named and never guessed.
- A new step between the choice of the pages and the start, later a tab of the source: choose a set,
  give values that are the same for all pages, assign the columns of your list to fields, or name
  places on the page by CSS selectors and test them at a page. All but the set can be skipped.
- Every value says where it comes from: from your list, the same for all, from the page, a place on
  the page, or by hand. Correct a value on the page of a result; the correction stays until you take
  it back.
- The list of results shows up to four fields as columns, and finds pages by a missing field, by the
  origin or by the value of a field.
- A changed set or source changes no result by itself: the results say so and compute again when you
  ask for it.
- A place on the page that you name for a field counts before what the page says itself.
- Two who change the metadata of a source at the same time hear of each other before one replaces
  what the other has saved.
- Preview images: a page that names no image gets a screenshot, taken by a worker with a browser.
  Reading goes first: while pages wait, screenshots get at most a small share of the requests that a
  worker allows. Choose per source between the page's image, a screenshot, both or none, and whether
  the screenshots can be seen without logging in. Sources from before keep the page's image alone.
- The files have the metadata with their origins, as words or as identifiers. The table calls its
  columns like the fields, or by technical names for other programs. A file waits until the
  metadata are computed, at most 10 minutes, and says so.
- A [guide](docs/user-guide/en/metadata.md) to the metadata, in English and German.
- Rules for a website, as a way to metadata without the cost of an AI for every page: the harvester looks at some
  sample pages, finds the places where something stands and suggests one for each field, with what is there. An AI can match
  them once, or you choose from a menu. After reading, the words that are in none of your lists are shown with the
  number of their pages, and you or the AI say which entry each one means. Updates use both without AI, and the source
  and the start page say when new words turn up or a rule finds nothing any more. Rules can be saved as a file and taken over
  at another source.

### Changed

- A calmer look: fewer borders and colours, one filled button for the main step of a page, and the tools of a row show up
  when the mouse or the keyboard is there (on a phone they are always there). The pages stand in the header, and your
  account, the language and "Log out" behind your name. The settings of a source are in one order with what ends it
  last, a worker shows its five figures and keeps the rest under "Details", and "Delete" at a job asks first. On a
  phone the tabs of a source scroll sideways in one row.
- The interface is denser: smaller letters, fields and buttons, less empty space, and lists that use the height of the
  window, so that up to twice as many rows are in sight. Buttons in the rows of a list are light. With a finger
  everything stays large, and the letters follow the size that is set in the browser.
- The metadata of a source ask where the information comes from: only from the pages, by rules for this website, or
  from an AI that reads every page. With rules the AI can fill what stays empty. CSS selectors are now on the page with
  the rules, in place of "Advanced"; those of existing sources stay.
- What a CSS selector finds for a field with several values is now cut at `;` and `,`, as a column of a file is:
  "Mathematics, Physics" in one place are two values. Entries of a list with a comma in their name stay whole. Results
  that are there keep their values until they are read or computed again.
- A source has one slim head on all of its pages, with the same buttons everywhere: what is next, "Update", "More"
  and "Chat". Until the first reading the four steps lead through it. The tree of the pages begins near the top of
  the window, and the suggestion of the AI is one line until you open it. "Unsure" has a sign of its own.
- Results: "Download" opens in place above the list. The list shows as many important fields as there is room for,
  marks a needed one that is missing, and "Previous" and "Next" lead from page to page with the same filter. The text stays
  in sight beside the metadata. A value from a long list is typed, with suggestions.
- Chat: as long as it is about no source it has the wide place. Beside the page of its source one line says what is
  running. The chosen extent of a new source is marked, and a new set opens beside the chat and can be used for the
  source with one click.
- All pages use the whole width of the window, up to 2,560 px, and one frame. The menu is Start, Chat, Sources,
  Jobs and Metadata, and for admins also Workers, AI and Users. The addresses of the queue lead to the jobs.
- The tab "Chat" of a source is gone; the button "Chat" opens the chat beside it. The tab "Runs" is now "Jobs".
- Whoever deletes a chat is asked whether the running jobs of its source should be stopped, too.
- Before an update changes the database, the harvester writes a backup by itself and keeps the last three of
  these. Without room for it nothing is updated.
- When the storage runs out, admins see on the start page what takes it and what helps. Below 100 MB reading,
  updates and the AI pause and go on by themselves, and a change that finds no room says so on a page of its
  own.
- `docker-compose.yml` has changed: the harvester may take 1 GB of memory, or what you enter at
  `HARVESTER_MEMORY`. It also needs less, above all for large lists. All cells of an uploaded table together
  may have at most 50 million characters.
- Once a day the suggestions of the AI that are done with go after `KEEP_TASKS_DAYS`, and the searches for
  pages except the last ten of a source. Costs stay.
- Admins can delete a user who is deactivated. The chats of this user go; sources, schedules and results stay.
- A file with all pages leaves out the pages that no longer exist. Tick "With pages that no longer
  exist" to have them, as before.
- The first update after the upgrade reads every selected page once, since no date of an earlier
  reading is stored. Pages that have stayed the same cost no AI.
- The column with the titles of an uploaded list is now kept as a column, too, so that it can go into
  a field.
- The results show the pages first and the files below them; "Download" at the top leads there. A very long
  title takes three lines at most.
- The page of a result shows a long text in a box of its own, so that the rest stays in reach.
- The start page marks what has gone wrong with "Problem", and the workers with a problem come first.
- The lists of values can be searched by name and come in pages. In a set, a group whose fields are all off
  is folded.
- The head of a source says how many pages are gone, and why "Continue" cannot be pressed yet. Names with
  numbers are sorted as people count: "Source 2" before "Source 10".
- Addresses are shown with their real letters, such as "Übung" instead of "%C3%9Cbung", and can be searched
  either way. Links and files keep the address as it is.
- Some texts are shorter or clearer, such as "Create missing preview images" and "Check report".

### Fixed

- For a moment after the first check of a worker, a search for pages could go to it without the wish to respect
  robots.txt, so that the default of the worker counted, and a worker without a browser could get a page that needs one.
- Chat: after the AI's choosing of pages was stopped, it no longer says that there are no open pages.
- Chat: if no worker can search the internet, the AI has the pages of the source checked for the wish, also while they are
  still being looked for, and does not only ask for an area. The chat, the card and "New source" say what is missing, and
  tell admins how to switch it on. The card of a website says that only a list of addresses is made.
- Full extraction ends for everything at once when an admin switches it off: open readings, a search for pages that
  is running, preview images, and "Try again" on an old reading, which used to ignore the rules of the website
  before. Pages at a worker are cancelled and asked for again by the rules. When it is switched on, "Try
  again" uses it, too. An update of the harvester corrects readings that are still open.
- `www.example.org` and `example.org` count as one website for the pages per minute, the pages at once and the breaks.
- One page that is refused each time no longer stops its whole website for longer and longer: the other pages go
  on, and the notice names the page. A website that refuses everything, or names a time itself, is still left alone
  for that long.
- An uploaded list with half a character in it, as some programs write into JSON, no longer ends in an error.
- Lists that Excel saves as "Unicode Text" can be read. If the list in a JSON file is in the wrong place, the
  message says where it has to be.
- After an upload the harvester names the first rows that it has left out. If a cell of Excel shows a word and
  leads to a page, that address counts.
- The test of a CSS selector begins with a page that was read as a web page, and not with a PDF.
- The installation guide says why the port has to be closed once a domain works.
- A clock of the server that is set back no longer stops the reading.
- "Back" in the browser returns to the list as it was before a filter or a change of page.
- The page of a source shows by itself when the AI has finished or stopped.
- The AI needs a quote from the page for a licence and an author in every set, also in one of your own. Such
  fields of your own sets are therefore asked again when the AI next fills the fields, which costs once more.
- Large files and answers no longer fill the memory: an uploaded file, a worker or the endpoint of an AI
  that sends too much gets an error instead. Several uploads at once wait for each other on the disk.
- A login no longer fails while a large list is stored.
- With a full disk an admin can still log in and make room: the harvester keeps 20 MB for this.
- A backup or restore that was killed leaves no copy of the data behind, and a backup only gets its name
  when it is whole. Data of a newer version are refused with a clear message.

### Security

- Failed logins from elsewhere no longer lock you out where you have logged in before: there only your own
  failed attempts count. For this the addresses from which users log in are kept for 90 days.
- The harvester only believes a proxy about the address of a visitor if the proxy is in a private network.
- A restore ends all logins, a form that takes too long is ended, and all files of the data belong to the
  harvester alone.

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
