"""What becomes of the items of a site structure."""

from typing import Any

import pytest

from fakes.site import Entry, FakePage, FakeSite, crawl
from harvester.sources.service import FoundPage
from harvester.sources.site import Collector, crawl_start
from harvester.workers.client import JobItem, SiteOptions

HOME = "https://www.example.org/"
SITEMAP = f"{HOME}sitemap.xml"


def items_of(site: FakeSite, start: str = HOME, **options: Any) -> list[JobItem]:
    """The items of the job as the client reads them."""
    given = {"depth": 5, "max_pages": 1000} | options
    fields = SiteOptions(**given).payload(crawl_start(start), enforce=True)
    return [
        JobItem.model_validate(
            {
                "index": index,
                "url": item.url,
                "state": "done",
                "result": {
                    "status": "failed" if item.error else "success",
                    "data": {
                        "upstream_status": None,
                        "content_type": None,
                        "mode_used": "fast",
                        "metadata": None,
                        "links": None,
                    }
                    | item.data,
                    "error": item.error and {"code": item.error, "message": "No."},
                },
            }
        )
        for index, item in enumerate(crawl(site, fields))
    ]


def found(pages: list[FoundPage]) -> dict[str, FoundPage]:
    """What is stored in the end: the last word on every address."""
    return {page.url: page for page in pages}


def test_pages_come_from_links_and_from_the_pages_themselves() -> None:
    collector = Collector(HOME, "host")
    site = FakeSite(
        {
            HOME: FakePage(
                "Home",
                [
                    (f"{HOME}a", "Read more about a"),
                    (f"{HOME}secret", "Secret"),
                    (f"{HOME}paper.pdf", "Paper"),
                    ("https://other.example/", "Other"),
                    ("https://other.example/x.pdf", "Other file"),
                ],
            ),
            f"{HOME}a": FakePage("A", [(HOME, "Home page of ours"), (f"{HOME}gone", "Gone")]),
        },
        blocked=[f"{HOME}secret"],
    )
    pages = found(collector.take(items_of(site)))

    assert {url: (page.origin, page.title) for url, page in pages.items()} == {
        HOME: ("link", "Home"),  # its own title and not the longer one of the link
        f"{HOME}a": ("link", "A"),
        f"{HOME}paper.pdf": ("link", "Paper"),
        f"{HOME}gone": ("link", "Gone"),
    }
    assert (collector.found, collector.outside, collector.blocked) == (4, 2, 1)
    assert collector.problem is None


@pytest.mark.parametrize(
    ("options", "warnings"),
    [
        ({"depth": 0}, []),
        ({"max_pages": 1}, ["max_pages_reached"]),
    ],
)
def test_links_that_were_not_followed_count(options: Any, warnings: list[str]) -> None:
    collector = Collector(HOME, "host")
    site = FakeSite({HOME: FakePage("Home", [(f"{HOME}a", "A")])})

    assert set(found(collector.take(items_of(site, **options)))) == {HOME, f"{HOME}a"}
    assert collector.warnings == warnings


def test_the_origins_of_the_lists() -> None:
    entries: list[Entry] = [
        {"loc": f"{HOME}1", "lastmod": "2026-12-01", "type_guess": "content"},
        "https://shop.example.org/2",  # below the start host
        "https://example.net/3",
        "https://notexample.org/3",
    ]
    site = FakeSite(
        {HOME: FakePage("Home", [(f"{HOME}4", "Four")])},
        listed=[f"{HOME}index.xml"],
        indexes={f"{HOME}index.xml": [f"{HOME}maps/post-1.xml"]},
        sitemaps={f"{HOME}maps/post-1.xml": entries},
        feeds={f"{HOME}feed": [{"loc": f"{HOME}5", "title": "Five"}]},
        wordpress={"events": [f"{HOME}6"]},
        drupal={"article": [f"{HOME}7"]},
        part_size=2,
    )
    collector = Collector(HOME, "host")
    pages = found(collector.take(items_of(site)))

    assert {url: page.origin for url, page in pages.items()} == {
        HOME: "link",
        f"{HOME}1": "sitemap:post-1.xml",
        "https://shop.example.org/2": "sitemap:post-1.xml",
        f"{HOME}4": "link",  # `sitemap_first`
        f"{HOME}5": "feed",
        f"{HOME}6": "wordpress:events",
        f"{HOME}7": "drupal:article",
    }
    first = pages[f"{HOME}1"]
    assert (first.lastmod, first.type_guess) == ("2026-12-01", "content")
    assert collector.outside == 2


def test_a_wordpress_list_without_permalinks() -> None:
    collector = Collector(HOME, "host")
    items = items_of(FakeSite({HOME: FakePage("Home")}, wordpress={"posts": [f"{HOME}1"]}))
    query = f"{HOME}?rest_route=/wp/v2/lessons&per_page=100"
    changed = [
        one.model_copy(update={"url": query}) if one.url and "/posts?" in one.url else one
        for one in items
    ]
    assert found(collector.take(changed))[f"{HOME}1"].origin == "wordpress:lessons"


def test_an_address_comes_once_and_again_when_more_is_known() -> None:
    """The same address as a link and twice in the API: the best title stays."""
    page = f"{HOME}a"
    site = FakeSite(
        {
            HOME: FakePage("Home", [(page, "A long text of a link"), (f"{HOME}b", "B")]),
            f"{HOME}b": FakePage("B", [(page, "Navigation"), (f"{HOME}#x", "Top")]),
        },
        wordpress={
            "posts": [{"loc": page, "title": "Short"}],
            "pages": [{"loc": page, "title": "Not so short"}, {"loc": page, "title": "Tiny"}],
        },
    )
    collector = Collector(HOME, "host")
    takes = [collector.take([item]) for item in items_of(site)]  # as they may come
    of_page = [one for pages in takes for one in pages if one.url == page]

    assert [(one.title, one.origin) for one in of_page] == [
        ("A long text of a link", "link"),
        ("Short", "wordpress:posts"),
        ("Not so short", "wordpress:posts"),
    ]
    assert collector.found == 3
    at_once = [one for one in Collector(HOME, "host").take(items_of(site)) if one.url == page]
    assert at_once == of_page[-1:]


def test_only_the_start_directory() -> None:
    start = f"{HOME}docs/index.html"
    site = FakeSite(
        {start: FakePage("Docs", [(f"{HOME}docs/a", "A"), (f"{HOME}blog", "B")])},
        sitemaps={SITEMAP: [f"{HOME}docs/b", f"{HOME}docs-old/c", "https://sub.example.org/docs/"]},
    )
    collector = Collector(start, "path")
    pages = collector.take(items_of(site, start, scope="path"))

    assert set(found(pages)) == {start, f"{HOME}docs/a", f"{HOME}docs/b"}
    assert collector.outside == 3


def test_a_start_page_that_leads_to_another_host() -> None:
    """The worker follows the links there, so its pages are those of the website."""
    new = "https://new.example/"
    site = FakeSite(
        {
            HOME: FakePage("Home", [(f"{new}a", "A"), (f"{HOME}old", "")], final_url=new),
            f"{new}a": FakePage("A"),
        }
    )
    collector = Collector(HOME, "host")

    assert {f"{new}a", new} == set(found(collector.take(items_of(site))))


@pytest.mark.parametrize(
    ("final_url", "page"),
    [
        ("https://bücher.example/über/", "https://xn--bcher-kva.example/%C3%BCber/a"),
        ("HTTPS://WWW.Example.org/über/", f"{HOME}%C3%BCber/a"),
    ],
)
def test_the_address_after_a_redirect_is_cleaned(final_url: str, page: str) -> None:
    """The worker hands on what the website has sent."""
    items = items_of(FakeSite({HOME: FakePage("Home")}, sitemaps={SITEMAP: [page]}))
    first = items[0]
    assert first.result is not None
    assert first.result.data is not None
    data = first.result.data.model_copy(update={"final_url": final_url})
    result = first.result.model_copy(update={"data": data})
    items[0] = first.model_copy(update={"result": result})
    collector = Collector(HOME, "path")

    assert page in found(collector.take(items))


def test_the_own_title_stays_though_a_link_had_the_same() -> None:
    site = FakeSite(
        {
            HOME: FakePage("Home", [(f"{HOME}about", "About"), (f"{HOME}b", "B")]),
            f"{HOME}about": FakePage("About"),
            f"{HOME}b": FakePage("B", [(f"{HOME}about", "Click here to read more about us")]),
        }
    )
    collector = Collector(HOME, "host")

    assert found(collector.take(items_of(site)))[f"{HOME}about"].title == "About"


def test_an_address_that_was_blocked_and_then_found_is_not_blocked() -> None:
    secret, other = f"{HOME}secret", f"{HOME}other"
    links = [(secret, "Secret"), (other, "Other")]
    site = FakeSite(
        {HOME: FakePage("Home", links), f"{HOME}a": FakePage("A", links)},
        sitemaps={SITEMAP: [secret]},
        blocked=[secret, other],
    )
    collector = Collector(HOME, "host")
    items = items_of(site)
    collector.take(items[:1])
    assert collector.blocked == 2
    collector.take(items[1:])
    assert collector.blocked == 1
    collector.take(items[:1])
    assert collector.blocked == 1


# A sitemap as the start


def test_which_addresses_are_sitemaps() -> None:
    assert crawl_start(f"{HOME}maps/a.XML.gz") == crawl_start(f"{HOME}a.xml?x=1") == HOME
    assert crawl_start(f"{HOME}maps/xml") == f"{HOME}maps/xml"


def test_only_the_entries_of_a_sitemap_and_its_children() -> None:
    start = f"{HOME}maps/index.xml"
    site = FakeSite(
        {HOME: FakePage("Home", [(f"{HOME}link", "Link")])},
        listed=[f"{HOME}other.xml", "http://example.org/maps/index.xml"],
        indexes={"http://example.org/maps/index.xml": [f"{HOME}maps/a.xml"]},
        sitemaps={
            f"{HOME}other.xml": [f"{HOME}no"],
            f"{HOME}maps/a.xml": [f"{HOME}1", f"{HOME}2", f"{HOME}3"],
        },
        part_size=1,
    )
    collector = Collector(start, "path")  # the directory of a sitemap says nothing
    pages = collector.take(items_of(site, start))

    assert set(found(pages)) == {f"{HOME}{n}" for n in (1, 2, 3)}
    assert collector.problem is None


@pytest.mark.parametrize("first", ["index.xml", "posts.xml"])
@pytest.mark.parametrize("at_once", [True, False])
def test_children_that_robots_txt_lists_too(first: str, at_once: bool) -> None:
    """They have robots.txt as their parent, and may even come before the index."""
    start, posts = f"{HOME}index.xml", f"{HOME}posts.xml"
    site = FakeSite(
        {HOME: FakePage("Home")},
        listed=[f"{HOME}other.xml", *sorted([start, posts], reverse=first == "posts.xml")],
        indexes={start: [posts, f"{HOME}nested.xml"], f"{HOME}nested.xml": [f"{HOME}p2.xml"]},
        sitemaps={
            f"{HOME}other.xml": [f"{HOME}no", f"{HOME}never"],
            posts: [f"{HOME}1", f"{HOME}2"],
            f"{HOME}p2.xml": [f"{HOME}3"],
        },
        part_size=1,
    )
    collector = Collector(start, "host")
    items = items_of(site, start)
    takes = [items] if at_once else [[item] for item in items]
    pages = [page for some in takes for page in collector.take(some)]

    assert sorted(page.url for page in pages) == [f"{HOME}{n}" for n in (1, 2, 3)]
    assert (collector.found, collector.problem, collector.warnings) == (3, None, [])


@pytest.mark.parametrize(
    ("start", "site", "problem"),
    [
        (f"{HOME}x.xml", FakeSite({HOME: FakePage("Home")}), "sitemap_not_listed"),
        (f"{HOME}x.xml", FakeSite({}), "target_http_error"),
        (
            f"{HOME}x.xml",
            FakeSite({HOME: FakePage("Home")}, listed=[f"{HOME}x.xml"]),
            "target_http_error",
        ),
        (
            f"{HOME}x.xml",
            FakeSite(
                {HOME: FakePage("Home")},
                listed=[f"{HOME}x.xml"],
                sitemaps={f"{HOME}x.xml": ["https://example.net/"]},
            ),
            "nothing_found",
        ),
        (HOME, FakeSite({HOME: FakePage(error="dns_error")}), "dns_error"),
        (HOME, FakeSite({HOME: FakePage("Home")}, blocked=[HOME]), "blocked_by_robots"),
    ],
)
def test_why_a_discovery_fails(start: str, site: FakeSite, problem: str) -> None:
    collector = Collector(start, "host")
    collector.take(items_of(site, start))

    assert collector.problem == problem


@pytest.mark.parametrize("code", ["timeout", "bot_protection", "tdm_reserved"])
def test_errors_of_the_start_page_are_warnings_when_pages_were_found(code: str) -> None:
    collector = Collector(HOME, "host")
    site = FakeSite({HOME: FakePage(error=code)}, sitemaps={SITEMAP: [f"{HOME}1"]})
    collector.take(items_of(site))

    assert (collector.problem, collector.warnings) == (None, [code])


def test_a_start_page_that_refuses_on_another_host() -> None:
    """The worker reads the sitemaps there, so their pages are those of the website."""
    new = "https://new.example/"
    site = FakeSite(
        {HOME: FakePage(error="bot_protection", final_url=new)},
        sitemaps={f"{new}sitemap.xml": [f"{new}1", f"{new}2"]},
    )
    collector = Collector(HOME, "host")

    assert set(found(collector.take(items_of(site)))) == {f"{new}1", f"{new}2"}
    assert (collector.outside, collector.problem) == (0, None)
    assert collector.warnings == ["bot_protection"]


def test_a_sitemap_that_cannot_be_read_is_a_warning() -> None:
    collector = Collector(HOME, "host")
    collector.take(items_of(FakeSite({HOME: FakePage("Home")}, listed=[f"{HOME}gone.xml"])))

    assert collector.warnings == ["sitemap_unread"]


# Overview pages


def test_the_links_of_an_overview_page() -> None:
    collector = Collector(HOME, "host")
    site = FakeSite({HOME: FakePage(error="bot_protection")})
    collector.take(items_of(site))
    links: list[dict[str, Any]] = [
        {"url": f"{HOME}a", "text": "A", "kind": "internal"},
        {"url": "https://example.net/", "text": "", "kind": "external"},
        {"url": None},
    ]
    pages = collector.take_overview(links)

    assert [(page.url, page.title, page.origin) for page in pages] == [
        (f"{HOME}a", "A", "overview")
    ]
    assert collector.outside == 1
    assert (collector.problem, collector.warnings) == (None, ["bot_protection"])


def test_a_start_page_that_leads_to_a_page_of_the_website() -> None:
    """It is one page, though links and the sitemap name it in two ways."""
    start = f"{HOME}start/"
    site = FakeSite(
        {
            HOME: FakePage("Home", [(f"{HOME}a", "A"), (HOME, "Home")], final_url=start),
            f"{HOME}a": FakePage("A", [(HOME, "Home"), (start, "Start")]),
        },
        sitemaps={SITEMAP: [start, f"{HOME}a"]},
    )
    collector = Collector(HOME, "host")
    pages = found(collector.take(items_of(site)))
    assert {url: page.origin for url, page in pages.items()} == {
        start: "sitemap:sitemap.xml",
        f"{HOME}a": "sitemap:sitemap.xml",
    }
    assert collector.found == 2


def test_the_posts_of_wordpress_are_no_news() -> None:
    site = FakeSite(
        {HOME: FakePage("Home", [(f"{HOME}new/", "New")])},
        feeds={f"{HOME}feed": [f"{HOME}new/", f"{HOME}other/"]},
        wordpress={"posts": [f"{HOME}new/", f"{HOME}old/"]},
    )
    pages = found(Collector(HOME, "host").take(items_of(site)))
    assert {url.removeprefix(HOME): page.origin for url, page in pages.items()} == {
        "": "link",
        "new/": "wordpress:posts",
        "old/": "wordpress:posts",
        "other/": "feed",
    }


@pytest.mark.parametrize(
    ("page", "warnings"),
    [
        (FakePage(error="target_http_error", status=503), ["page_unread"]),
        (FakePage(error="timeout"), ["page_unread"]),
        (FakePage(error="bot_protection", status=404), ["page_unread"]),
        (FakePage(error="target_http_error", status=404), []),
        (FakePage(error="target_http_error", status=410), []),
    ],
)
def test_a_page_that_fails_may_hide_others(page: FakePage, warnings: list[str]) -> None:
    home = FakePage("Home", [(f"{HOME}news", "News")])
    collector = Collector(HOME, "host")
    for item in items_of(FakeSite({HOME: home, f"{HOME}news": page})):
        collector.take([item])
    assert (collector.problem, collector.warnings) == (None, warnings)


def test_an_item_that_was_lost_may_hide_others() -> None:
    home = FakePage("Home", [(f"{HOME}news", "News")])
    items = items_of(FakeSite({HOME: home, f"{HOME}news": FakePage("News")}))
    items[-1] = items[-1].model_copy(update={"result": None})
    collector = Collector(HOME, "host")
    collector.take(items)
    assert collector.warnings == ["page_unread"]
