"""The web interface: server-rendered pages, plain forms and no logic of its own."""

from pathlib import Path

from fastapi import FastAPI
from starlette.staticfiles import StaticFiles

from harvester.ui import (
    routes_account,
    routes_chat,
    routes_check,
    routes_feeds,
    routes_jobs,
    routes_llm,
    routes_llm_jobs,
    routes_orders,
    routes_previews,
    routes_proposals,
    routes_public,
    routes_results,
    routes_rules,
    routes_selection,
    routes_selection_ai,
    routes_set_editor,
    routes_set_import,
    routes_set_lists,
    routes_sets,
    routes_source_metadata,
    routes_sources,
    routes_statistics,
    routes_updates,
    routes_users,
    routes_vocabularies,
    routes_workers,
)
from harvester.ui.errors import add_error_pages, error_page
from harvester.ui.security import HeadMiddleware, SecurityMiddleware


def add_ui(app: FastAPI) -> None:
    """Add all pages, their error pages and the security headers to ``app``."""
    for module in (
        *(routes_public, routes_account, routes_users, routes_workers, routes_llm, routes_jobs),
        *(routes_orders, routes_sources, routes_selection),  # "/sources/new" before an id
        *(routes_selection_ai, routes_proposals, routes_chat),
        routes_updates,
        *(routes_source_metadata, routes_results, routes_previews, routes_feeds, routes_statistics),
        *(routes_llm_jobs, routes_check, routes_rules),
        *(routes_sets, routes_set_import, routes_set_editor, routes_set_lists, routes_vocabularies),
    ):
        app.include_router(module.router)
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"))
    add_error_pages(app)
    app.add_middleware(SecurityMiddleware, error_page=error_page)
    app.add_middleware(HeadMiddleware)  # around the pages, their errors and the static files
