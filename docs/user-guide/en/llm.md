# Fill empty fields with AI

Deutsch: [Leere Felder mit KI füllen](../de/llm.md)

Many pages do not say which subject they belong to, or what they are about in short. Artificial
intelligence (AI) reads the text of the page and fills such fields. It is switched off at first: you
switch it on for each source yourself, since it costs something.

## Connect an AI

An admin does this, once for everybody. You need a key from OpenAI or from another provider with the
same interface. A server of your own works, too.

1. Open "AI" at the top and press "Connect an AI".
2. Enter the key. OpenAI and one of its models are filled in already; for another provider or model change the
   address, the model and the prices, too. Press "Check connection".
3. If the check works, press "Save".

![The card of an AI: its address, its model, what it is used for and what it has cost](../images/en/ai.webp)

The prices of the model are under "Prices". Check them at the provider: only with the right prices are
the estimate and the limit right.

The same AI also answers in the [chat](chat.md) and suggests pages. If you have connected several, you choose
which one does what. Everybody who can log in may use
the chat. A chat costs at most 0.50 USD and one check of the pages at most 0.25 USD, but people can allow more in
their own chat. You set a limit for all chats together at the provider. If you do not want a chat, press "Do not
use for chat and selection".

If the AI was connected before there was a chat, the chat uses it only after you press "Use for chat and
selection".

## Switch it on

1. At the source, under "Metadata", choose a set with fields for the AI, such as "WLO Basic" or one
   of your own. "Page data only" has none.
2. Choose "AI reads every page". Or choose "Rules for this website" and tick "AI fills what stays empty": then the AI
   only fills what the [rules](metadata.md#rules-for-a-website) do not find. Beside it you see what it costs, more or less, and to which
   address the texts of the pages are sent.
3. Enter the most that you want to spend. 5 USD are suggested. An empty field means that there is no
   limit.

Before the start you see the cost and the limit once more. If the pages have been read already, press
"Also with those that were read already", or later "Compute again".

## What AI may do

- It only fills empty fields. What your list, the page or you say goes first.
- For fields with a list it only chooses from that.
- The harvester takes a licence or an author only with evidence: the sentence of the page that says
  so. Press "Show in the text" at the page to read it.

While it reads for the fields, it can also check whether a page fits what you want. For that, tick
"Check while reading whether each page fits" on the card with the suggested pages before you press "Use
this selection". What may not fit is shown to you and stays out of the results until you decide. It checks pages that are
new or have changed, but not those that you have taken one by one. If you change what you want, its
doubts go away.

AI can be wrong. All its values have the origin "AI", and you find them under "Results" with "More
filters". Look at some of them and correct what is not right.

## Cost and limit

On the tab "Jobs" of the source you see how far AI has come, what it has cost so far and how many
fields it fills on average. "Exact figures" also has the cost of 1,000 pages. Read some 100 pages first: then you know
what the rest costs and whether you like the result.

The estimate before the start is a rough one. After the first answers it goes by your real figures.

- The limit counts each time you have pages read or computed again.
- If there is an agreement with the website for the source, only admins raise the limit. All others can
  have pages computed again, but only up to the limit of the source. If the source has none, they have
  to enter one themselves.
- "Time with pauses" counts from the start, also the time in which the AI was paused.
- The harvester does not ask about an unchanged page twice with the same settings.
- What a provider charges is on its bill in the end. If a connection breaks or an answer takes too
  long, it may charge for that all the same. The harvester does not hear of it and does not count it.
  So set a limit at the provider, too.

## When AI stops

It always says why, at the source and on the start page. Under "Sources", the source is then among
those that need you. What the AI has filled already stays.

| Reason | What helps |
|---|---|
| Your limit is reached | On the tab "Jobs" of the source enter a higher one and press "Go on". Or press "Stop" |
| The credit is used up | An admin adds credit at the provider. Then press "Go on" |
| The key is not accepted | An admin enters it again under "AI" |
| The provider has an error or cannot be reached | Wait a few minutes and press "Go on" |
| Many answers were useless | An admin chooses another model under "AI" |

## Compute again

If you have changed a set or the settings, you choose under "Compute again":

- **Empty fields:** AI only reads pages where something is missing.
- **Everything:** AI reads all pages that it has not read with the present settings yet.
- **Without AI only:** this costs nothing.

You first see how many requests there are and what they cost, more or less. For a single page there is
"Read again with AI" at the result.

## Privacy

If AI helps you with [rules](metadata.md#rules-for-a-website), only what was found at the places on the sample pages is sent, or the
words and your list. For filling fields it is more:

The text and the details of each page are sent to the address beside the tick, and nowhere else. Do not
switch AI on if the pages must not go there, for example since they have personal data. The key is
stored encrypted and is on no page and in no file. What the chat sends is in
[its guide](chat.md#what-is-sent-to-the-ai).
