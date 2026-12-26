# Metadata

Deutsch: [Metadaten](../de/metadata.md)

Metadata are the details about a page: title, subject, educational level, licence and more. This guide
shows how you say which ones you get, and how you check and improve them.

## Choose a set

If you only need the texts, choose "Only the texts" under "What do you need?". Then there are no metadata, no set and no
AI, and your files have no empty columns. You can change this later.

A set is a collection of fields. You choose it in the third step of a new source, and later at the
source under "Metadata". The harvester brings three templates; your own sets stand before them in the choice.

| Set | What for |
|---|---|
| Page data only | What a page says itself, such as title, description and licence |
| WLO Basic | Also subject, type of content and more, as WirLernenOnline needs them. Good for learning resources |
| WLO Basic with extensions | Also fields of their own for events, persons, organisations and more |

A new source has the default set already, and you can choose another one. At first the default is "WLO
Basic". An admin [can change that](#what-admins-decide).

What a page does not say stays empty. AI can fill such fields; you switch it on at the source. How that
works and what it costs is in [Fill empty fields with AI](llm.md).

## Fill more fields

All of this is optional. You find it at the source under "Metadata".

- **Columns of your list:** if you have uploaded a list, you say which column goes into which field.
  If a column is called like a field, for example "Title", it is assigned already.
- **The same for all pages:** a value that is right for every page of the source, such as the
  publisher.
- **Places on the page:** for advanced users, see below.

With "WLO Basic with extensions" you also choose the type of content. If all pages are events, choose
that. Otherwise the field for the type of content of each page decides.

### A place on the page

When something is at the same place on all pages, the Harvester can take it from there. You describe
the place with a CSS selector. Your browser helps you: click on the text with the right mouse button
and then on "Inspect".

1. Under "Advanced" choose a field and press "Add".
2. Enter the selector, for example `.author` or `h1 + p`. If you want an attribute and not the text,
   enter it beside that, for example `href`.
3. Press "Test at this page". You see what is there and what becomes of it.
4. Save.

What the selector finds counts before what the page says itself. So you can also replace a wrong value
of the page, such as the title. Where it finds nothing, the value of the page counts. Your list and
values that are the same for all pages go before the selector.

Pages that have been read already do not have this value yet. Press "Read again" to get it.

## Where a value comes from

Open a page under "Results". Every value says its origin:

| Origin | What it means |
|---|---|
| from your list | A column of the list that you have uploaded |
| the same for all | A value that counts for all pages of the source |
| from the page | The page says so itself, mostly invisible, for search engines |
| place on the page | A selector has found it |
| AI | Artificial intelligence has read it in the text |
| by hand | Somebody has entered or corrected it |

If there are several values, the first one in this order counts. In a set of your own you can change
the order for every field. One exception: if you have entered a selector for a field at the source, it
always goes before what the page says. What was entered by hand always counts.

Beside a value from a list you see its URI, small and shortened: the fixed web address that means exactly this value,
in every language and for every program. A Creative Commons licence has one as soon as its version is known. Values
whose URI nobody has entered have none; the Harvester does not make one up.

The Harvester does not guess. If a page has a word that the list does not know, the field stays empty,
and you read: "Found: 'Mathe LK'. The list does not know this." Nor does it use a licence that may
belong to a picture only; it tells you about it.

## Correct a value

1. Open the page under "Results" and press "Correct" at the value. At empty fields this is "Enter a
   value"; you find them at the bottom under "fields are still empty". The text of the page stands beside it.
2. Change the value and press "Save". Where a long list belongs to the field, type the first letters and take a
   suggestion. You can enter the URI, too. If you save nothing, the field stays empty on purpose.

"Next" and "Previous" at the top lead through the pages of the list, with the filter that you have set there.

Your correction stays, even when the page is read again or the set changes. With "Take the correction
back" the earlier value counts again.

## Find pages by metadata

Under "Results", "More filters" helps you: which pages have no subject? Where was something
entered by hand? Which pages belong to Mathematics? The list shows as many important fields as there is room for, and
marks where a needed one is missing. Under "Choose columns" you take up to four fields
into the list.

## A set of your own

Under "Metadata" in the menu you see all sets in one table: your own ones first, then the templates. You see how many
fields each one has and which sources use it.

1. Press "Edit" at a set. At a template you get your own copy, and the template stays as it is.
2. On the left are the fields. Switch them on or off with the tick. Change the order with the arrows, or drag a field by
   the dots at its left, also into another group. The buttons at its right copy or delete it.
3. Click on a name. On the right you see the settings of this field in several parts. Change them and press "Save", which
   saves all parts at once.
4. Every group ends with a line for a new field. Enter a name and the kind of value and press Enter. The line stays open for the
   next field.
5. The pen beside a heading renames the group, the arrows move it, and the bin removes it; its fields stay. "Add a group"
   is at the end of the list.
6. Then choose the set at your source under "Metadata". If you are still setting up a source, there is a button for
   it at the top, at "Use it now for".

![The editor: at the top the name of the set, on the left the groups with their fields and the buttons for each, on the right the settings of the field Subject with its name, kind of value and list](../images/en/set.webp)

If you have changed a field and not saved it, the Harvester asks before you go on to another one. What you need less
often is under "Origin" and "More". "Open another set" at the top leads to your other sets.

"New set" at the top offers more ways: from a template, empty, or from a file: a set that you have saved here, or files
of the [schemata editor](https://github.com/janschachtschabel/schemata-editor). Take its whole export (zip) and choose
a version, or single schemas: `core.json` together with others, such as `event.json`, becomes a set with extensions.
What could not be taken over exactly is named above the new set. If an AI is connected, you can also
describe in words what you need. It then suggests the fields [in the chat](chat.md), where you can also have a set
changed.

Sets belong to everybody: whoever is logged in can use and change them. "Delete" removes a set of your own. If
sources still use it, the page names them, and you choose another set there first.

### What admins decide

On the page "Metadata" admins have two more buttons, under "More" at a set:

- **Use as the default for new sources:** every new source gets this set. Sources that are already there keep
  theirs. The AI stays switched off, so this costs nothing. Only admins can delete the default
  set; "Page data only" takes its place then.
- **Hide:** nobody can choose this template for a source any more, not even in the chat. Sources that use it
  keep it. "Show again" brings it back. The default cannot be hidden.

### When something changes

When you change a set or the metadata of a source, the results stay as they are at first. The source
then says how many were computed with older settings. Press "Compute again" when you are ready. The
pages are not read again for that.

## Lists of your own

Fields such as the subject take only values from a list. If a field is a "Choice from a list",
you see the values in its settings under "Values of the list". In a list of your own you change, move, add or remove them there. If
the list belongs to a template or other sets use it, too, take "Own copy for this field". For a new list choose "New
list of your own …" and write one value per line.

If you know the URI of a value, write it behind the word: `Mathematics | https://example.org/subject/maths`. That also
works for a word that is in the list already: it gets the URI. In a table to upload, the column is called `uri`. The
URI stands below every entry, and you change it under "More". The AI sees only the words.

If your table also has a column `id`, the id becomes the value in the file. An entry that is there already with its URI
as the value keeps that, also when you replace the old values: pages that were read have it already. The Harvester says
how many these are. If you want the new values all the same, call the column `value` and replace the old ones.

Under "Metadata" and "Lists" you see all of
them. Look for one by its name; the lists come in pages. You can copy and change the lists of the templates, or make one of your own, also from a file. A list from SkoHub (SKOS) works, too, as a JSON file or pasted;
if it has levels, all entries are below each other here. Enter other
ways to write an entry, such as "Maths" for "Mathematics". Then the Harvester knows these, too.

## Metadata in the files

All files have the metadata. The table has a column for every field. If two fields have the same name, the
second one gets a number: "Subject 2".

If the list of a field has URIs, they stand in a column of their own beside it: "Subject (URI)". The licence has one,
too. If you do not need them, switch them off under "More settings".

Under "More settings" you take in a column with the origin of each value, such as "Subject (origin)", or the
evidence of AI. For another program you choose identifiers instead of words there, and "Technical names" for the
columns: then they are called as in the set, with the template "WLO Basic" for example `ccm:taxonid` and
`ccm:taxonid__origin` or `ccm:taxonid__uri`, and all that the pages declare themselves is there, too. The JSON files always have the
technical names, and the URIs under `uris`. A stable link always gives the full table. A link from before there were
URIs stays as it was; create a new one to get them.
