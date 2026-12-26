"""Plain text from Markdown."""

import time

import pytest

from harvester.exports.plain import to_plain


@pytest.mark.parametrize(
    ("markdown", "plain"),
    [
        ("# Der Wald\n\nText", "Der Wald\n\nText"),
        ("## Titel ##", "Titel"),
        ("#hashtag", "#hashtag"),
        ("Titel\n=====\n\nText", "Titel\n\nText"),
        ("**fett**, *kursiv*, __auch__ und _so_", "fett, kursiv, auch und so"),
        ("***beides*** und **ein *Wort* darin**", "beides und ein Wort darin"),
        ("2 * 3 * 4 = 24 und 2*3*4", "2 * 3 * 4 = 24 und 2*3*4"),
        ("snake_case_name", "snake_case_name"),
        ('[Buche](https://example.org/a_(b) "Baum") steht', "Buche steht"),
        ("[![Logo](https://example.org/l.png)](https://example.org/)", "Logo"),
        ("Siehe https://example.org/_a_/b_c_d.", "Siehe https://example.org/_a_/b_c_d."),
        ("<https://example.org/x>", "https://example.org/x"),
        ("* eins\n  + zwei\n- drei\n1. vier", "- eins\n  - zwei\n- drei\n1. vier"),
        ("> Zitat\n> > darin", "Zitat\ndarin"),
        ("| A | B |\n| --- | :-: |\n| 1 | **2** |", "A | B\n\n1 | 2"),
        ("Nimm `a_b_*c*` bitte", "Nimm a_b_*c* bitte"),
        ("```python\n# kein Titel\n*x*\n```\nDanach", "# kein Titel\n*x*\nDanach"),
        (r"3 \* 4 \_x\_", "3 * 4 _x_"),
        ("a\n\n---\n\nb", "a\n\nb"),
        ("~~weg~~", "weg"),
        # Formulas, as the worker writes them, and in the short form of some pages.
        (r"Es gilt $$\{x_1\} *a* \_ b_2$$ **immer**", r"Es gilt $$\{x_1\} *a* \_ b_2$$ immer"),
        (
            "$$\n\\begin{array}\n# a \\\\ *b*\n- \\{c\\}\n$$\n*x*",
            "$$\n\\begin{array}\n# a \\\\ *b*\n- \\{c\\}\n$$\nx",
        ),
        ("Also $$a \\{\n\\_ b$$ und *c*", "Also $$a \\{\n\\_ b$$ und c"),
        (r"Mit $\{a*b*c\}$ und *so*", r"Mit $\{a*b*c\}$ und so"),
        (r"$5 oder \*6\* $, *nie* $7 und $8", "$5 oder *6* $, nie $7 und $8"),
        (r"\$x \* y\$", "$x * y$"),
        ("Italien $$ *gut*\n\nSpanien $$ *teuer*", "Italien $$ gut\n\nSpanien $$ teuer"),
        ("# Einführung in C#", "Einführung in C#"),
        ("# C# lernen ##  ", "C# lernen"),
        ("###", ""),
        (r"| a \| b | `x|y` | `p \| q` |", "a | b | x|y | p | q"),
        (r"| $$|x|$$ | *b* \|", r"$$|x|$$ | b |"),
        ("- so:\n\n    ```python\n    a = *b*\n    ```\n- *zwei*", "- so:\n\n    a = *b*\n- zwei"),
        ("1. ```\n   *x*\n   ```\n2. *y*", "   *x*\n2. y"),
        ("Text\n\n        ```\n*x*", "Text\n\n        ```\nx"),
        ("``a `b` *c*`` und *d*", "a `b` *c* und d"),
        ("`` `x` ``", "`x`"),
        ("```a *b*``` *c*", "a *b* c"),
        (r"\`*a*\`", "`a`"),
        ("", ""),
    ],
)
def test_only_the_words_are_left(markdown: str, plain: str) -> None:
    assert to_plain(markdown) == plain


@pytest.mark.parametrize(
    "sign",
    [
        "*",
        "_",
        "[",
        "![",
        "`",
        "[a](",
        "**a ",
        "\\",
        ">",
        "| ",
        "~~a",
        "$",
        "$$ ",
        "$a",
        "$$a\n",
        "$\\",
        "$$a$",
        "` ``",
        "``a`",
        "# ",
        " #",
        "```\n",
        "- ```\n",
        "\n$$\n\n",
    ],
)
def test_a_long_line_of_signs_takes_no_time(sign: str) -> None:
    began = time.monotonic()
    to_plain(sign * 40_000)
    assert time.monotonic() - began < 5
