"""A tree with ticks: the pages of a source, or what a proposal says about them. `_tree.html`
shows it."""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

type Tick = Literal["true", "false", "mixed"]


@dataclass(frozen=True)
class TreeRow:
    """What is empty is not shown."""

    id: str  # for the page
    label: str
    tick: Tick | None = None
    is_undecided: bool = False  # its tick is a question: "mixed" says it only half
    press: tuple[str, str] = ("", "")  # name and value of the tick
    only: str = ""  # the value of the button that leaves out everything else
    count: str = ""
    link: str = ""  # to its pages
    tip: str = ""  # what a program calls it
    marks: Sequence[tuple[str, bool]] = ()  # texts, and whether they ask for a decision
    samples: Sequence[str] = ()
    notes: Sequence[str] = ()  # why it is as it is
    rows: Sequence["TreeRow"] | None = ()  # below it; None: they are not loaded
    is_open: bool = False  # when the page is loaded; later the reader decides
    is_news: bool = False  # open also then, since its rows were not there before
    is_chosen: bool = False  # its pages are in the list beside the tree
    # Only in the tree of a source
    key: str = ""  # the node, if its rows can be loaded
    way: str = ""  # the page with its rows, for a browser without a script
    wide: int = 0  # how many rows are below it, if not as many as usual
    rest: str = ""  # it stands for further rows, and only says so, or loads them


@dataclass(frozen=True)
class Tree:
    rows: Sequence[TreeRow]
    form: str  # the id of the form that its buttons send
    chosen: str  # how much of it, in words; empty: this stands elsewhere
    post: str = ""  # where a button sends it by itself; empty: as the form says
    is_part: bool = False  # only what somebody looks for, so "all" means what is shown
    keeps: bool = False  # what is chosen already is looked through: a tick lets it stay
    source: str = ""  # the address of the source, for its own tree
    wide: int = 0  # as in a row


def id_of(name: str) -> str:
    """For names with signs that an id may not have."""
    return hashlib.sha256(name.encode()).hexdigest()[:12]
