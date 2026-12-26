# One-time orders, rules instead of AI, a denser interface

From the owner's test of 2026-12-26. His words, in short: not every user needs metadata, some only
collect pages as TXT or Markdown; not everybody wants the chat, some only hand in a CSV or JSON
with addresses; not every job is a source, a source is a set of addresses or a website that is
visited again and kept up to date, for example daily, weekly, monthly or yearly, with the updated
dataset ready; the interface is too big and clumsy, its arrangement mostly fits. Rules (selectors
and a mapping of values) are a cheaper alternative to metadata by AI, suggested by AI.

## A. One-time orders and sources

- A source row gets `purpose`: `once` or `keep` (migration; all that exist are `keep`). Everything
  below it stays the same table and code: an order is a source that nobody updates.
- **Navigation:** "Aufträge" (Orders) before "Quellen" (Sources). "Quellen" lists `keep` only,
  "Aufträge" `once` only. Statistics, search, chat and jobs name an order an order.
- **New order**, one page `/orders/new`, no steps: paste addresses, or upload CSV, JSON, XLSX, TXT.
  The column with the addresses is found; the question for the column comes only when that is
  not clear. Below, two choices with good defaults: format "Markdown" or "Nur Text"; metadata
  "Nur die Texte" (default) or "Auch Metadaten" (then the usual page of the metadata). One button
  "Lesen" starts at once. A whole website or an area can be an order, too (link to the known way,
  which then keeps `once`).
- **Result of an order:** the page shows progress and, as soon as something is there, large but
  few downloads: all texts as ZIP with one file per page (.md or .txt), all in one file, CSV, JSON.
  The known form with all options stays behind "Weitere Einstellungen".
- An order has no "Aktualisieren" in its head and no schedule. "Aktuell halten" turns it into a
  source and asks how often; the way back is in the settings of a source.
- **New source:** the last step asks "Wie oft aktualisieren?" with never (by hand), daily, weekly,
  monthly, yearly. Default: by hand; the cost line of the schedule is there when AI is on.
  `yearly` is new in `schedule` (day and month; 29 February is the 28th in other years).
- **Dataset kept up to date:** a source shows in its head when its dataset was last updated and when
  it will be next, and "Aktueller Datensatz": the stable link (feeds), created with one click, and
  a download of the state of now. It is ready after every update without a click.
- **Without metadata:** "Nur die Texte" is the first choice in the metadata step for sources, too;
  results, files and statistics then show no empty metadata columns. No AI, no question about it.
- **Start page:** beside the chat (or alone without AI) two plain doors: "Liste einmal lesen" and
  "Quelle anlegen". The chat is never the only way.
- The chat knows both: a wish that sounds like once makes an order; it asks only if unclear.

## B. Rules instead of AI

In the metadata of a source or an order, "Woher kommen die Angaben?": from the page's own data
alone; **rules for this website**; AI reads every page. With rules, "KI füllt, was leer bleibt" is
an extra tick, off by default.

1. **Find candidates, no AI:** 3 to 5 sample pages of different areas (the user may change them).
   No raw HTML is needed and no request leaves the harvester itself: the worker answers selectors.
   First `[class]`, `[id]`, `[itemprop]`, `meta[name]`, `meta[property]`, `time`, `dt`, `th`,
   `a[rel]` for their names; then up to 50 candidates per call for their values. Candidates whose
   text is the same on all samples, whose text is a whole article, or which only one sample has,
   are dropped or ranked last. Labels in `dt`/`th` give selectors by their label if the worker
   takes such selectors. Class names made by a machine (hashes) rank last.
2. **Assign, with AI if one is connected:** one call gets the candidates (selector, up to three
   values per sample) and the fields (name, description, whether it takes several, some labels of
   its list) and answers one candidate or none per field. Only offered candidates are accepted, so
   an answer cannot bring in another selector. Without AI the user assigns by hand from the same
   candidates; simple cases (h1 to title, author, date) are preset without AI.
3. **Check:** a table field, selector, what it finds on each sample page and what the field becomes,
   each row with keep/other candidate/own selector. Saving puts them into `source.selectors`.
4. **Read.** Rules need a reading; the page says so and offers it.
5. **Map values:** after reading, per field with a list, the values found that match no entry, with
   the number of pages. AI suggests an entry per value in one call per field and batch (labels
   only, never URIs; answers are checked against the list); the user confirms, changes, or says
   "weglassen". Without AI by hand. Stored with the source as `value_map` (field, folded value to
   the value of an entry or nothing), applied to what came from selectors, page data and files,
   never to AI answers or corrections by hand. Recomputing needs no new reading.
6. **Updates** use both without any AI call. New values without an entry are counted and shown at
   the source and under "Braucht dich". A rule that finds nothing any more on pages where it used
   to find something is shown, too (the website was rebuilt).

A copy of a source takes rules and map along. They can be exported and imported as JSON.

## C. Denser interface

The arrangement stays. Sizes follow the compact scale of Astryx (MIT, React, so only its measures):
text 14 px, small text 12 to 13 px, h1 20 px, h2 16 px; controls 32 px (small 28 px), 44 px only
for touch (`pointer: coarse`); space in steps of 4 px, cards 16 px inside and 16 px apart, header
48 px, radius 8 px and 6 px; table rows 36 to 40 px for one line; weight 600 instead of 700 for
buttons at 500. Contrast at least 4.5:1, targets at least 24 px, zoom to 200 % works.
