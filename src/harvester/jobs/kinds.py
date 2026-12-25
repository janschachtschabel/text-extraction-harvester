"""What a job can be. In a module of its own, since proposals name jobs, too."""

from typing import Literal

type JobKind = Literal[
    "search",  # for pages: a discovery
    "reading",  # a run
    "update",  # with its search, its judgement, its reading and its work for the language model
    "choosing",  # which pages fit a wish: a judgement
    "describing",  # metadata by the language model
]
