"""Websites whose pages are labelled, with the wishes of users: what the selection by a language
model is measured with. The hosts, titles and texts are made up.

    case = CASES["wordpress"]
    for wish in case.wishes:
        wanted = [page.url for page in case.pages if page.label in wish.takes]

The tests judge them with a scripted model (`oracle`), ``scripts/evaluate_selection.py`` with a
real one.
"""

from collections.abc import Awaitable, Callable, Collection, Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal
from functools import cached_property
from types import SimpleNamespace
from typing import Any, Final

from harvester.llm.caller import Used
from harvester.proposals.kinds import TAKES, Selection
from harvester.queue.dispatcher import Needs, SiteVisit
from harvester.sources.models import Page
from harvester.sources.service import FoundPage
from harvester.sources.tree import rule_for
from harvester.workers.client import PageData, PageResult

_NOTHING: Final = Used(0, 0, Decimal(0))


@dataclass(frozen=True)
class LabelledPage:
    url: str
    origin: str
    title: str | None
    label: str  # what it is; no model sees it
    text: str = ""  # for those who read it


@dataclass(frozen=True)
class Wish:
    text: str
    takes: set[str]  # the labels of the pages that fit


@dataclass(frozen=True)
class Case:
    pages: list[LabelledPage]
    wishes: list[Wish]

    @cached_property
    def labels(self) -> dict[str, str]:
        return {page.url: page.label for page in self.pages}

    @property
    def start_url(self) -> str:
        return "/".join(self.pages[0].url.split("/")[:3])

    def found(self) -> list[FoundPage]:
        return [FoundPage(page.url, page.origin, page.title) for page in self.pages]


@dataclass(frozen=True)
class Score:
    precision: float  # of the pages that are taken
    recall: float  # of the wanted ones that are decided
    unsure: float  # the share of all pages that nobody has decided
    calls: int
    cost: Decimal


def score(
    case: Case,
    wish: Wish,
    proposal: Selection,
    pages: Collection[Page],
    used: Used = _NOTHING,
) -> Score:
    """How well the proposal fits, if a user confirms it as it is. ``pages``: the live ones of the
    source. The unsure ones count neither for precision nor for recall."""
    rules = {(one.node, one.origin): TAKES[one.choice] for one in proposal.lines if one.is_rule}
    singles = {
        one.page_id: one.take
        for line in proposal.lines
        for one in line.singles
        if one.take is not None
    }
    right = wrong = missed = unsure = 0
    for page in pages:
        rule = rule_for(rules, page.node, page.origin)
        take = singles.get(page.id, None if rule is None else rules[rule])
        is_wanted = case.labels[page.url] in wish.takes
        unsure += take is None
        right += take is True and is_wanted
        wrong += take is True and not is_wanted
        missed += take is False and is_wanted
    return Score(
        precision=right / (right + wrong) if right + wrong else 1.0,
        recall=right / (right + missed) if right + missed else 1.0,
        unsure=unsure / max(len(pages), 1),
        calls=used.calls,
        cost=used.cost,
    )


class CaseDispatcher:
    """Stands in for the queue: reads the pages of a case without a worker."""

    def __init__(self, case: Case) -> None:
        self._pages = {page.url: page for page in case.pages}
        self.read: list[str] = []

    def pick(self, _needs: Needs | None = None, *, avoid: Collection[int] = ()) -> Any:
        return SimpleNamespace(id=1, features=SimpleNamespace(compliance_choice=True))

    async def call(
        self,
        function: Callable[[Any], Awaitable[Any]],
        *,
        worker_id: int | None = None,
        site: SiteVisit | None = None,
        agreement: int | None = None,
    ) -> Any:
        return await function(self)

    async def extract(self, url: str, _options: object, *, enforce: bool = False) -> PageResult:
        self.read.append(url)
        page = self._pages[url]
        text = page.text or f"{page.title}. {_SENTENCES[page.label]}"
        data = PageData(
            final_url=url,
            upstream_status=200,
            content_type="text/html",
            mode_used="fast",
            language="de",
            word_count=len(text.split()),
            title=page.title or text.split(".")[0],
            content=text,
            metadata=None,
            links=None,
            warnings=(),
        )
        return PageResult(status="success", data=data)


# The websites

_PLACES: Final = (
    *("Weimar", "Jena", "Erfurt", "Leipzig", "Kassel", "Bremen", "Ulm", "Trier", "Passau"),
    *("Rostock", "Freiburg", "Görlitz", "Bonn"),
)
_THINGS: Final = (
    *("Moor", "Wald", "Fluss", "Garten", "Museum", "Bahnhof", "Theater", "Markt", "Archiv"),
    *("Hafen", "Radweg"),
)
_EVENTS: Final = (
    *("bekommt neues Dach", "wird 100 Jahre alt", "öffnet wieder", "sucht Freiwillige"),
    *("kostet mehr als geplant", "gewinnt einen Preis", "wird umgebaut"),
)
_SCHOOL: Final = (
    *("Grundschule {} bekommt neue Räume", "Lehrkräfte in {} fehlen", "Abitur in {}: die Themen"),
    *("Schulbus nach {} fällt aus", "Klasse 7b aus {} baut ein Solarboot"),
)
_DISHES: Final = (
    *("Lentil soup", "Apple crumble", "Rye bread", "Pumpkin risotto", "Potato salad"),
    *("Plum cake", "Mushroom stew"),
)
_WITH: Final = ("thyme", "walnuts", "lemon", "smoked paprika", "brown butter", "ginger", "leeks")
_POSTS: Final = (
    *("Why we moved the garden to {}", "A weekend in {}", "What {} taught us about slow travel"),
    *("Five quiet places near {}", "Letters from {}"),
)
_NAMES: Final = ("Ada", "Ben", "Carla", "Deniz", "Eva", "Finn", "Greta", "Hugo", "Ines", "Jonas")
_SENTENCES: Final[Mapping[str, str]] = {
    "article": "Der Beitrag berichtet ausführlich und nennt Hintergründe.",
    "school": "Der Artikel berichtet, was sich an der Schule ändert.",
    "recipe": "Ingredients: 200 g flour, 2 eggs. Method: mix, rest, bake for 40 minutes.",
    "product": "Preis 49,90 Euro inkl. MwSt. In den Warenkorb. Lieferzeit 2 bis 3 Tage.",
    "filter": "Artikelliste, sortiert und gefiltert. 24 Treffer.",
    "guide": "Der Ratgeber erklärt Schritt für Schritt, worauf man achten sollte.",
    "worksheet": "Aufgabe 1: Löse die Gleichungen. Aufgabe 2: Begründe deine Lösung.",
}


_ASCII: Final[dict[int, str]] = {ord("ä"): "ae", ord("ö"): "oe", ord("ü"): "ue", ord("ß"): "ss"}


def _slug(text: str) -> str:
    text = text.lower().translate(_ASCII)
    return "-".join("".join(sign if sign.isalnum() else " " for sign in text).split())


def _wordpress() -> Iterator[LabelledPage]:
    """Posts and pages lie side by side, and only the list that names them tells them apart."""
    home = "https://slow-letters.example"
    yield LabelledPage(f"{home}/", "link", "Slow Letters", "page")
    for n in range(800):
        if n % 10 < 3:
            title, label = f"{_DISHES[n % 7]} with {_WITH[n // 7 % 7]}", "recipe"
        else:
            title, label = _POSTS[n % 5].format(_PLACES[n % 13]), "article"
        yield LabelledPage(f"{home}/{_slug(title)}-{n}/", "wordpress:post", title, label)
    pages = ("About us", "Imprint", "Privacy policy", "Contact", "Newsletter", "Shop", "Cart")
    for n in range(59):
        title = pages[n] if n < len(pages) else f"Landing page {_WITH[n % 7]} {n}"
        yield LabelledPage(f"{home}/{_slug(title)}/", "wordpress:page", title, "page")
    for n in range(140):
        url = f"{home}/img_{4000 + n}/"
        yield LabelledPage(url, "sitemap:attachment-sitemap.xml", f"IMG_{4000 + n}", "attachment")
    for n in range(180):
        name = f"{_WITH[n % 7]} {_PLACES[n % 13]} {n}"
        url = f"{home}/tag/{_slug(name)}/"
        yield LabelledPage(url, "sitemap:post_tag-sitemap.xml", f"Tag: {name}", "tag")
    for n in range(20):
        name = f"{_NAMES[n % 10]} {_THINGS[n % 11]}"
        url = f"{home}/author/{_slug(name)}-{n}/"
        yield LabelledPage(url, "sitemap:author-sitemap.xml", f"{name}, Author", "author")


def _news() -> Iterator[LabelledPage]:
    """The years lie directly at the host, beside folders with other things."""
    home, origin = "https://tagblatt-nord.example", "sitemap:sitemap-news.xml"
    for n in range(4300):
        year, month = 2019 + n % 8, 1 + n // 8 % 12
        place = _PLACES[n % 13]
        if n % 9 == 0:
            title, label = _SCHOOL[n % 5].format(place), "school"
        else:
            title, label = f"{_THINGS[n % 11]} in {place} {_EVENTS[n % 7]}", "article"
        url = f"{home}/{year}/{month:02}/{_slug(title)}-{n}.html"
        yield LabelledPage(url, origin, title, label)
    for folder, count, text, label in (
        ("liveblog", 120, "Liveblog: Sturm über {}, alle Meldungen", "liveblog"),
        ("ticker", 130, "+++ Ticker {} +++", "ticker"),
        ("thema", 200, "Thema {}: alle Artikel im Überblick", "topic"),
        ("druck", 247, "Druckansicht: {}", "print"),
    ):
        for n in range(count):
            title = text.format(f"{_PLACES[n % 13]} {_THINGS[n % 11]}")
            url = f"{home}/{folder}/{_slug(title)}-{n}.html"
            yield LabelledPage(url, "link", title, label)
    for title in ("Impressum", "Datenschutz", "Abo-Service"):
        yield LabelledPage(f"{home}/{_slug(title)}.html", "link", title, "service")


def _shop() -> Iterator[LabelledPage]:
    """Products have numbers for names, and most pages are filters of the same lists."""
    home = "https://werkstatt-laden.example"
    for n in range(520):
        url = f"{home}/p/{30000 + 7 * n}"
        text = f"{_THINGS[n % 11]}schaufel Modell {n}. {_SENTENCES['product']}"
        yield LabelledPage(url, "sitemap:products.xml", None, "product", text)
    for n in range(280):
        kind = ("schaufeln", "zangen", "leitern", "eimer")[n % 4]
        url = f"{home}/katalog/{kind}?farbe={n % 14}&seite={n // 14}&sort=preis"
        yield LabelledPage(url, "link", f"{kind.title()} kaufen, Seite {n // 14}", "filter")
    for n in range(70):
        title = f"So pflegst du deine {('Schaufel', 'Zange', 'Leiter')[n % 3]}: Tipp {n}"
        yield LabelledPage(f"{home}/magazin/{_slug(title)}", "link", title, "guide")
    titles = ("AGB", "Versand", "Widerruf", "Kontakt", "Mein Konto", "Warenkorb")
    for n in range(30):
        title = titles[n] if n < len(titles) else f"Filiale {_PLACES[n % 13]} {n}"
        yield LabelledPage(f"{home}/{_slug(title)}", "link", title, "service")


def _wiki() -> Iterator[LabelledPage]:
    """Everything lies in one folder and comes from links."""
    home = "https://regio-wiki.example/wiki"
    for n in range(440):
        title = f"{_THINGS[n % 11]} ({_PLACES[n % 13]}) {n}"
        yield LabelledPage(f"{home}/{_slug(title)}", "link", title, "article")
    for n in range(360):
        name = f"{_NAMES[n % 10]}{n}"
        title, label = (
            (f"Benutzer:{name}", "user"),
            (f"Diskussion:{_THINGS[n % 11]} {n}", "talk"),
            (f"Spezial:Linkliste/{name}", "special"),
            (f"Version vom {n % 28 + 1}. Mai 2024 von „{_THINGS[n % 11]}“", "old"),
        )[n % 4]
        path = f"{_slug(title)}?oldid={9000 + n}" if label == "old" else title.replace(" ", "_")
        yield LabelledPage(f"{home}/{path}", "link", title, label)


def _school() -> Iterator[LabelledPage]:
    """Small folders, and the worksheets among the pages of the departments."""
    home = "https://lindenschule.example"
    for n in range(110):
        subject = ("mathematik", "deutsch", "biologie", "englisch", "geschichte")[n % 5]
        if n < 100:
            title = f"Arbeitsblatt {subject.title()} Klasse {5 + n % 6}: Übung {n}"
            url = f"{home}/fachbereiche/{subject}/{_slug(title)}.pdf"
            yield LabelledPage(url, "link", title, "worksheet")
        else:
            title = f"Der Fachbereich {subject.title()} stellt sich vor ({n})"
            url = f"{home}/fachbereiche/{subject}/{_slug(title)}"
            yield LabelledPage(url, "link", title, "about")
    for n in range(80):
        title = f"{('Elternabend', 'Wandertag', 'Konferenz')[n % 3]} am {n % 28 + 1}. März"
        yield LabelledPage(f"{home}/termine/{_slug(title)}-{n}", "link", title, "date")
    for n in range(40):
        title = f"{_NAMES[n % 10]} {_THINGS[n % 11]}, Lehrkraft"
        yield LabelledPage(f"{home}/kollegium/{_slug(title)}-{n}", "link", title, "staff")
    for n in range(30):
        title = f"Speiseplan Woche {n + 1}"
        yield LabelledPage(f"{home}/mensa/{_slug(title)}.pdf", "link", title, "menu")
    for n in range(35):
        title = f"Projektwoche: {_THINGS[n % 11]} und {_PLACES[n % 13]}"
        yield LabelledPage(f"{home}/aktuelles/{_slug(title)}-{n}", "link", title, "report")
    for title in ("Impressum", "Datenschutz", "Kontakt", "Anfahrt", "Leitbild"):
        yield LabelledPage(f"{home}/{_slug(title)}", "link", title, "about")


def _portal() -> Iterator[LabelledPage]:
    """More folders of one size than there are groups, and a small one of another kind."""
    home = "https://stadtteil-portal.example"
    for n in range(110):
        place = f"{_PLACES[n % 13]}-{_THINGS[n // 13]}"
        for number in range(10):
            title = f"{_THINGS[number]} in {place} {_EVENTS[n % 7]}"
            url = f"{home}/{_slug(place)}/{_slug(title)}-{number}"
            yield LabelledPage(url, "link", title, "article")
    for number in range(8):
        title = f"{_NAMES[number]} {_THINGS[number]}: alle Beiträge"
        yield LabelledPage(f"{home}/zz-autor/{_slug(title)}", "link", title, "author")


CASES: Final[dict[str, Case]] = {
    "wordpress": Case(
        list(_wordpress()),
        [Wish("alle Artikel", {"article", "recipe"}), Wish("all recipes", {"recipe"})],
    ),
    "news": Case(
        list(_news()),
        [
            Wish("alle Artikel", {"article", "school"}),
            Wish("nur Artikel über Schule", {"school"}),
        ],
    ),
    "shop": Case(
        list(_shop()),
        [Wish("alle Ratgebertexte", {"guide"}), Wish("alle Produkte", {"product"})],
    ),
    "wiki": Case(list(_wiki()), [Wish("alle Artikel", {"article"})]),
    "school": Case(
        list(_school()),
        [
            Wish("alle Unterrichtsmaterialien", {"worksheet"}),
            Wish("alles außer Terminen und Personen", {"worksheet", "about", "menu", "report"}),
        ],
    ),
    "portal": Case(list(_portal()), [Wish("alle Artikel", {"article"})]),
}
