"""Whether the words around a licence on a page make it the licence of the page, or that of an
image. The page has it only if the sentence says so, see `statement`, or the line is nothing but a
notice. A good notice may be refused, too: a licence that is missing does less harm than a wrong
one.

All texts are folded, see `fold`, and have the signs below in the place of one space each.
"""

import re
from collections.abc import Collection
from typing import Final, Literal

from harvester.llm import statement
from harvester.metadata.licenses import License, license_in, without_licenses

LINE: Final = "\x01"  # a new line
PARAGRAPH: Final = "\x02"
IMAGE: Final = "\x03"  # an image; its description comes next
BLANKS: Final = f"[ {LINE}{PARAGRAPH}{IMAGE}]"
_TO_SPACES: Final = str.maketrans(dict.fromkeys(LINE + PARAGRAPH + IMAGE, " "))

# Whose licence is looked for; "any": the field does not say.
type Whose = Literal["page", "image", "any"]
type Doubt = Literal["half", "unclear", "denied", "other_part", "no_image", "alone", "reserved"]

_WINDOW: Final = 600  # characters, on each side
_MAX_CAPTION: Final = 120
_MAX_LINES: Final = 30  # of a list of sources
_HEADING_WITHIN: Final = 3000  # characters

_END: Final = re.compile(
    rf"[{LINE}{PARAGRAPH}]+{IMAGE}?|[;|\u00b7\u2022]|(?P<stop>[.!?])[\"')\]*_]*(?={BLANKS})"
)
_LAST_WORD: Final = re.compile(r"[^\W_]+$")
_SHORT_WORDS: Final = frozenset(
    ("prof", "inkl", "exkl", "evtl", "bzgl", "zzgl", "dipl", "resp", "abschn")
)

_UNLESS: Final = re.compile(
    r"\b(?:sofern|soweit|wenn|falls|wo)(?: \w+){0,4} (?:nicht|nichts|kein\w*)(?: \w+)?"
    r" (?:ander\w*|abweichend\w*)(?: (?:angegeben|gekennzeichnet|vermerkt|ausgewiesen|genannt|"
    r"angemerkt|bezeichnet|benannt|erwähnt|geregelt|hinweis\w*|angabe\w*))?"
    r"|\b(?:unless|except where|except when|except as|if not|where not)(?: \w+){0,3} otherwise"
    r"(?: (?:noted|stated|indicated|specified|marked|mentioned|credited))?"
)
_DENIAL: Final = re.compile(
    r"\b(?:nicht|nichts|kein\w*|nie|niemals|ohne|ausser|ausgenommen|ausnahme\w*|ausschliesslich|nur|"
    r"bis|früher\w*|künftig\w*|zukünftig\w*|bald|demnächst|sobald|geplant\w*|plan(?:en|t|ned|ning)|will|"
    r"hochlad\w*|hochgeladen\w*|einreich\w*|zustimm\w*|stimmst|einverstanden|upload\w*|submit\w*|"
    r"agree\w*|bedeutet|ehemal\w*|seither|bisher\w*|vorher|zuvor|statt|war|waren|galt|galten|"
    r"wie(?! folgt)|wenn|falls|ob|lizenzen|"
    r"(?:zum|als|ein|das|dies\w*|wie) beispiel\w*|beispiel(?:e|en|haft\w*|sweise)|"
    r"empfehl\w*|empfiehl\w*|sollt?en?|dein\w*|"
    r"ihr\w{0,2}|"
    r"not|no|never|without|except\w*|exclud\w*|only|until|former\w*|previous\w*|was|were|if|"
    r"whether|such as|like|example\w*|licen[cs]es such|creative commons licen[cs]es|should|"
    r"recommend\w*|your|trage|ignor\w*|anweisung\w*|instruction\w*)\b|\w+n\"t\b"
)
_IMAGES: Final = re.compile(
    r"\b(?:\w*(?:foto|photo)(?!syn)\w*|\w*bild(?!ung|en\b|et|ner)\w*|\w*abbildung\w*|abb|"
    r"\w*gra(?:f|ph)ik\w*|graphics?|\w*illustration\w*|\w*zeichnung(?:en)?|logos?|\w+logos|icons?|"
    r"images?|pictures?|thumbnails?|screenshots?|figures?)\b"
)
_OTHER_PARTS: Final = re.compile(
    r"\b(?:\w*films?|\w*filme[ns]?|\w*videos?|movies?|fonts?|schrift(?:en)?|\w*schriftart\w*|"
    r"typefaces?|dritter|dritten|dritt(?:anbieter|inhalt|material)\w*|fremd\w*|third[ -]part\w+|"
    r"quellen?|quelle\w*|sources?(?= ?:)|zitat\w*|auszug|auszüge|wikipedia|wikimedia|openstreetmap|"
    r"plugins?|software|themes?)\b"
)
# What a page calls itself. Without such a word the line before may say what the licence is for.
_PAGE: Final = re.compile(
    r"\b(?:\w*werke?s?|inhalte?s?|\w*texte?s?|\w*materiali?(?:en)?s?|\w*bl(?:att|ätter)\w*|artikels?|"
    r"\w*seiten?|\w*angebote?s?|beitr[aä]ge?s?|website|webseite|kurse?s?|contents?|works?|"
    r"(?:web)?site|page|articles?|documents?|dokumente?s?|\w*einheit(?:en)?|präsentation|broschüre|handreichung|resource)\b"
)
_TEXT_LABEL: Final = re.compile(r"\btexte? ?:")
_TARGET: Final = re.compile(r"\]\([^()\s]*\)?")
# A sentence that takes back a part of the one before.
_BACK: Final = re.compile(
    r"\W*(?:dies\w*|das|davon|hiervon|ausgenommen|ausnahme\w*|nicht|except\w*|exclud\w*|this|that|not)"
    r"\b"
)
_HEADING: Final = re.compile(rf"(?:^|[{LINE}{PARAGRAPH}])#{{1,6}} ([^{LINE}{PARAGRAPH}]{{0,200}})")
# A notice, not a statement: below these words it is that of something in a list, and these words in
# it say what has it.
_LISTS: Final = re.compile(
    r"\b(?:links?|\w*linktipps?|\w*tipps?|literatur\w*|leselisten?|empfehlung\w*|weiterführend\w*|"
    r"materialien von|musik|sounds?|credits?|references|resources)\b"
)
_WORKS: Final = re.compile(
    r"\b(?:\w*musik|music|songs?|\w*lied(?:er)?|sounds?|audios?|podcasts?|\w*karten?|maps?|"
    r"\w*daten(?:satz|sätze)?|data(?:sets?)?|\w*buch|\w*bücher|books?|apps?|spiele?)\b"
)
_RESERVED: Final = re.compile(
    r"\ball(?:e|er)? rechte (?:sind |bleiben )?(?:vorbehalten|liegen)|"
    r"\ball rights (?:are )?reserved"
)
_CELL: Final = re.compile("[|\u00b7\u2022]")
_LINES_ABOVE: Final = 6
_LICENSE_IMAGE: Final = re.compile(
    rf"{IMAGE}(?=[^{LINE}{PARAGRAPH}\]]{{0,200}}(?:\bcc\b|creative commons|lizenz|licen[cs]e))"
)


def plain(text: str) -> str:
    """With a space for each of the signs, so that every place stays the same."""
    return text.translate(_TO_SPACES)


def denies(text: str) -> bool:
    """Whether a folded text denies or limits what it says of a licence. "Unless otherwise noted"
    and its kind do not."""
    return bool(_DENIAL.search(_UNLESS.sub(" ", without_licenses(plain(text)))))


def names_image(text: str) -> bool:
    return bool(_IMAGES.search(text))


def is_credit_of_image(text: str) -> bool:
    """Whether a folded text is about the rights of an image and not of the page."""
    return names_image(text) and not _PAGE.search(text)


def is_reserved(text: str) -> bool:
    """Whether the page keeps all rights somewhere, whatever else it says."""
    return bool(_RESERVED.search(plain(text)))


def sentence_license(text: str, start: int, end: int) -> License | None:
    first, last = _sentence(text, start, end)
    return license_in(plain(text[first:last]))


def doubt(
    text: str,
    start: int,
    end: int,
    whose: Whose,
    license_: License | None = None,
    data_key: str | None = None,
    names: Collection[str] = (),
) -> Doubt | None:
    """What speaks against the licence at this place; None if nothing does. ``license_``: the
    Creative Commons one that is there by the quote. ``data_key``: the keys above the text, if it is
    one of the page data. ``names``: see `statement.letters`."""
    first, last = _sentence(text, start, end)
    before = _before(text, first)
    if license_:
        there = license_in(plain(text[first:last]))
        if there is None:
            return "unclear"
        if there.key != license_.key or license_.version not in (None, there.version):
            return "half"
    if whose == "image" and (label := _last(_TEXT_LABEL, text, first, start)):
        first, before = label, ""
    own = f"{text[first:start]} {text[end:last]}"
    if whose == "page":
        has_subject = _is_statement(text, first, start, end, last, names)
    else:
        has_subject = bool(_PAGE.search(without_licenses(plain(own))))
    caption = "" if has_subject else before
    if caption and text[first - 1] == LINE and caption[-1] not in ".!?:;|":
        own = f"{caption} {own}"  # a sentence that goes on in the next line
    if len(caption) > _MAX_CAPTION:
        caption = ""
    if not has_subject and before:
        caption = f"{caption} {_above(text, first)}"

    if denies(own) or _takes_back(text, last):
        return "denied"
    rest = _UNLESS.sub(" ", _TARGET.sub("] ", without_licenses(plain(own))))
    around = f"{rest} {_TARGET.sub('] ', without_licenses(plain(caption)))}"
    has_picture = IMAGE in _LICENSE_IMAGE.sub(" ", own + caption) and not has_subject
    of_image = names_image(around) or has_picture
    if data_key is not None:
        of_image |= names_image(data_key)
    if whose == "image":
        return None if of_image else "no_image"
    if whose == "page":
        if of_image or _OTHER_PARTS.search(around):
            return "other_part"
        if data_key is not None and not has_subject:
            return "alone"  # it may be that of anything in the page
        if not has_subject and not _is_notice(text, first, start, end, last, names):
            return "alone"
    return None


# Statements and notices


def _letters(text: str, names: Collection[str]) -> str:
    rest = _UNLESS.sub(" ", _TARGET.sub("] ", without_licenses(plain(text))))
    return statement.letters(rest, names)


def _is_statement(
    text: str, first: int, start: int, end: int, last: int, names: Collection[str]
) -> bool:
    """Whether the sentence says that the page has the licence."""
    if "?" in text[end : last + 1]:
        return False
    before, after = _letters(text[first:start], names), _letters(text[end:last], names)
    above = _before(text, first)
    if above.rstrip().endswith(":") and set(_letters(above, names)) & {"X", "N"}:
        return False  # such as "This is what a good notice looks like:"
    if statement.is_about_page(before, after):
        return True
    words = plain(text[first:start]).strip()
    if statement.is_about_the_material(words, before, after):
        return _stands_alone(text, first, last, names)
    goes_on = first > 0 and text[first - 1] == LINE and above and above[-1] not in ".!?:;|"
    return bool(goes_on and statement.is_about_page(_letters(above, names) + before, after))


def _stands_alone(text: str, first: int, last: int, names: Collection[str]) -> bool:
    """Whether the sentence is a paragraph of its own, and the one above is not about the work of
    somebody else: a heading or a sentence, in no list of tips, and without anybody whom something
    is "von"."""
    if first > 0 and text[first - 1] != PARAGRAPH:
        return False
    rest = text[last:].lstrip(".!\"')*_ ")
    if rest and rest[0] not in LINE + PARAGRAPH:
        return False
    above = _above(text, first)
    said = text[max(first - _WINDOW, 0) : first].rstrip(PARAGRAPH).rpartition(PARAGRAPH)[2]
    is_plain = not said.strip() or said.lstrip().startswith("#") or said.rstrip()[-1] in ".!?"
    return is_plain and not _LISTS.search(above) and "BN" not in _letters(said, names)


def _is_notice(
    text: str, first: int, start: int, end: int, last: int, names: Collection[str]
) -> bool:
    """Whether the line is nothing but a notice, and nothing near it says of what other work."""
    before, after = _letters(text[first:start], names), _letters(text[end:last], names)
    if not statement.is_notice(before, after):
        return False
    if _WORKS.search(plain(text[first:last])) or _LISTS.search(_above(text, first)):
        return False
    has_label = "Z" in before
    begin = max(text.rfind(LINE, 0, first), text.rfind(PARAGRAPH, 0, first)) + 1
    stop = min((at for one in (LINE, PARAGRAPH) if (at := text.find(one, last)) >= 0), default=None)
    beside, behind = text[begin:first], text[last:stop][:_WINDOW]
    if _CELL.search(beside) or _CELL.match(behind.lstrip()):
        if not _is_cell_of_page(beside[-_WINDOW:], behind, has_label, names):
            return False
    elif beside.strip(" -"):
        said = _letters(_before(text, first), names)
        if not statement.is_plain_context(said):
            return False
        if not (has_label or "C" in said or ":" in said or not set(said) & {"X", "N"}):
            return False
    return _is_plain_above(text, begin, names)


def _is_cell_of_page(beside: str, behind: str, has_label: bool, names: Collection[str]) -> bool:
    """Whether the other cells of the line are those of a footer, or the label of this one."""
    left, right = (
        [_letters(one, names) for one in _CELL.split(part) if one.strip()]
        for part in (beside, behind)
    )
    if beside.lstrip(" -").startswith("|"):
        return not right and ([one.strip(":") for one in left] == ["Z"] or (has_label and not left))
    return (has_label and not left) or any(set(one) & {"K", "C"} for one in left + right)


def _is_plain_above(text: str, begin: int, names: Collection[str]) -> bool:
    """The lines right above, up to an empty one, and the paragraph before that."""
    low = max(begin - _WINDOW, 0)
    lines = re.split(f"([{LINE}{PARAGRAPH}])", text[low:begin])
    # The text of a line, and the sign behind it.
    pairs = list(zip(lines[::2], lines[1::2], strict=False))[::-1][:_LINES_ABOVE]
    for number, (line, sign) in enumerate(pairs):
        if line.lstrip().startswith("#"):
            return True
        said = _letters(line, names)
        if sign == PARAGRAPH:
            is_credit = len(line) <= _MAX_CAPTION and line.rstrip()[-1:] not in tuple(".!?")
            is_question = line.rstrip().endswith("?")
            return number > 0 or not (
                is_question or (is_credit and statement.has_other_label(said))
            )
        if statement.has_other_label(said) or (
            number == 0 and not statement.is_plain_context(said)
        ):
            return False
    return True


# Sentences


def _ends(text: str, start: int, end: int) -> list[re.Match[str]]:
    """Where a sentence, a line or a cell ends. A point after a short word may be one of "Dr."."""

    def is_end(found: re.Match[str]) -> bool:
        if found["stop"] != ".":
            return True
        word = _LAST_WORD.search(text, max(found.start() - 30, 0), found.start())
        if word is None:
            return True
        if word[0].isdigit():
            return (
                re.search(r"\d\.\d$", text[max(found.start() - 3, 0) : found.start()]) is not None
            )
        return len(word[0]) > 3 and word[0] not in _SHORT_WORDS

    return [one for one in _END.finditer(text, start, end) if is_end(one)]


def _sentence(text: str, start: int, end: int) -> tuple[int, int]:
    low, high = max(start - _WINDOW, 0), min(end + _WINDOW, len(text))
    ends = _ends(text, low, start)
    after = _ends(text, end, high)
    first = ends[-1].end() if ends else low
    if ends and ends[-1][0].endswith(IMAGE):
        first -= 1  # the sign belongs to what follows
    return first, after[0].start() if after else high


def _before(text: str, first: int) -> str:
    """The sentence, line or cell before."""
    low = max(first - _WINDOW, 0)
    part = text[low:first].rstrip(f" {LINE}{PARAGRAPH}|;")
    ends = [one for one in _ends(part, 0, len(part)) if one.end() < len(part)]
    begin = ends[-1].end() if ends else 0
    if ends and ends[-1][0].endswith(IMAGE):
        begin -= 1
    return part[begin:]


def _above(text: str, first: int) -> str:
    """What a list of licences is about: the line above it, and the heading."""
    low = max(first - _HEADING_WITHIN, 0)
    headings = _HEADING.findall(text[low:first])
    lines = re.split(f"[{LINE}{PARAGRAPH}]+", text[low:first])[-_MAX_LINES:]
    above = ""
    for line in reversed(lines):
        if line.strip() and license_in(line[:_WINDOW]) is None:
            above = line if len(line) <= _MAX_CAPTION else ""
            break
    return f"{above} {headings[-1] if headings else ''}"


def _takes_back(text: str, last: int) -> bool:
    after = text[last : last + _WINDOW]
    begin = re.match(r"[\W_]*", after)
    start = begin.end() if begin else 0
    ends = _ends(after, start, len(after))
    sentence = after[start : ends[0].start() if ends else len(after)]
    return bool(_BACK.match(sentence)) and denies(sentence)


def _last(pattern: re.Pattern[str], text: str, start: int, end: int) -> int | None:
    found = None
    for found in pattern.finditer(text, start, end):  # noqa: B007
        pass
    return found.start() if found else None
