# Help

Deutsch: [Hilfe](../de/help.md)

Look for what you see. Behind it stands what helps, and where you read more. Most things go on by themselves
once the cause is gone, and what has been read stays.

## Logging in

| What you see | What helps |
|---|---|
| The name or the password is wrong | Another admin gives you a new start password. If you are the only one: [Lost password](install.md#lost-password) |
| Too many attempts | Wait as long as the page says. An admin can also restart the Harvester |
| You are logged out all the time | A login lasts 14 days. If it is less, always use the same address, with `https://` |
| "Welcome!" although there was an account | The data are gone, or this is another installation. Do not create an account; look at [Restore a backup](install.md#restore-a-backup) first |
| The page does not open | [When something does not work](install.md#when-something-does-not-work), last line |

## Reading

| What you see | What helps |
|---|---|
| Nothing happens | Open "Jobs". It says for every job what it is waiting for |
| "No worker is ready", or there is none | An admin opens "Workers" and [reads the card](workers.md#what-the-card-says) |
| "The website has asked for a break" | Nothing, it goes on by itself. "Jobs" names the page where it happened. If this happens often, [lower the pace](workers.md#how-long-1000-pages-take) |
| "Paused" | Somebody has pressed "Pause". Press "Go on" |
| The list of jobs is full | Press "Delete ended ones". Pages that were read stay |
| You want to end something | Press "Stop" under "Jobs": [See, pause and stop jobs](sources.md#see-pause-and-stop-jobs) |
| "None of the workers that were chosen for this source can do this now" | An admin [chooses others](sources.md#choose-the-workers) or repairs the chosen one |
| It takes very long | That is mostly the pace for the website: [How long 1,000 pages take](workers.md#how-long-1000-pages-take) |
| Pages are missing | Search again with overview pages, or read a list: [Harvest websites](sources.md#when-something-does-not-work) |
| Pages were not read | At the source choose "Reading failed" under "Show". Every page says why: [Harvest websites](sources.md#when-something-does-not-work) |
| "The website does not want programs to read this page" | Ask the owners: [Agreements with a website](workers.md#agreements-with-a-website) |
| Pages have hardly any text | In the settings of the source choose "Always in a browser" and read them again |
| The search of the web finds little | [Search the web](workers.md#search-the-web) |
| An update has failed | The old results are still there. The sentence beside it says why: [Keep sources up to date](updates.md#when-something-does-not-work) |

## Fields and AI

| What you see | What helps |
|---|---|
| Many fields are empty | The page does not say more. Fill them [with AI](llm.md) or [by hand](metadata.md#correct-a-value) |
| "The list does not know this" | Say once for the source what the word means: [Which words mean what?](metadata.md#which-words-mean-what) Or add it to the list for all sources: [Lists of your own](metadata.md#lists-of-your-own) |
| "A rule finds nothing any more" | The website has probably changed: [When the website changes](metadata.md#when-the-website-changes) |
| You have changed a set, and the results are the old ones | Press "Compute again": [When something changes](metadata.md#when-something-changes) |
| The AI has stopped | It says why at the source: [When AI stops](llm.md#when-ai-stops) |
| The chat does not answer | [When something does not work](chat.md#when-something-does-not-work) in the guide to the chat |
| The chat is gone | It may be closed. Open it under "Chat" in the menu: [The chat stays beside your work](chat.md#the-chat-stays-beside-your-work) |
| There is no chat | An admin has to connect an AI: [Connect an AI](llm.md#connect-an-ai) |

## Results and files

| What you see | What helps |
|---|---|
| Excel has everything in one column | An English Excel needs the comma, a German one the semicolon. Choose it under "More settings" at "Separator" and create the file again |
| Umlauts look strange | Open the file with a double click. If Excel asks, choose "UTF-8" |
| Rows are very high, or texts stop in the middle | A cell of Excel holds 32,767 characters. Create the file without the text of the pages, or take the ZIP |
| The file has only a few pages | Under "More settings" choose "All pages" and not only changes |
| A page is missing in the file | It has not been read, or it is not chosen any more. Look for it at the source under "Pages" |
| A file is gone | Finished files are deleted after 30 days. Create it again |
| Another program gets no data at a stable link | Is the link switched off? Look under "Stable links": [Harvest websites](sources.md#stable-links-for-other-programs) |

## The server

| What you see | What helps |
|---|---|
| "The storage is full" or "The storage is running out" | [Make room](install.md#make-room) |
| The Harvester does not start after an update | [When something does not work](install.md#when-something-does-not-work). If nothing helps, [go back to the version from before](install.md#go-back-to-the-version-from-before) |
| It restarts in the middle of its work | It may need more memory: `HARVESTER_MEMORY` in the [settings](install.md#settings) |
| "Something went wrong" | Try again. If it comes back, [ask for help](#ask-for-help) |

## Version and log

The version of the Harvester stands at the very bottom of every page, as soon as you are logged in. The
version of a worker is on its card under "Workers".

The log is the diary of the program. An admin gets the last 24 hours in the web console of the VPS like this:

```bash
cd /docker/text-extraction-harvester
docker compose logs --no-log-prefix --since 24h harvester | grep -v '"event": "request"' > harvester-log.txt
```

The second part leaves out the lines that only say that a page was opened. The file `harvester-log.txt` is in
the folder of the project now. You download it on your own computer; put the IP address of your server in
place of `SERVER`:

```bash
scp root@SERVER:/docker/text-extraction-harvester/harvester-log.txt .
```

## Ask for help

Ask first whoever runs your Harvester. Mistakes in the program you report at
[GitHub](https://github.com/janschachtschabel/text-extraction-harvester/issues). Everybody can read there.

Send these along:

- the version of the Harvester, and of the worker if it is about reading,
- what you did, and what you expected,
- the exact words of the message, or a picture of the page,
- the day and the time,
- the log, if you have it.

Never send these:

- passwords, keys and the file `.env`,
- a backup: it holds all your keys,
- the address of a stable link: whoever has it can read your data.

The log contains no passwords and no keys. But names of websites can be in it. Read it through before you
pass it on, and cover on pictures what is nobody's business.
