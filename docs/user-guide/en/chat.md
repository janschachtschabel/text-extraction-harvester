# Say what you want in the chat

Deutsch: [Im Chat sagen, was du willst](../de/chat.md)

In the chat you write in one sentence what you would like. Artificial intelligence (AI) looks at the
website and suggests the next step. You press one button, and it is done. Everything also works without
the chat; it only saves you the way through the pages.

For this the harvester needs an AI. An admin [connects one](llm.md#connect-an-ai), once for everybody.
As long as there is none, you do not see the chat; admins see "Set up the chat" on the start page.

Reading also takes a [worker](workers.md). If something does not go on, look into [Help](help.md).

## From a sentence to the texts

1. Write on the start page what you want, for example "Get all articles of www.example.org".
2. A card with the address appears. Is it the right one? Then press "Create the source".
3. The harvester looks for the pages, and the AI checks which of them fit. This can take a few minutes.
   You need not wait: it goes on when you leave the page.
4. A card shows which parts of the website are taken and which are not. Change what is not right, and
   press "Take over".
5. Write "Begin". You get a card that starts the reading. The source has the default metadata set; for another
   one name it, for example "Use the set Recipes and begin". Then a card for the metadata comes first.
6. When everything is read, the chat says so. Press "Show the results". There you find the texts and can
   download them as a file. Have you said before which file you want, such as "and then as a table for Excel"?
   Then a button that makes this file is right there. There are tables (CSV), data for programs (JSON) and one text
   file per page (ZIP), but no Word and no PDF.

## Cards

The AI cannot change anything by itself. It makes a suggestion, and a card shows it to you. Only your
press of the button counts. "Discard" removes a suggestion.

| Card | What the button does |
|---|---|
| Pages | It ticks what the card shows. Where you have decided by hand before, your choice stays |
| New source | It creates the source and looks for its pages. Nothing is read yet |
| Metadata | It changes the set, the type of content or the limit for the AI |
| New metadata set | It creates the set. After that you can change it in the editor |
| Settings | It changes, for example, the schedule or the speed |
| Reading | It starts the reading. The card says how long it takes and what it costs |

Every card has a link to the page where you can do the same yourself. If something has changed in the
meantime, a card may be out of date. It then says so, and with some of them "Bring up to date" helps.

If a card says that the address did not come from you, look at it closely. The AI may have read it on some
website.

## Ten examples

Write as you like. These sentences show what is possible:

- "Get all articles of www.example.org"
- "Look on the web for worksheets about fractions"
- "Only the recipes, no overviews"
- "What parts does this website have?"
- "Find pages in the selection that do not fit"
- "Create a metadata set for recipes with cooking time and difficulty"
- "Let the AI fill empty fields, for at most 2 dollars"
- "Update the source every Monday at 3 am"
- "Why have pages failed?"
- "Which sources need something from me?"

## Beside the pages

Every source has the tab "Chat". On a wide screen the pages are on the left and the chat is on the right:
you see at once what a card changes. On a phone the chat is alone, and a link leads to the pages.

A source opens the chat that you used last. "New chat" begins another one, and the earlier ones are below.
You find all your chats under "Chat" at the top.

## What the chat cannot do

- It deletes nothing and resets nothing.
- It does not change users, workers, agreements, stable links or the connection to the AI.
- It does not correct single values. You do this at the result.
- It cannot create lists for fields, such as a list of subjects.

If you ask for it all the same, it tells you on which page to do it. The AI can be wrong. So look at the
card before you press the button, above all at the numbers.

## What is sent to the AI

Below the chat you see to which address the texts go. These are sent there:

- your messages and the answers so far,
- titles, addresses and short excerpts of pages, and the beginning of a page if the AI looks at it,
- names and figures of your sources and metadata sets.

Do not write anything that must not go there, such as passwords or data about people. If the AI searches the
web, the words of the search go to search engines. For a source with an agreement it does not do this.

Only you see your chats, admins do not see them either. "Delete" removes a chat with its open suggestions.
What you have applied stays. A [backup](install.md#backup) holds the chats of everybody. So whoever has
the file can read them.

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
| There is still an answer on its way | Wait a moment, or press "Stop" |
| These were many steps already | Press "Go on", or say more exactly what you want |
| Some pages had no turn to be looked at | The website was busy with other pages. Press "Go on checking" later, or decide yourself |
| Not all pages have been checked yet | Press "Go on checking", or decide the rest yourself |
| The card does not count any more | Something has changed since. Ask for a new suggestion |
| The website was not reached | It may only answer at http://. Press "Search with http://"; the chat goes on by itself |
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
second one says twelve sentences to the chat, in German and in English, and shows whether the right card came of
each. Both send only made-up texts, but the endpoint charges for them.
