# Keep sources up to date

Deutsch: [Quellen aktuell halten](../de/updates.md)

Websites change. An update catches up with what has happened since the last time, and tells you exactly
what is new, changed or gone. It works at the press of a button or by itself, on a schedule.

## Update now

Open the source and press "Update". The button is there as soon as something has been read. The Harvester
then does all this, one after the other:

1. It looks for the pages of the website again. For a search of the web it looks for new hits; for a list
   this step is left out.
2. It reads the pages that are new or may have changed. If the website itself says that a page has stayed
   the same, it does not open it.
3. It fills empty fields with AI, if that is switched on for the source. For unchanged pages this costs
   nothing.

You need not wait. A source can have only one update at a time, and you can stop it with "Stop". What has been
read by then stays.

## Update by itself

A new source asks "How often to update?" in its last step. Later you change it like this:

1. Press "Current data" at the top of the source, and then "Change".
2. Choose "Daily", "Weekly", "Monthly" or "Yearly", with the day and the time.
3. Below that you see when it will be next. Press "Save the schedule".

"Never" switches the schedule off again. Every source begins with "Never". A day that a month does not have is
its last day.

If AI fills the fields of the source, you also see there what it costs at most in a month, or in a year if it is updated yearly. The limit that
you have set at the metadata counts for each update by itself. If AI chooses the new hits of a search, too,
that is in the same sum: at most 0.25 USD for each update. The metadata page says the same. If the prices
of the model are missing, nobody can say what it costs, and both places say so.

If the server was off at the agreed time, the Harvester makes up for the update as soon as it runs again,
but only once. If a source has an agreement, only admins change its schedule.

## Always the current data

"Current data" at the top of the source has all of this in one place:

- when it was last updated, and when it will be next,
- the download of what is there now,
- "Create a stable link": an address that always delivers the newest data, for example to a program.

## Make a source of an order

An [order](sources.md#once-or-again-and-again) is read once and has no "Update". If you want its data to stay up to
date, press "Keep up to date" at its top and choose how often. From then on it is under "Sources". What has been read
stays. "No longer keep up to date" in the settings of the source makes an order of it again. Its schedule ends then,
and its stable links rest.

## What has changed?

At the top of the source the last result is in one line, for example "Today 6:00: 3 new, 2 changed,
1 gone". Press a number to see exactly these pages. On the tab "Jobs" you find the earlier updates, and what the last
search for pages has found.

| What you see | What it means |
|---|---|
| new | The page was read for the first time |
| changed | The text or the details of the page are different from before |
| gone | The page no longer exists, or the search has not found it twice in a row. Its result is kept |
| not read | Reading did not work. The earlier text is still there |
| to decide | New pages that none of your ticks covers. You say whether they are read |

Every page has a "History" of what has changed and when, with the value before and after. Under "Results",
"More filters" finds everything that has changed since a certain day. No update overwrites values that you have corrected
yourself.

The [rules](metadata.md#rules-for-a-website) of a source count for updates, too, without AI. If new words turn up that are in no
list, or a rule finds nothing any more, the source says so.

## New pages that you decide about

If the Harvester finds new pages in a part with a tick, it reads them at once. If a new page fits none of
your ticks, it asks you: "New, please decide". You see this at the source and on the start page.

1. Press "Show".
2. Tick what you want. "Choose all … shown" and "Leave out all … shown" count for the whole list.
3. Press "Start reading", or wait for the next update.

If an AI is connected, "Suggest pages" also works for these pages. For a search of the web you can have the AI
choose the new hits that fit by itself, see [Search the whole web](sources.md#search-the-whole-web).

The Harvester does not ask again about what you leave out. Pages that were there at the first search and
got no tick do not count as new.

## The start page

At the top there is a field. If an AI is connected, write there what you want, and the [chat](chat.md) goes on from
there. Beside it are two ways without a chat: "Read a list once" and "Create a source". Without an AI only
these two are there.

Below it the start page answers four questions: What is running? What needs you? What has changed? What comes next?
Each part shows five lines at most, even with very many sources. What is running you can pause or stop right there.

## Less often needed

Under "More" at the top of the source:

- "Read everything again" opens every page, even if the website says that nothing has changed. This helps
  if what it says is wrong.
- "Only look for new pages" does not read anything yet. First you see what has been added.

## When something does not work

| What you see | What you can do |
|---|---|
| The last update did not work | The sentence beside it says why. Your results are still there. Press "Update", or wait for the next time |
| The update is waiting | Others are running already, or the source is being read. It begins by itself |
| The AI is paused | The reason is on the tab "Jobs", mostly the limit of the cost |
| A page counts as changed but looks the same | Look under "History". Often it is a date or a number in the text |
