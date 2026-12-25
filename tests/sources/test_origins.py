"""The kinds of pages behind the names of sitemaps and interfaces."""

import pytest

from harvester.sources.origins import LISTS, is_listing, is_of, kind_of


@pytest.mark.parametrize(
    ("origin", "kind"),
    [
        ("sitemap:portal-sitemap.xml", "~portal"),
        ("sitemap:portal-sitemap2.xml", "~portal"),
        ("sitemap:post-sitemap12.xml", "~post"),
        ("sitemap:sitemap-posts.xml", "~post"),
        ("sitemap:sitemap_products_1.xml", "~product"),
        ("sitemap:Lehrplan_Thema-sitemap.xml.gz", "~lehrplan-thema"),
        ("sitemap:wp-sitemap-posts-page-1.xml", "~page"),
        ("sitemap:wp-sitemap-posts-portal-3.xml", "~portal"),
        ("sitemap:wp-sitemap-taxonomies-category-1.xml", "~category"),
        ("sitemap:wp-sitemap-taxonomies-post_tag-2.xml", "~tag"),
        ("sitemap:wp-sitemap-taxonomies-fach-1.xml", "~list/fach"),
        ("sitemap:wp-sitemap-users-1.xml", "~author"),
        ("sitemap:sitemap-pt-post-2024-01.xml", "~post"),
        ("sitemap:sitemap-tax-post_tag.xml", "~tag"),
        ("sitemap:sitemap-posts-2024-01.xml", "~post"),
        ("sitemap:klasse-5-sitemap.xml", "~klasse-5"),  # this number says something
        ("sitemap:klasse-5-sitemap2.xml", "~klasse-5"),
        ("sitemap:product_cat-sitemap.xml", "~category/product"),
        ("sitemap:sitemap.xml", "~other"),
        ("sitemap:sitemap_index.xml", "~other"),
        ("sitemap:sitemap-3.xml", "~other"),
        ("sitemap:sitemap", "~other"),
        ("sitemap:www.school.example", "~other"),
        ("sitemap:übungen.xml", "~übungen"),
        ("wordpress:posts", "~post"),
        ("wordpress:pages", "~page"),
        ("wordpress:portal", "~portal"),
        ("drupal:article", "~article"),
        ("drupal:node", "~other"),
        ("sitemap:source-sitemap.xml", "~source"),
        ("sitemap:tools-sitemap.xml", "~tool"),
        ("sitemap:werkzeug-sitemap2.xml", "~tool"),
        ("feed", "feed"),
        ("link", "link"),
        ("search:portal-sitemap.xml", "search:portal-sitemap.xml"),
    ],
)
def test_the_kind(origin: str, kind: str) -> None:
    assert kind_of(origin) == kind


def test_pages_that_only_list_others() -> None:
    for name in ("category", "post_tag", "author", "product_cat"):
        assert is_listing(kind_of(f"sitemap:{name}-sitemap.xml")), name
    for origin in ("sitemap:post-sitemap.xml", "wordpress:portal", "link", "category"):
        assert not is_listing(kind_of(origin)), origin


def test_what_a_row_holds() -> None:
    assert is_of("~portal", "sitemap:portal-sitemap2.xml")
    assert is_of("~portal", "wordpress:portal")
    assert not is_of("~portal", "sitemap:portal_cat-sitemap.xml")
    assert is_of("link", "link")
    assert not is_of("wordpress:portal", "sitemap:portal-sitemap.xml")
    assert is_of(LISTS, "sitemap:category-sitemap.xml")
    assert not is_of(LISTS, "sitemap:post-sitemap.xml")
