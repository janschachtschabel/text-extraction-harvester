# Design pass

The owner (2026-12-26): the interface was too big and clumsy, its arrangement mostly fits; use the
unslop skill, check for yourself what good design looks like, and take Material Design 3 or Astryx
as orientation. The technique stays: Jinja, htmx, own CSS, no inline style, no new dependency.

Unslop's verdict is "light slop": no gradients, glows or emoji, but too many things ask for
attention at the same strength. So the palette, the font and the arrangement stay, and the pass
makes the interface quieter.

**Direction.** Product: collects the texts and data of websites and keeps them current, for people
who are no technicians. Character: calm, orderly, a little garden-like. World: a seed bank with
drawers and labels. Moment: the lists and the tree with their figures. Signature: the thin progress
line in the accent colour, the same wherever something is read or filled.

## Findings and rules

1. **Links shout.** Names, addresses, numbers, folds and actions are all underlined in the accent
   colour. Rule: underline only links inside running text. In rows and lists the name is a link in
   ink with weight 500, the address is muted, both underlined on hover and focus. Folds are quiet:
   a chevron and text, no underline.
2. **Labels in every row.** "Gelesen", "Neu", "Fertig" as filled pills say the usual thing loudly.
   Rule: the usual state is a small dot and muted text, only what needs somebody has a filled
   label. Never colour alone.
3. **Too many outlined buttons.** Rule (Material 3): one filled button per view; others are tonal
   (neutral surface, no border) or text buttons; destructive ones are text in the error colour until
   the confirmation. Inputs keep their 3:1 border, so fields and buttons no longer look alike.
4. **The head of a source** has five buttons, one of them ("Ergebnisse ansehen") doubles a tab.
   Rule: update, dataset, more, chat; the filled one only when it is the next step.
5. **Two active entries in the header**, page and language. Rule: language, account and logout go
   into one menu behind the user's name (a details element, works without script). Login and setup
   keep the languages visible.
6. **Side stripes on notices** go: a tonal surface, an icon of the set, text, and its action at the end.
7. **Forms in cards of the whole width** with emptiness in the middle, four filled buttons on
   "Einstellungen". Rule: form columns of at most 560 px that stand together; cards with one save
   each use tonal buttons; the danger zone is last, apart, one line each.
8. **Explaining texts:** a hint stays only if somebody would do something wrong without it. The
   others go or move behind an info sign that also works by keyboard and touch.
9. **Rows:** one height per list, hover and selected as surface steps (state layers of Material 3:
   8 % and 12 %), figures right-aligned with tabular numerals, actions in one column.
10. **Type:** 14 px body, 12 px small, 16 and 20 px headings; weights 400, 500 and 600 only for
    page titles. Sentence case.
11. **Surfaces:** page, card, raised (menus) as three steps; hairlines at 8 to 10 % of the ink; a
    card inside a card never has a border of its own. Radius 12 card, 8 control, 4 inside.
12. **Motion:** 120 to 160 ms for colour and opacity only, none with prefers-reduced-motion.
13. **Empty states** say in one line what comes here and have the one action.

Contrast at least 4.5:1 for text and 3:1 for fields and signs; focus rings stay; all works by
keyboard, without script and at 320 px.
