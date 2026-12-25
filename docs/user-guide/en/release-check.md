# The check before version 1.0

Deutsch: [Die Prüfung vor Version 1.0](../de/release-check.md)

So far the Harvester has only been tested with a simulated AI and with test websites. This check adds the real
thing: a real AI and three real websites. Version 1.0 comes only when it has been passed.

The steps themselves take about half an hour. In between you wait, and can do something else. With the limits
below, the texts of the pages spend 0.90 USD at most in all. The three chats come on top: each one shows its cost
and stops at 0.50 USD at the latest.

## Before you begin

- You are logged in as an admin, and under "Workers" at least one is "Ready".
- You have a key of your AI provider, and have set a monthly limit there, such as 5 USD.
- You have a [backup](install.md#backup) on your own computer.
- You have three websites that you may read, best with 40 to 300 pages each: one made with WordPress, one
  magazine or news site, and one school or collection of open learning resources.
- Put a sheet of paper beside you. For every website it takes seven numbers: pages that do not fit, missing
  groups, estimated cost, results looked at, and how often the subject, the level and the licence are wrong in
  them.

Enter the key on the page "AI" only. Send it to nobody, not with the check report either.

## 1. Get the newest version (2 minutes)

1. Deploy the project once more in the Docker Manager: [Update](install.md#update).
2. Log in and read the version at the very end of the page, such as `0.0.1 (0cc4a20)`. Write it down.
3. Open "Users" at the top and look at the address in the browser.

**You should see:** the list of users, and the address begins with `https://`.

**Something else?** [If something does not work](install.md#when-something-does-not-work)

## 2. Check the AI (2 minutes)

1. Open "AI" at the top and [connect your AI](llm.md#connect-an-ai), if there is none yet.
2. Press "Check connection" on its card.
3. Press "Edit" there and open "Prices". Compare them with the price list of your provider.
4. If they differ, change them, press "Check connection" and then "Save". Otherwise go back by "AI".

**You should see:** "Connected." and the word "Ready" on the card. The prices are those of the provider.

**Something else?** [When the AI stops](llm.md#when-ai-stops)

## 3. Have three websites chosen from (3 minutes per website and waiting)

Do this for each of the three websites, every time anew from the start page:

1. Open "Start" at the top, write "Get all articles of …" with the address of the website and press "Send". For
   the school, name what you want there instead of the articles, such as "all worksheets".
2. Check the address on the card. "A whole website" has to be chosen there. Then press "Create the source". Now the Harvester looks for the pages. That can
   take some minutes. Meanwhile you can begin with the next website; all chats are under "Chat" at the top.
3. A card comes with a heading such as "80 of 120 pages in 3 areas". Beside the chat you see the areas as a tree. If
   it is not there, press "See and change it in the tree".
4. Look at 20 of the pages in areas with a tick or with the mark "Not sure", from different areas. To do so, press
   the number of pages on the right; mostly the titles are enough. Write down how many do not fit. Then go back to
   the tree with the back arrow of the browser.
5. Look at the areas without a tick. Is one missing that you wanted? Write down how many there are.
6. Change the ticks in the tree if something is wrong, also at the areas with "Not sure". Then press "Use this
   selection".

The number may lead to the list under "Look through all pages yourself". Nothing is chosen there yet, since the
suggestion counts only after "Use this selection". Set no ticks there. If the chat asks you at the end whether it should read, do not answer: you do that
yourself in step 4.

**You should see:** three sources under "Sources", each with "Ready to read" and chosen pages.

**Something else?** [If something does not work in the chat](chat.md#when-something-does-not-work)

## 4. Read the pages (2 minutes per website and waiting)

It should be roughly 100 pages in all, so about 35 per website. Do this three times too:

1. Open "Sources" at the top and then the source. Remove ticks on the left until the button "Continue with …
   pages" says about 35. 25 or 50 are fine too.
2. Press this button. The set "WLO Basic" is mostly chosen already; if not, choose it.
3. Tick "Fill empty fields with AI" and enter `0.30` at "Spend at most (USD)".
4. Write down the number after "Costs about" below the tick. If it says "less than 1 cent", write `0.01`.
5. Press "Continue" and then "Start reading". You are on the tab "Jobs" now.

**You should see:** after some minutes "Read" at the top, and on this tab the word "Finished" at "AI fills empty
fields". Go on with step 5 only then. You need not wait for the preview images.

**Something else?** [Nothing happens, or everything waits](help.md#reading)

> **Are all pages in one single area?** That is often so with WordPress. Remove its tick on the left and press the
> number beside it. Now only its pages are on the right. Enter a word there at "Title or address" that is in some
> titles, press "Filter" and then "Choose all … shown". Take more words until there are about 35. On a phone, open "Filter"
> above the list first.

## 5. Look at ten results (6 minutes)

1. Open the tab "Results" of the first source and press the title of a page. Look at four pages in this way, and at
   three of each of the other two sources.
2. Compare subject, education level and licence with the page itself: the link below the heading opens it. If the
   licence is marked with "AI", "Show in the text" takes you to the sentence that it comes from.
3. Count three numbers for each website: how often the subject is wrong, how often the level, and how often the
   licence. An empty field is not wrong. "Back to …" takes you to the list again.

**You should see:** some evidence at every licence, or "from the page".

**Something else?** Write it down. Do not correct anything yet, or the report counts your values too.

## 6. Table and update (2 minutes and waiting)

1. Open the tab "Results" of one source. Press "Download" above the list. The table for Excel (CSV) is
   chosen already, without the text of the pages. Press "Create the file", then "Download" at the file, and open the file in Excel.
2. Open the tab "Jobs" of the same source, press "Update" at the top and wait some minutes.

**You should see:** in Excel a line for every page, with correct special characters. After the update "nothing new
according to the website" at the top, and under "Latest update" the words "was not needed" at "Fill fields (AI)".
Then it has cost nothing.

**Something else?** If the website has really changed something by now, that is fine. Otherwise write it down. For
Excel, [Results and files](help.md#results-and-files) helps.

## 7. Only if you can

You may skip this. Then version 1.0 says that it has not been checked.

- **A search of the web**, if your worker can search: open "Sources", press "New source" and open "A search of
  the web" at the end of the page. Enter a topic. Under "More settings" write `10` at "New hits per search, at most". Press "Search". You
  should see hits after a short time; you need not read them.
- **A page by full extraction**, if you have an
  [agreement with a website](workers.md#agreements-with-a-website).

## 8. Send the check report (5 minutes)

The report is made of numbers and fixed words only. Addresses, names, titles, texts and keys are not in it.

1. Open the tab "Statistics" of the first source and press "Check report" at the end.
2. Enter the seven numbers from your sheet, also a 0. "Chosen pages that do not fit" means those of step 3. Leave
   the tick at "Name the model of the AI" if the model may be in the report.
3. Press "Show the report", look through it and press "Download the report".
4. Do the same for the other two sources, and for what you have done in step 7. Go by the tab "Statistics" of the
   source every time: otherwise the form still has the numbers of the one before.
5. Send the files from your folder for downloads to the people who have asked you for the check. Add what you have noticed, and whether Excel
   and the update worked.

## When is it passed?

| What | Passed if |
|---|---|
| Choice of pages | at most 3 of the 60 pages looked at do not fit |
| Wanted groups | none is missing on at least two of the three websites |
| Reading | at least 9 of 10 pages are read |
| Licence | none is wrong |
| Subject and level | at least 8 of the 10 results have no mistake in them |
| Cost | it is at most twice the estimate |
| Second time | the update costs nothing |

You need not work this out yourself: it follows from the reports. If something is not passed, that is no mistake
of yours. It is fixed, and you repeat only the steps that it concerns.
