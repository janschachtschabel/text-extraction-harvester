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

## Where the information comes from

Beside the set, on a phone below it, you choose one of three ways. You can change it at any time.

| Way | What it is good for | What it costs |
|---|---|---|
| Only from the pages themselves | What websites say of themselves, such as title, author and date. What a page does not say stays empty | Nothing |
| Rules for this website | Websites on which every page looks alike. You settle once where something is | Nothing. Only if AI helps you to set them up, that costs a little once |
| AI reads every page | Fields that no page states, such as the subject | Something for every page, for updates too: [Fill empty fields with AI](llm.md) |

With rules you can also tick "AI fills what stays empty". It is off at first.

## Fill more fields

All of this is optional. You find it at the source under "Metadata".

- **Columns of your list:** if you have uploaded a list, you say which column goes into which field.
  If a column is called like a field, for example "Title", it is assigned already.
- **The same for all pages:** a value that is right for every page of the source, such as the
  publisher.

With "WLO Basic with extensions" you also choose the type of content. If all pages are events, choose
that. Otherwise the field for the type of content of each page decides.

## Rules for a website

Rules say where something is on the pages of a website, and what the words there mean. You settle that once.
After that every reading and every update works by itself, without AI. Choose "Rules for this website" and save;
the page with the rules opens.

### Where is what?

1. Press "Find places". The Harvester looks at some pages of the source. If you want others, enter them under
   "sample pages". If an AI is connected, it matches the places to the fields; take the tick away if you do not want
   that. You can leave the page and come back later.
2. Look through the table. Every row has a field, the place, what is there on the sample pages, and what becomes of it.
3. If something is wrong, choose another place from the menu. It shows what is there. "No place" leaves the field to what
   the page says of itself.
4. Look under "fields without a place" whether one of them is worth it, too.
5. Press "Save and go on". The last step before reading follows. At a source that you have already, the button is called
   "Save places".

![The rules of a made-up website: a row each for title, subject, education level and author, with the place in a menu, and beside it what is there on four sample pages](../images/en/rules.webp)

What a rule finds goes before what the page says of itself. So you can also replace a wrong value of the page, such as
the title. Where it finds nothing, the value of the page counts. Your list and values that are the same for all pages go
before the rules.

If pages have been read already, they do not have these values yet. Press "Read again" to get them.

If you know CSS selectors, open "Enter it yourself" below a place, for example `.author` or `h1 + p`.
For an attribute instead of the text write it behind that: `a.license @href`.

### Which words mean what?

Websites have words of their own: "Maths advanced" where your list says "Mathematics". Which ones, the Harvester only knows
after reading. Then they are on the same page below, the most frequent ones first.

1. Choose an entry of the list for each word. "Let AI make suggestions" fills in what it finds; it only gets the words
   and your list, and never the pages. You see before what it costs.
2. Tick "leave out" at words that mean nothing to you.
3. Press "Save". "Save and leave out the rest" also ends the question for all words that are still open here.

The results are computed again for that, without reading the pages. The meanings count for this source, for updates
too. Values of the AI and what you have entered by hand stay as they are.

### When the website changes

If an update brings new words, you see that at the source and on the start page under "Needs you". It says so, too, when a
rule finds nothing any more on many pages. Then the website has probably changed: press "Search for places again".

"Rules as a file" at the bottom saves the places and the meanings. You can take the file over at another source of the same kind.

## Where a value comes from

Open a page under "Results". Every value says its origin:

| Origin | What it means |
|---|---|
| from your list | A column of the list that you have uploaded |
| the same for all | A value that counts for all pages of the source |
| from the page | The page says so itself, mostly invisible, for search engines |
| place on the page | A rule has found it |
| AI | Artificial intelligence has read it in the text |
| by hand | Somebody has entered or corrected it |

If there are several values, the first one in this order counts. In a set of your own you can change
the order for every field. One exception: if a rule of the source has a place for a field, it
always goes before what the page says. What was entered by hand always counts.

Beside a value from a list you see its URI, small and shortened: the fixed web address that means exactly this value,
in every language and for every program. A Creative Commons licence has one as soon as its version is known. Values
whose URI nobody has entered have none; the Harvester does not make one up.

The Harvester does not guess. If a page has a word that the list does not know, the field stays empty,
and you read: "Found: 'Mathe LK'. The list does not know this." If more pages have the word,
say once [what it means](#which-words-mean-what). Nor does it use a licence that may
belong to a picture only; it tells you about it.

## Correct a value

1. Open the page under "Results" and press "Correct" at the value. With a mouse, the word
   shows up when you point at the line. At empty fields this is "Enter a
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
   With a mouse, they show up when you point at the line.
3. Click on a name. On the right you see the settings of this field in several parts. Change them and press "Save", which
   saves all parts at once.
4. Every group ends with a line for a new field. Enter a name and the kind of value and press Enter. The line stays open for the
   next field.
5. The pen beside a heading renames the group, the arrows move it, and the bin removes it; its fields stay. "Add a group"
   is at the end of the list.
6. Then choose the set at your source under "Metadata". If you are still setting up a source, there is a button for
   it at the top, or the menu "Use it for" if there are several.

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
