"""Whether a sentence says that a licence is that of the page it stands on.

It is judged by what may count: the sentence has the page, its content, a text or a material as
what is licensed, with words such as "dieses" or "alle", or the line is nothing but a notice about
a licence. Every other word in the wrong place makes it say something else, so there it counts for
nothing: a notice that is missed does less harm than the licence of another work.

Each word becomes a letter that says what it may be, and the patterns below look at the letters.
All texts are folded.
"""

import re
from collections.abc import Collection
from typing import Final

# D: this one; E: all of them; A: articles; J: what may stand before a noun; P: the page or a
# material; T: its text or content; F: verbs; W: other words of such notices; Z: "licence" as a
# label; O: who has made it; K: the footer of a website; U: under; G: for; B: by; R: in, on; C: the
# sign of a copyright; Y: a year; N: a name; X: anything else.
_WORDS: Final[tuple[tuple[str, str], ...]] = (
    ("D", r"dies(?:e[rsmn]?)?|unser(?:e[rsmn]?)?|this|these|our|vorliegende[rsmn]?"),
    ("E", r"alle[rsmn]?|sämtliche[rsmn]?|gesamte[rsmn]?|all|entire|whole"),
    ("A", r"der|die|das|dem|den|des|the"),
    (
        "J",
        r"frei(?:e[rsmn]?)?|kostenlose[rsmn]?|eigene[rsmn]?|digitale[rsmn]?|original|hier|free|"
        r"bereitgestellte[rsmn]?|veröffentlichte[rsmn]?|angebotene[rsmn]?|lehr|lern|own",
    ),
    (
        "T",
        r"(?:lern|sach|info|web)?texte?[ns]?|inhalte?[ns]?|(?:web)?seiteninhalte?[ns]?|contents?",
    ),
    (
        "P",
        r"werke?[ns]?|works?|(?:web|internet|home|haupt|themen|start|unter)?seiten?|websites?|webpages?|sites?|pages?|blogs?|wikis?|"
        r"(?:(?:unterrichts|lehr|lern|bildungs|arbeits|schul|kurs|informations|info|oer)*)"
        r"materiali?(?:en)?s?|materials?|(?:arbeits|aufgaben|übungs|merk|info|lern)bl(?:att|ätter)"
        r"(?:e?s|n)?|worksheets?|(?:blog)?artikels?|articles?|(?:blog)?beitr(?:ag|äge)(?:e?s|n)?|"
        r"(?:blog)?posts?|kurse?[ns]?|courses?|dokumente?[ns]?|documents?|angebote?[ns]?|"
        r"(?:web|internet|online|bildungs|lern)angebote?[ns]?|\w*einheit(?:en)?|präsentation(?:en)?|"
        r"broschüren?|handreichung(?:en)?|resources?|lessons?",
    ),
    (
        "F",
        r"ist|sind|steht|stehen|wird|werden|wurde|wurden|is|are|darf|dürfen|kann|können|may|can|gilt|gelten|"
        r"stelle|stellen|veröffentliche|veröffentlichen|lizenziere|lizenzieren|publish",
    ),
    (
        "Z",
        r"lizenz|lizenzhinweise?|lizenzangabe|lizenzvertrag|nutzungslizenz|nutzungsrechte|"
        r"li[cz]en[cs]e|licen[cs]ing|copyright",
    ),
    (
        "O",
        r"autor(?:in|en|innen)?|authors?|urheber(?:in|innen)?|verfasser(?:in|innen)?|creators?|"
        r"herausgeber(?:in|innen)?|redaktion|name|namensnennung|attribution|stand|datum|date|"
        r"titel|title|thema|fach|klassen?(?:stufen?)?|jahrgang\w*|schulform|schulstufe|sprache",
    ),
    (
        "K",
        r"impressum|datenschutz\w*|kontakt|startseite|home|sitemap|imprint|privacy|contact|about|"
        r"agb|nutzungsbedingungen|barrierefreiheit|login|anmelden|legal",
    ),
    ("U", r"unter|under"),
    ("G", r"für|for"),
    ("B", r"von|by|vom"),
    ("R", r"auf|in|im|on|of|at"),
    ("C", r"©|\(c\)"),
    ("Y", r"(?:19|20)\d\d"),
    (
        "W",
        r"cc|creative|commons|international|generic|unported|public|domain|lizenziert|lizensiert|"
        r"licen[cs]ed|veröffentlicht|published|released|verfügbar|available|freigegeben|gemeinfrei|"
        r"distributed|terms|access|erlaubt|ausdrücklich|weiternutzung|nutzung|nutzbar|nutzen|verwendung|verwendet|genutzt|"
        r"used?|re-?used?|shared|geteilt|weiterverwendet|bearbeitet|to|zur|zum|zu|"
        r"einer|einem|eine|ein|an?|als|as|oer|offen|offene[rsmn]?|open|bedingungen|"
        r"conditions|gemäss|nach|according|mit|with|und|and|sowie|oder|or|dessen|deren|its|s|"
        r"hiermit|hereby|wir|ich|we|i|folgende[rsmn]?|following|verfügung|bereit|gestellt|"
        r"hinweis\w*|note|alles|everything|et|al|deutschland|germany|österreich|schweiz|de|at|ch|&|\d\.\d",
    ),
)
_TOKEN: Final = re.compile(
    r"\(c\)|\d\.\d|re-use\w*|[^\W_]+(?:[.@-][^\W\d_]{2,})*\.[^\W\d_]{2,}\b|\w+|[^\w\s]"
)
_KIND: Final = re.compile("|".join(f"(?P<{letter}>{words})" for letter, words in _WORDS))
_SILENT: Final = frozenset("*_#>[]\\+~=…")
_SIGNS: Final = frozenset(',;:-"()|/.!?')

_NOUN: Final = "J*[PT]+"
_PLACE: Final = f"(?:R[DEA]*{_NOUN}|[DE]+{_NOUN}|A{_NOUN})"  # "auf dieser Seite", "dieser Seite"
_TITLE: Final = '(?:"[^"]{1,40}")'
_NAME: Final = "N(?:N|-N|,N|WN){0,5}"
_STRONG: Final = (
    rf"(?:A?D+{_NOUN}{_TITLE}?{_PLACE}*(?:B{_NAME})?"
    rf"|DFW*[PT]+"  # "This is an open access article"
    rf"|A?E+[DA]?{_NOUN}{_PLACE}*(?!B)"
    rf"|A?{_NOUN}{_PLACE}+(?!B))"
)
# "Der Text", "Content". No "Material von Anna Müller": nothing tells a person from a website.
_WEAK: Final = r"A?J*T+(?!B)"
_MAKER: Final = r"CY?(?:-Y)?B?(?:N|-|&|G|A|R|P|W|,(?=N))*Y?"  # "© 2024 Anna Müller"
_LEAD: Final = rf"(?:{_MAKER}[,:\-.])?[WFZJYEAG,:\-\"(]*?(?<![RUB])"
_BETWEEN: Final = r"(?:(?!,A)[PTDEAJWFRUGZ,:\-\"()])*"
_BEFORE: Final = re.compile(rf"{_LEAD}(?:{_STRONG}|{_WEAK})(?P<between>{_BETWEEN})")
_NO_VERB: Final = re.compile(r"[WZJPT]*[.!)\"]*(?:[,(:\-](?!A).*)?")

_OPEN: Final = re.compile(r"[WFZUJAG,:\-\"(]*")  # "Unter ... stehen alle Inhalte"
_BEHIND: Final = re.compile(rf"[WFZUG,:\-\")]*{_STRONG}[WFZUJRPTDEA,.:\-()\"]*")

# "Die Unterrichtseinheit": only one, and only where nothing else may be meant.
_THE_MATERIAL: Final = re.compile(
    r"(?:die|das) (?:\w*einheit|\w*material|(?:arbeits|aufgaben|übungs|merk|info|lern)blatt|"
    r"präsentation|handreichung|broschüre) (?:steht|ist|wurde|wird)\b"
)
_ITS_LICENCE: Final = re.compile(r"APF[WUAZ]*")

_NOTICE: Final = re.compile(rf"-?(?:{_MAKER}[,:\-.(]?)?[ZWUAJ:,\-\"(]*")
_BY_WHOM: Final = re.compile(
    rf"[ZWJU]*(?:[,:\-(/]*(?:C|Y|O|:|/|-|B|G)*{_NAME}(?:[N,\-&BGYO:W\"]*)\)?|[,\-(]*CY?\)?)?[.!)\"]*"
)
_ONE_WORD: Final = re.compile(r"[ZWJU]*N[.!)\"]*")
_LABEL: Final = re.compile(r"[^:]{0,40}?([A-Z])\)?:")


def letters(text: str, names: Collection[str]) -> str:
    """``names``: the folded words that the page writes with a capital letter only."""
    found = []
    for word in _TOKEN.findall(text):
        if kind := _KIND.fullmatch(word):
            assert kind.lastgroup  # noqa: S101 - each pattern has a name
            found.append(kind.lastgroup)
        elif not re.match(r"\w", word):
            found.append("" if word in _SILENT else word if word in _SIGNS else "X")
        else:
            found.append("N" if word in names or "." in word else "X")
    return "".join(found)


def is_about_page(before: str, after: str) -> bool:
    """Whether what stands before and behind the licence says that the page has it."""
    if found := _BEFORE.fullmatch(before):
        between = found["between"]
        if "F" in before or ":" in between:
            return True
        return bool(_NO_VERB.fullmatch(after))
    has_verb = "F" in before + after or "G" in after
    return has_verb and bool(_OPEN.fullmatch(before) and _BEHIND.fullmatch(after))


def is_about_the_material(words: str, before: str, after: str) -> bool:
    """Whether a sentence such as "Das Arbeitsblatt steht unter ..." says nothing else. ``words``:
    its text up to the licence. What it means depends on what stands around it."""
    return bool(
        _THE_MATERIAL.match(words) and _ITS_LICENCE.fullmatch(before) and not after.strip("WZ.!")
    )


def is_notice(before: str, after: str) -> bool:
    """Whether they are nothing but a notice, such as "Lizenz: ..., Anna Müller"."""
    if not _NOTICE.fullmatch(before) or not _BY_WHOM.fullmatch(after):
        return False
    if before.startswith("-") and "Z" not in before:  # an item of a list, of whatever
        return False
    return bool(before.strip("-")) or not _ONE_WORD.fullmatch(after)


def is_plain_context(line: str) -> bool:
    """Whether a short line above or beside a notice does not name another work: it is about the
    page itself, or a sentence of its text."""
    if not line.strip("-|"):
        return True
    if label := _LABEL.match(line):
        return label[1] in "ZOTKWC"
    return line[-1:] in (".", "!", "?") or not set(line) & {"X", "N"} or "C" in line or "K" in line


def has_other_label(line: str) -> bool:
    """Whether the line begins with a word such as "Musik:"."""
    label = _LABEL.match(line)
    return label is not None and label[1] not in "ZOTKWCP"
