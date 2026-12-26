# The first hour

Deutsch: [Die erste Stunde](../de/first-hour.md)

This guide takes you from the fresh installation to a table that you open in Excel. There are nine
steps. After each one you read what you should see now. If you see something else, follow the link there.

The times are rough. The whole way takes about an hour, and much of that is waiting.

## Before you begin

- The Harvester is deployed, and you have set your domain: [Install the harvester](install.md), steps 1
  and 2.
- Your server has at least 8 GB of memory. The service that reads the pages needs most of it.
- You know a small website for a first try, with about 10 to 100 pages. Your own one is best, or that of
  a club you belong to.

## 1. Create your account (2 minutes)

1. Open `https://<your domain>` in the browser.
2. Enter a name and a password of at least 10 characters twice, and press "Create account".

**You should see:** the page "Start" with your name at the top, and on it "Connect your first worker".

**Something else?** [Create the main admin](install.md#3-create-the-main-admin)

## 2. Install the worker (20 minutes)

The Harvester does not open any website itself. A second program does that, the worker.

1. Follow [Install a worker](workers.md#install-a-worker). On the same server this is one more project in
   the Docker Manager.
2. Wait until it runs. The first start downloads several gigabytes.

**You should see:** the page "Create the first admin key" at `http://<IP address of your VPS>:8080/ui`.

**Something else?** [When the worker does not start](workers.md#when-something-does-not-work)

## 3. Get a key (5 minutes)

1. On this page enter a name, press "Create admin key" and copy the key into your password manager.
2. Press "Log in now", and then open the tab "Access".
3. Enter the name `harvester`, leave the role at `user` and press "Create key".
4. Copy this second key. It is shown only once.

**You should see:** "Key “harvester” created."

**Something else?** [Get a key](workers.md#get-a-key)

## 4. Connect the worker (3 minutes)

1. Go back to the Harvester, open "Workers" and press "Connect a worker".
2. Enter a name, such as `Worker 1`.
3. Enter the address of the worker, without `/ui` at the end: `http://<IP address of your VPS>:8080`.
4. Paste the key from step 3 and press "Check connection".
5. If the connection works, press "Save".

**You should see:** a card with the name of the worker and the word "Ready". That full extraction is not
possible with this key is fine: you do not need it.

**Something else?** [What the card says](workers.md#what-the-card-says)

## 5. Enter a website (3 minutes)

1. Open "Sources" and press "New source".
2. Choose "A whole website".
3. Enter the address of your small website, for example `www.example.org`, and press "Find pages".
4. Wait until the search is over.

**You should see:** "Found" with the number of pages at the top, and below it the parts of the website.

**Something else?** If the website is old, "Search with http://" often helps. All other cases are in
[Harvest websites](sources.md#when-something-does-not-work).

## 6. Choose pages (3 minutes)

1. Set a tick at the parts that you want on the left. For all pages press "Choose all" above them.
2. Press "Continue with … pages".

![The pages of a made-up website: on the left its parts, two of them ticked, on the right the single pages, at the top the button Continue with 7 pages](../images/en/tree.webp)

**You should see:** the question "What do you want to know about the pages?"

**Something else?** [Choose the pages](sources.md#2-choose-the-pages)

## 7. Choose the details (1 minute)

1. Leave the choice as it is. The set with the mark "Default" is ticked already.
2. Press "Continue".

**You should see:** the question "How should the pages be read?"

**Something else?** [Choose a set](metadata.md#choose-a-set)

## 8. Read the pages (5 minutes)

1. Leave everything as it is and press "Start reading".
2. Watch, or have a coffee. The Harvester reads about 60 pages a minute at most, so that the website is
   not overloaded.

**You should see:** at first "Being read", and in the end "Read" and the button "Show the results".

**Something else?** [Nothing happens or everything waits](help.md#reading)

## 9. Open the table in Excel (3 minutes)

1. Press "Show the results".
2. Press "Download" above the list. Leave the table for Excel as it is, without the text of the pages.
3. If your Excel speaks another language than this page, open "More settings" and look at "Separator". An
   English Excel takes the comma, a German one the semicolon.
4. Press "Create the file", wait a moment and press "Download" at the file.
5. Open the file with a double click.

![The results of a made-up website: seven pages with some of their metadata, above them the filters and the button Download](../images/en/results.webp)

**You should see:** a table with one row for each page. Many cells are empty, because most websites say
little about their pages.

**Something else?** [Everything is in one column](help.md#results-and-files)

## What now

- Fill the empty cells: [with AI](llm.md) or [by hand](metadata.md#correct-a-value).
- Have the website read again every week: [Keep sources up to date](updates.md).
- Write a backup and copy it to your own computer: [Backup](install.md#backup).

> **The way by chat.** If an [AI is connected](llm.md#connect-an-ai), you can replace steps 5 to 8 by one
> sentence. Write on the start page, for example, "Get all articles of www.example.org". Then you only
> press the buttons on the cards, and the chat stays beside the pages. How that works is in [the guide to the chat](chat.md). A chat stops
> at 0.50 USD and asks before it costs more.
