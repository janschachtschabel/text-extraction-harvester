# Harvest websites

Deutsch: [Websites erschließen](../de/sources.md)

This guide takes you from the address of a website to the finished file on your computer. If all you
have is a list of addresses, you get there just as well. If an AI is connected, you can also
[say in the chat](chat.md) what you want. If this is your very first website, take
[The first hour](first-hour.md) instead.

## Before you begin

- The Harvester is [installed](install.md), and you are logged in.
- At least one worker is connected. That is the service that opens and reads the pages. Only an
  admin can connect it, under "Workers". How that works is in [Workers](workers.md).

## Once or again and again?

- **An order** is read once. You download the texts, and that is all. You find orders under "Orders".
- **A source** is a website or a list that you read again and again and [keep up to date](updates.md). You find it
  under "Sources".

You need not be sure. An order becomes a source later with "Keep up to date". In the settings of a source you make an
order of it again.

## Read a list once

You have a file with addresses and want the texts of these pages.

1. On the start page press "Read a list once".
2. Choose the file: Excel (xlsx), CSV, TXT or JSON. Or paste the addresses, one per line.
3. Press "Read". The Harvester finds the column with the addresses by itself, and asks only if it cannot know.
4. Under "Download" press what you want. You can already do this while pages are still being read.

![The page New order: on the left a field with four pasted addresses and the choice of a file, on the right the format of the texts and what you need, below them the button Read](../images/en/new-order.webp)

| Button | What you get |
|---|---|
| One file per page (ZIP) | A folder with one text file for each page |
| All in one file | All texts one below the other |
| Table (CSV) | A table for Excel, one row per page, with the text |
| JSON | The same for programs |

Before you read, you choose between Markdown, which keeps headings, lists and links, and only text. If you have read
Markdown, you can still download only text. "Only the texts" is chosen already. If you also want details such as
the title, the author or the licence, take "Metadata, too"; then you [choose a set](metadata.md#choose-a-set) before the
reading begins.

A whole website or an area can be read once, too: at "New order" press the link below the form, and go on as in
[Read a website](#read-a-website).

## Find a source again

Under "Sources", those that need you come first, for example because you still have to choose pages.
After them come the ones where something happened last. Look for the name or the address, or have only
those shown that need you, that are running or that are done. On a phone you find this under "Filter".

## Read a website

### 1. Say what you want

1. Open "Sources" and press "New source".
2. Under "What do you want to have?" choose one of the four answers.
3. Enter the address of the website, for example `www.example.org`, and press "Find pages".

![The page New source: four choices from a whole website to a list of addresses; single pages on a topic is chosen, with fields for the address, the topic and what you need](../images/en/new-source.webp)

| Choice | What happens |
|---|---|
| A whole website | The Harvester looks for all pages, and then you choose |
| One area | It takes only what lies below the address, for example `www.example.org/blog/` |
| Single pages on a topic | It searches this website for your keywords, and does not go through everything |
| I have the addresses | You paste them or upload a file: [Read a list](#read-a-list) |

If an AI is connected, there is also the field "What do you need?". You can leave it empty. The AI uses it when it
helps you choose.

Depending on the size of the website the search takes seconds or minutes. You need not wait: it goes on when you
leave the page. You can also begin to choose while it is running, or press "Stop". What has been found stays.

#### Single pages on a topic

This is good if you need only a few pages of a large website. Under "On which topic?" write one or more keywords, with
commas between them. At least one worker has to be able to search the internet for it. If none can, it
says so there, and an admin also reads [how to switch it on](workers.md#search-the-web).

What it finds is selected at once, and you can begin to read. Take out again what does not fit. If the source is
updated later, new pages on the topic are read without a question, too.

Did it find too little? Below the pages you see the keywords. Change them and press "Search", or press "The whole
website after all". That makes a new source with all pages, and the one with the topic stays. A search engine does not know
every page. If you need all of them, take the whole website or one area.

### 2. Choose the pages

On the left you see the parts of the website, on the right the pages in them.

- Tick everything that you want to read. A tick also counts for everything below it.
- "Choose all" and "Choose none" are above the parts. Beside them you see how many pages are chosen.
- "Only this" at a part chooses this part and leaves out everything else.
- Open a part with the small arrow and take out again what does not fit.
- If the website has many parts, look for one by its name. "Choose those shown" then counts only for what you
  see. "Show … more" brings the others.
- Press the number behind a part to see its pages on the right. There you can also choose single
  pages or filter by a word.
- Below every long list you can go to the next page. Or you enter the number of a page and press the
  Enter key. Beside that you choose whether you see 25, 50 or 100 rows at once.
- The overview of a part, for example `/courses/`, is a page of the part above it. If you want to
  read it too, tick it on the right.

A dash instead of a tick means: only some of this part is chosen. The Harvester remembers your
ticks. When it later finds new pages in a part with a tick, they are included. About pages in
entirely new parts it asks you: "New, please decide".

#### Have the AI suggest pages

If an AI is connected, it can choose for you. It judges by the titles and the addresses, and opens a few
pages if these are not enough.

1. Press "Have the AI suggest pages", write what you want, for example "All articles", and press "Suggest pages".
2. You see the parts of the website with ticks, and at each one the reason. What the AI is not sure about has a
   question mark and stands at the top. Press the number behind a part to see its pages.
3. Change the ticks as you like. "Choose all", "Choose none" and "Only this" are here, too.
4. Press "Use this selection" at the top. Before that nothing changes, and what you have ticked by hand stays.

As long as the suggestion is open, the other pages are below it, under "Look through all pages yourself".

If you have chosen pages already, "Find misfits" looks for those among them that do not belong there. The page
says what this costs at most and to which address the titles go.

### 3. Choose the metadata

1. Press "Continue with … pages". If you need only the texts, choose "Only the texts" and press "Continue"; that is all.
2. Choose a set. It says what you learn about every page. The one marked "Default" is chosen already
   and is enough to begin with.
3. Choose where the information comes from: only from the pages, by rules for this website, or from an AI.
4. Press "Continue". You can skip all else on this page and come back to it later.

The guide [Metadata](metadata.md) says more.

### 4. Start reading

1. Choose what the text should look like. If in doubt, leave everything as it is.
2. Choose how often the source is updated, or leave it at never.
3. Below that you see how long it takes at least. Press "Start reading".

The Harvester reads slowly, so that the website is not overloaded. At the top of the source you see how far it is, with
the buttons "Pause" and "Stop". More is in [See, pause and stop jobs](#see-pause-and-stop-jobs).

### 5. Download the file

1. Open "Results", press "Download" above the list and choose a format.
2. Press "Create the file". With many pages this takes a moment.
3. Press "Download" at the file.

| Format | What for |
|---|---|
| Table for Excel (CSV) | To look at, sort and pass on |
| Data for programs (JSON) | Everything in one file, for programs of your own |
| Data, one line per page (JSONL) | The same for a very large number of pages |
| One text file per page (ZIP) | To read the texts, with one file for all the details |

The table for Excel has the address, the title and the metadata of each page, and at the end when it was read
and what has changed. The texts are not in it, since long ones do not fit into a cell of Excel; tick "Also
the text of the pages" if you want them all the same. Another program takes "Technical names" under "More
settings": then the table has every column. The other formats have the texts as long as the tick at "With the
text of the pages" is there.

Finished files are deleted after 30 days. The results stay, so you can create a new file at any time. If you
create one while pages are still being read, it says so: these pages are missing in it.

In a table every column has a name of its own. If two would have the same one, the second gets a
number: with technical names a field called "title", like a column of the Harvester, is in the column "title 2".

While metadata are still being computed the file waits for them, at most 10 minutes. If it takes
longer, the file is made all the same, and beside it you see how many pages were not finished.

A table for Excel is safe to open only with the separator that you have chosen under "More settings".
Only then is it certain that Excel runs nothing from foreign pages as a formula. An English Excel needs the
comma, a German one the semicolon; the one for the language of your pages is chosen already. If everything is in one column, or umlauts look strange, see [Help](help.md#results-and-files).

Will the website change later? Then press "Update", or let the Harvester do it by itself:
[Keep sources up to date](updates.md).

### Only what has changed

If you already have a file, you often need only the news. Open "More settings" and choose, under "All
pages or only changes?", either "Changed since the last file" or "Changed since a certain day". The
file then has the pages that are new or changed since then, or whose metadata have changed. The day
begins at midnight in the time zone of the harvester (`TIME_ZONE`, that of Berlin if it is not set).

A file with all pages leaves out those that no longer exist, too, unless you ask for them.

Tick "With pages that no longer exist" if another program is to delete those as well. They have the
status `gone` in the file. A file with changes then also has the pages that you have left out, with
the status `deselected` and without their text. A table without technical names says it in words: "No longer on
the website" and "Not selected".

### Stable links for other programs

A search or another website can fetch the data by itself, always at the same address.

1. Open "Results" at the source and then "Stable links".
2. Say who the link is for, choose the format and press "Create the link".
3. Copy the address at once. It is shown only this one time.

Everybody who has the address can read the data without logging in. So treat it like a password. If it
has got into the wrong hands, press "Switch off" beside the link: from then on the address does not
work any more. If a source is read by agreement, only admins create and switch off its links. Links from
before stop as soon as the agreement is entered. An admin switches them on again under "Stable links" if
the receiver may have the texts.

If a server such as Traefik stands in front of the harvester, it may write the addresses that are
called into its own log. The log of the harvester does not have them.

For those who write the program:

- The data are renewed by themselves, every 10 minutes at most. While the first file is being made, the
  answer is 503 with `Retry-After`.
- Only changes: put `?since=2026-12-01` at the end of the address, or a moment such as
  `?since=2026-12-01T08:00:00Z`. For the next time take the moment from the header `Last-Modified` of
  this answer, not your own clock.
- In the changes, `status` says what to do. `gone` (the page no longer exists) and `deselected` (it was
  left out): delete it. `new` and `changed`: store it. A page that is back or was chosen again is
  `changed`, too. So your data stay right without fetching everything again.
- A day in `since` begins at midnight UTC.
- Send `If-None-Match` or `If-Modified-Since`, and unchanged data are not sent again (304). 60 requests
  a minute are allowed for each link.

## See, pause and stop jobs

All that the Harvester does for you is a job: finding pages, reading, updating, choosing pages with AI, and
filling metadata with AI. In the menu under "Jobs" you see those of all sources in two parts: at the top those that are
running or waiting, below them the ones that are over. Each part says how many there are and has its own buttons. The start page shows what is running, and the tab "Jobs" of a source shows only its own.

![The page Jobs: at the top three jobs that are running, with their progress and the buttons Pause and Stop, below them four that are over, with the button Delete](../images/en/jobs.webp)

- **Pause:** reading and filling metadata wait until somebody presses "Go on".
- **Stop:** the job ends. What has been found and read already stays. You can read the rest later.
- **Stop all:** this is at the upper part when more than one job is running or waiting. It also ends jobs that
  others have begun, so it asks you first.
- **Delete:** this is at every job that is over, and it asks you first. It only takes the entry out of the list, for everybody. Pages that were
  read stay, and so do metadata, reports, statistics and costs. If somebody tries pages of it again, the job is back in
  the list.
- **Delete ended ones:** this is at the lower part when more than one job is over. It asks you first and says how many
  there are. What is running or waiting always stays.
- **Details:** you see how many pages were read and why some were not, and you can try these again.

If a job is waiting, the reason is beside it. If you look for one page, press "Look for single pages" at the end of the
list.

### Choose the workers

If several workers are connected, all of them work for every source. An admin can choose some of them for a
source: at the job in the column "Worker", or in the settings of the source under "Workers for this source". This counts at
once, also for jobs that are running. If none of the chosen workers can do it, the job waits and says so.

## Numbers of a source

The tab "Statistics" of a source shows how many pages were read and why some were not, how often every
field is filled and by whom, and what the AI has cost. "What the fields say" has the most frequent values
of every field with a list, such as the subjects. A click on a field opens them. You find the same for everything under "Sources",
"Statistics of all sources". With very many pages counting takes a moment. Such numbers are kept for 10
minutes, and below them you see when they were counted. The pages per day and per worker are those of the
last 30 days. If your harvester removes the lists of old jobs sooner (`KEEP_TASKS_DAYS`), it says from
which day on it counts.

## Preview images

Many pages name an image that goes with them. If a page names none, a worker takes a screenshot of it.
For this it opens the page once more. Reading goes first: while pages are waiting to be read, there are
only a few screenshots or none. You choose what you want at the start or in the settings of the source,
under "More settings":

- The page's own image, or else a screenshot: chosen already for new sources.
- Always a screenshot: every page is opened twice, so this takes longer.
- Only the page's own image: pages without one stay without.
- None.

Under "Results" the list has small images. The image of a page is on somebody else's website, so there
you only see a symbol that leads to it. At the very bottom you see how much space the screenshots take
and whether any are missing. "Create missing preview images" takes those, for example when you
have changed the setting after reading.

If you do not want any more, you can also delete the old ones there. Their addresses in files that you
have passed on then show nothing. If the source takes screenshots again later, the new ones get the
same addresses.

Your files have the address of the image. Anybody who knows the address of a screenshot can open it. If
you do not want that, clear the box "Screenshots can be seen without logging in". Whoever has opened one
before may still see it for up to a day, because browsers keep pictures for that long. The ZIP file has
the screenshots themselves.

## Read a list

If you already have the addresses, you need no search.

This makes a source that you can update later. For a single time take [Read a list once](#read-a-list-once).

1. Open "Sources", press "New source" and choose "I have the addresses".
2. Paste the addresses, one per line, or rows that you have copied from Excel. Or choose a file:
   Excel (xlsx), CSV, TXT or JSON. Press "Continue".
3. On the next page check which column holds the addresses, and press "Take these pages".
4. Go on as above with "Choose the metadata". There you also say which column goes into which field.
   If a column is called like a field, that is done already.

All pages of the list are chosen at once. Other columns, for example a subject, are in the finished
file, too. When you have a new version later, press "Upload a new list" at the source.

Rows without a valid address are left out. The Harvester then names the numbers of the first ten. If a cell of
Excel shows a word and leads to a page, the address of that page counts. In a JSON file the list has to be at
the top or one level below, such as in `{"pages": [ … ]}`.

## Search the whole web

To collect pages on a topic from many websites, make a search. For the pages of a single website take
[Single pages on a topic](#single-pages-on-a-topic). At least one worker needs a search
engine for it. If none has one, it says so where you would make the search. An admin then finds help in
[Search the web](workers.md#search-the-web).

1. Open "Sources", press "New source" and open "A search of the web" at the end of the page.
2. Write what you are looking for, one search per line, and press "Search".
3. Look at the hits and tick those you want to read. Go on as above with "Choose the metadata".

Once hits have been read, press "Update" later, or set up a [schedule](updates.md): only hits that you do
not have yet are added. What you have left out does not come back. One search brings at most 50 new hits.

- If a website brings nothing that fits, press its name and then "Never this domain". You can take
  that back in the settings. The hits from before stay left out.
- If it keeps bringing good hits, press its name and then "Make it a source of its own". That way you
  get all of its pages.
- Under "More settings" you say how new the hits should be, in which language, and how many there are
  at most. There you can also have all new hits chosen at once, or only those that fit in the opinion of
  the AI. The others stay open, and you decide.

Many hits have no date. So when you choose a period, older pages may be among them, too.

## When something does not work

| What you see | What you can do |
|---|---|
| The search did not work | The sentence beside it says why. A list of the addresses often helps |
| The website may only answer at http:// | Press "Search with http://" |
| The website may have more pages | Add the missing pages as a list, or raise the limit in the settings of the source. The worker has one, too; whoever runs it can change that (`SITE_MAX_PAGES`) |
| Pages are missing | Enter overview pages in the settings, that is, pages with many links, and search again |
| Pages were not read | On the right choose "Reading failed" under "Show": every page says why. The button at the top tries them again |
| Not up to date | The last reading of this page did not work. The earlier text is still there |
| Everything is waiting | No worker is ready. Tell an admin: [What the card says](workers.md#what-the-card-says) |

## When a website wants no programs

Many websites say what programs may read. The Harvester keeps to that. If you have an agreement with
the owners, an admin can switch on "Full extraction" in the settings of the source under "More
settings". The admin also writes down who has agreed and when. What the worker needs for it is in
[Agreements with a website](workers.md#agreements-with-a-website).

From then on only admins can change or delete this source and upload a new list. Everybody else can
still search, choose pages and start reading.

If an admin switches it off again, everything that is still open keeps to the rules of the website at once.

## Delete a source

Open the source, then "Settings", and press "Delete the source" at the very bottom. All pages, results and files of this
source are gone then. Download first what you still need.
