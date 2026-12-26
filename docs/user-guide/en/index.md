# User guide

Deutsch: [Anleitung](../de/index.md)

The Harvester opens a website, reads the pages that you choose and gives you their texts or a table. You work
in your browser. Only the installation takes place on a server.

![The start page: at the top a field for the chat, beside it Read a list once and Create a source, below them Running now with three jobs and their buttons, and three boxes named Needs you, Has changed and Comes next](../images/en/start.webp)

## Which guide for what

Are you new here? Then begin with the first three, from top to bottom.

| You want to | Guide |
|---|---|
| Put the Harvester on a server, update it or back it up | [Install the harvester](install.md) |
| Get from the installation to a finished table in an hour | [The first hour](first-hour.md) |
| Connect the service that reads the pages | [Workers](workers.md) |
| Get the texts of a list of addresses, once | [Read a list once](sources.md#read-a-list-once) |
| Read a website, a part of it, a list or the results of a web search | [Harvest websites](sources.md) |
| Decide what you learn about every page | [Metadata](metadata.md) |
| Have empty fields filled in | [Fill empty fields with AI](llm.md) |
| Say in one sentence what you want | [The chat](chat.md) |
| Get what is new, once or every week | [Keep sources up to date](updates.md) |
| Repair something | [Help](help.md) |
| Check before version 1.0 that all works with a real AI and real websites | [The check before version 1.0](release-check.md) |

## Words

| Word | What it means |
|---|---|
| Order | Pages that are read once, so that you can download their texts |
| Source | A website, a list of addresses or a search of the web that you read again and again and keep up to date |
| Worker | The service that opens pages and gives back their text; its name is text-extraction |
| Job | Something that the Harvester does for a source or an order: find pages, read them, update, have AI choose pages or fill fields |
| Field | One detail about a page, such as the title; in the table it is a column |
| Set | The collection of fields that you get for every page of a source |
| Origin | Where a value comes from: the page, your list, the AI or a person |
| Metadata | All the details about a page together, without its text |
| Key | A long secret word with which one program proves to another that it may come in |
| Admin | A user who may also manage users, workers and the AI |
