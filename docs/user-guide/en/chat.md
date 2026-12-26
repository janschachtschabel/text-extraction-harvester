# Say what you want in the chat

Deutsch: [Im Chat sagen, was du willst](../de/chat.md)

In the chat you write in one sentence what you would like. Artificial intelligence (AI) looks at the
website and suggests the next step. You press one button, and it is done. You need not leave the chat for
that: it stays beside your work. Everything also works without it.

For this the harvester needs an AI. An admin [connects one](llm.md#connect-an-ai), once for everybody.
As long as there is none, you do not see the chat; admins see "Set up the chat" on the start page.

Reading also takes a [worker](workers.md). If something does not go on, look into [Help](help.md).

## From a sentence to the texts

1. Write on the start page what you want, for example "Get all articles of www.example.org".
2. A card with the address appears. It also says how much of the website you get: all of it, one area, or single
   pages on a topic. You can change that on the card. If you have named only an address, the AI asks you once what
   you want. The button only makes a list of the addresses, and nothing is read yet. Is all of it right? Then press "Create the source".
3. The harvester looks for the pages, and the AI checks which of them fit. This can take a few minutes.
   You need not wait: it goes on when you leave the page. Pages on a topic are selected at once, so step 4 is left out.
4. A card says how many pages fit. Beside the chat you see them as a tree with ticks and reasons, and what is
   not clear stands at the top. Change what is not right, and press "Use this selection".
5. Write "Begin". You get a card that starts the reading. The source has the default metadata set; for another
   one name it, for example "Use the set Recipes and begin". Then a card for the metadata comes first.
6. When everything is read, the chat says so. Press "Show the results". There you find the texts and can
   download them as a file. Have you said before which file you want, such as "and then as a table for Excel"?
   Then it is made by itself, as soon as the AI has filled the fields, too, and you press "Download" on the card.
   There are tables (CSV), data for programs (JSON) one text file per page (ZIP) and all texts in one file, but no Word and no PDF.

![On the left the chat with the wish to get all recipes and a card with the button Use this selection, on the right the proposed pages as a tree with ticks and reasons](../images/en/chat.webp)

## Cards

The AI cannot change anything by itself. It makes a suggestion, and a card shows it to you. Only your
press of the button counts. "Discard" removes a suggestion.

| Card | What the button does |
|---|---|
| Pages | It ticks what the card shows. Where you have decided by hand before, your choice stays |
| New source or new order | It creates the source or the [order](sources.md#once-or-again-and-again) and looks for its pages, as many as the card says. Nothing is read yet |
| Metadata | It changes the set, the type of content or the limit for the AI |
| New metadata set | It creates the set. After that you can change it in the chat or in the editor |
| Change a metadata set | It adds, changes or removes the fields that the card names. The card says how many sources use the set. A template stays as it is, and you get a set of your own |
| Settings | It changes, for example, the schedule or the speed |
| Read pages | It starts the reading. The card says how long it takes and what it costs |
| Stop or pause | It stops or pauses what is running for a source. What has been read stays |
| File to download | It makes the file. When it is ready, "Download" is on the same card |

Every card has a link to the page where you can do the same yourself. If something has changed in the
meantime, a card may be out of date. It then says so, and with some of them "Bring up to date" helps.

If a card says that the address did not come from you, look at it closely. The AI may have read it on some
website.

## Once or up to date

If you write "I need the texts of www.example.org", the chat suggests an order, which is read once. If you write
"always the newest" or "every week", it suggests a source. It asks only if it cannot tell. If you only want texts, say
so; then there is no talk of metadata. If you have a list of addresses, go to "Orders" and press "New order".

## Examples

Write as you like. These sentences show what is possible:

- "Get all articles of www.example.org"
- "Look on the web for worksheets about fractions"
- "Only the recipes, no overviews"
- "What parts does this website have?"
- "Find pages in the selection that do not fit"
- "Get the pages about optics and lenses from www.example.org"
- "Create a metadata set for recipes with cooking time and difficulty"
- "Add a field for the number of servings to the set Recipes"
- "Let the AI fill empty fields, for at most 2 dollars"
- "Update the source every Monday at 3 am"
- "Stop the reading"
- "Make a table for Excel"
- "Why have pages failed?"
- "Which sources need something from me?"

## The chat stays beside your work

On a wide screen the open chat is a column on the left, on every page. On the right you go on working: you open
sources, choose pages or change a set. The chat stays where it is, also what you have typed and not sent yet.
When a card creates a source or a metadata set, its page opens beside it.

- **Open:** press "Chat" at the top right of a source, on a phone under "More". The chat about it that you used last
  opens. You find all your chats under "Chat" in the menu.
- **Begin another one:** press "New chat". Under "⋯" there is also "New chat about this source".
- **Close:** press the cross at the top of the chat. You find it again under "Chat" in the menu.

On a phone or in a narrow window the chat has a page of its own. While one is open, "To the chat" leads
there from every page, and "Back" leads you back.

## What is running

If the Harvester is finding or reading pages for the source of the chat, you see this in the chat, with the
progress. If the page of this source is beside the chat, one line is enough. "Stop" ends the job itself. Reading can also be paused and go on later.

"Go on chatting, the search goes on" is something else: only the chat stops waiting, and the search goes on. You find all jobs under
"Jobs" in the menu: [See, pause and stop jobs](sources.md#see-pause-and-stop-jobs).

You need not wait until the search is over. Write now which pages you want: the AI checks them as soon as the search has
ended. This also works if no worker can search the internet. If you do need a search of the internet, the chat tells you
what is missing, and tells admins [how to switch it on](workers.md#search-the-web).

## What the chat cannot do

- It deletes no sources, sets or results, and resets nothing.
- It does not change users, workers, agreements, stable links or the connection to the AI.
- It does not correct single values. You do this at the result.
- It cannot create lists for fields, such as a list of subjects.

If you ask for it all the same, it tells you on which page to do it, and stays beside that page. The AI can be
wrong. So look at the card before you press the button, above all at the numbers.

## What is sent to the AI

Below the chat you see to which address the texts go. These are sent there:

- your messages and the answers so far,
- titles, addresses and short excerpts of pages, and the beginning of a page if the AI looks at it,
- names and figures of your sources and metadata sets.

Do not write anything that must not go there, such as passwords or data about people. If the AI searches the
web, the words of the search go to search engines. For a source with an agreement it does not do this.

Only you see your chats, admins do not see them either. A [backup](install.md#backup) holds the chats of everybody. So
whoever has the file can read them.

## Delete a chat

Press "Delete" at a chat in the list under "Chat", or "Delete chat" under "⋯" in the open one. The chat is gone then,
with its open suggestions. What you have applied stays, also the source.

If something is still running for the source of the chat, you are asked about it. The box "Also stop running jobs" is
ticked. Take the tick away if they are to go on.

## Cost

Below the chat you see what it has cost so far. A chat may cost 0.50 USD. After that it stops and asks:
"Allow another 0.50 USD" lets it go on. One check of all pages costs at most 0.25 USD of it, mostly less than
0.01 USD. If the limit of the chat is not enough for all pages, allow more and press "Go on checking".

If the prices of the model are missing under "AI", the harvester does not know the cost. Then it counts
tokens, that is, pieces of words: at most 1,000,000 for a chat and 500,000 for one check.

Filling the fields costs extra, and has a [limit of its own](llm.md#cost-and-limit).

## When something does not work

| What you see | What you can do |
|---|---|
| There is still an answer on its way | Wait a moment, or press "Stop" below it |
| The chat is gone | It may be closed. Open it under "Chat" in the menu |
| "The chat has changed something here" | You have entered something on the page beside the chat and not saved it. Save it, or press "Load again without saving it" |
| These were many steps already | Press "Go on", or say more exactly what you want |
| Some pages had no turn to be looked at | The website was busy with other pages. Press "Go on checking" later, or decide yourself |
| Not all pages have been checked yet | Press "Go on checking", or decide the rest yourself |
| The card does not count any more | Something has changed since. Ask for a new suggestion |
| The website was not reached | It may only answer at http://. Press "Search with http://" at the source; the chat goes on by itself |
| Instead of the field there is a sentence | The AI is switched off or does not work. Your old chats stay. The sentence says who can help |

## For admins: is my model good enough?

Models differ, and so far the harvester has only been tested with a simulated one. So measure yours before
others rely on it, also after changing the model. You need the [source code](https://github.com/janschachtschabel/text-extraction-harvester)
and uv, and your own computer is enough:

```bash
LLM_KEY=... uv run python scripts/evaluate_selection.py --base-url https://api.openai.com/v1 --model gpt-6-luna --runs 3
LLM_KEY=... uv run python scripts/evaluate_selection.py --base-url https://api.openai.com/v1 --model gpt-6-luna --runs 1 --chat
```

The first command has the model choose pages of made-up websites, and says how many of them were right. The
second one says fourteen sentences to the chat, in German and in English, and shows whether the right card came of
each. Both send only made-up texts, but the endpoint charges for them.
