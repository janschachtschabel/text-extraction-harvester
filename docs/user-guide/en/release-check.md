# The check before version 1.0

Deutsch: [Die Prüfung vor Version 1.0](../de/release-check.md)

So far the Harvester has only been tested with a simulated AI and with test websites. This check adds the real
thing: a real AI and three real websites. Version 1.0 comes only when it has been passed.

The steps themselves take about 15 minutes. In between you wait, and can do something else. With the limits
below, the texts of the pages spend 0.90 USD at most in all; the chat comes on top and shows its cost.

## Before you begin

- You are logged in as an admin, and under "Workers" at least one is "Ready".
- You have a key of your AI provider, and have set a monthly limit there, such as 5 USD.
- You have a [backup](install.md#backup) on your own computer.
- You have three websites that you may read, best with 40 to 300 pages each: one made with WordPress, one
  magazine or news site, and one school or collection of open learning resources.
- Put a sheet of paper beside you. For every website it takes five things: wrong pages, missing groups,
  estimated cost, results looked at, and mistakes in them.

Enter the key on the page "AI" only. Send it to nobody, not with the check report either.

## 1. Get the newest version (2 minutes)

1. Deploy the project once more in the Docker Manager: [Update](install.md#update).
2. Log in and read the version at the very end of the page, such as `0.0.1 (0cc4a20)`. Write it down.
3. Open "Users" at the top and look at the address in the browser.

**You should see:** the list of users, and the address begins with `https://`.

**Something else?** [If something does not work](install.md#when-something-does-not-work)

## 2. Check the AI (2 minutes)

1. Open "AI" at the top and [connect your AI](llm.md#connect-an-ai), if there is none yet.
2. Press "Check connection".
3. Compare "Prices" with the price list of your provider. Change them if they differ.

**You should see:** the check works, and the prices are those of the provider.

**Something else?** [When the AI stops](llm.md#when-ai-stops)

## 3. Have three websites chosen from (6 minutes and waiting)

Do this for each of the three websites:

1. On the start page, write "Get all articles of …" with the address of the website.
2. Check the address on the card and press "Create the source". Wait for the card with the pages.
3. Look at 20 pages under "Take", from different sections. To do so, press the number behind a section. Write
   down how many are no articles.
4. Look under "Leave out" for sections that you wanted. Write down how many there are.
5. Change what is wrong, and press "Take over".

**You should see:** three sources under "Sources", each with chosen pages.

**Something else?** [If something does not work in the chat](chat.md#when-something-does-not-work)

## 4. Read the pages (1 minute per website and waiting)

It should be roughly 100 pages in all, so about 35 per website. Do this three times too:

1. Open the source and the tab "Pages". Remove ticks on the left until "Continue with … pages" at the top says
   about 35. 30 or 50 are fine too.
2. Press this button and choose the set "WLO Basic".
3. Tick "Fill empty fields with AI" and enter `0.30` at "Spend at most (USD)".
4. Write down the estimated cost beside it. Press "Continue" and then "Start reading".

**You should see:** after some minutes "Read", and on the tab "Runs" the AI has finished too.

**Something else?** [Nothing happens, or everything waits](help.md#reading)

> **Are all pages in one single section?** Open "Filter" above the list on the right, enter a word or a year at
> "Title or address" and press "Filter". "Choose none" takes out all that were found.

## 5. Look at ten results (3 minutes)

1. Open four "Results" of the first website, and three of each of the others.
2. Compare subject, education level and licence with the page itself. For the licence, "Show in the text" shows
   the sentence that it comes from.
3. Count for each website how often the subject, the level or the licence is wrong. An empty field is not wrong.

**You should see:** for every licence some evidence, or the page as its origin.

**Something else?** Write it down. Do not correct anything yet, or the report counts your values too.

## 6. Table and update (1 minute and waiting)

1. For one website, choose the table for Excel (CSV) under "Results", without the text of the pages. Press
   "Create the file", then "Download", and open the file in Excel.
2. Press "Update" at the same source and wait until it is finished.

**You should see:** in Excel a line for every page, with correct special characters. After the update "nothing
new", and no new cost of the AI on the tab "Runs".

**Something else?** If the website has really changed something by now, that is fine. Otherwise write it down. For
Excel, [Results and files](help.md#results-and-files) helps.

## 7. Only if you can

You may skip this. Then version 1.0 says that it has not been checked.

- **A search of the web**, if your worker can search: press "New source" and open "A search of the web". Enter a
  topic, take 10 new hits at most and press "Search".
- **A page by full extraction**, if you have an
  [agreement with a website](workers.md#agreements-with-a-website).

## 8. Send the check report (2 minutes)

The report is made of numbers and fixed words only. Addresses, names, titles, texts and keys are not in it.

1. Open the tab "Statistics" of the first website and press "Check report for the people who build the
   Harvester" at the end.
2. Enter the numbers from your sheet. "Chosen pages that do not fit" means those of step 3.
3. Press "Show the report", look through it and press "Download the report".
4. Do the same for the other two websites, and for what you have done in step 7.
5. Send the files to the people who have asked you for the check. Add what you have noticed, and whether Excel
   and the update worked.

## When is it passed?

| What | Passed if |
|---|---|
| Choice of pages | at most 3 of the 60 pages looked at do not fit |
| Wanted groups | none is missing on at least two of the three websites |
| Reading | at least 9 of 10 pages are read |
| Licence | none is wrong |
| Subject and level | at least 8 of the 10 results have no mistake |
| Cost | it is at most twice the estimate |
| Second time | the update costs nothing |

You need not work this out yourself: it follows from the reports. If something is not passed, that is no mistake
of yours. It is fixed, and you repeat only the steps that it concerns.
