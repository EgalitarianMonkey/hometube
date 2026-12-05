"""Guards on the contract between the allowlist in ``app/core.py`` and the
documentation that tells a stranger what the custom-arguments field accepts.

The allowlist shipped as a security fix: the "Custom yt-dlp arguments" field
used to append whatever was typed to yt-dlp's command line, which is remote
code execution on an application that serves its interface with no
authentication of its own. ``tests/test_ytdlp_custom_args_allowlist.py`` pins
the *behaviour* — what is refused, and that the default is refuse. This module
pins the *promise*: a closed list is only usable if the documented list and the
real one are the same list.

They were not. Two days after the fix shipped, ``docs/usage.md`` described the
logging family as accepted "and their ``--no-`` counterparts", which expands to
``--no-verbose`` — an option the code refuses. The reverse also held:
``--write-sub`` was accepted and absent from the list, while the guide's own
archival recipe used exactly that spelling. Neither is dangerous. Both are the
failure this repository keeps rediscovering in new costumes — *a thing that
silently does the wrong thing instead of failing* — and here it lands on a
stranger who reads the list, copies an option from it, and watches the download
log refuse it.

The rules are **one-directional on purpose**, the same choice
``tests/test_translation_contract.py`` makes for translation keys: they require
that everything the documentation *promises* is really accepted, the direction
that reaches users, and they do not require that everything accepted be
documented. An undocumented acceptance costs nobody anything, while deciding
which options deserve a mention is editorial. So widening the allowlist never
turns this module red; narrowing it, or promising something that is not in it,
does.

A document promises in three forms, and the rules below read all three: the
*list* it names, the ``YTDLP_CUSTOM_ARGS=`` *recipes* it hands a reader for a
``.env``, and the *worked examples* it prints for the UI field. The third was
added on 2026-12-05, after the first two passed over a drift of exactly the same
family they exist for: ``docs/usage.md``'s own "Common Use Cases" — the section
its "How to Use" steps point at — offered ``--cookies /path/to/cookies.txt``,
``--username``/``--password`` and ``--max-downloads 5``, **all four refused**,
while the accepted list 80 lines below stated in plain words that ``--cookies``
is refused here. The list was right, the recipes were right, and the examples a
reader actually copies were wrong — which is why naming the accepted set is not
the same promise as showing it.

Everything is derived from the tree. The documented list is parsed out of
``docs/usage.md``'s own bullets, not copied here, so a future edit to either
side is what the rules compare. ``filter_allowed_ytdlp_args()`` itself answers
whether an option is accepted; this module never reimplements the decision. No
network and no external tool, so it runs in CI.

Three of the eight rules exist only to stop the other five passing on nothing: a
parser that matched zero options, zero recipes, or zero examples in a region
would make every assertion above vacuously true.
"""

import re
import shlex
from pathlib import Path

import pytest

from app.core import (
    ALLOWED_ARGS_WITH_VALUES,
    ALLOWED_BOOLEAN_ARGS,
    filter_allowed_ytdlp_args,
)

REPO_ROOT = Path(__file__).resolve().parent.parent

USAGE_DOC = REPO_ROOT / "docs" / "usage.md"

# Files that hand a reader a ready-made value for the field.
RECIPE_SOURCES = (
    REPO_ROOT / ".env.sample",
    REPO_ROOT / "README.md",
    USAGE_DOC,
    REPO_ROOT / "docs" / "docker.md",
)

# The section of docs/usage.md that enumerates what the field accepts. The
# bullets live between these two markers; the prose above them names refused
# options as examples, and must not be read as a promise.
ACCEPTED_SECTION_START = "**🔒 Which arguments are accepted:**"
ACCEPTED_SECTION_END = "Anything outside that list is refused"

# The worked examples, which are a promise in a second form. Each region is a
# span of a shipped document that hands a reader a whole value to paste, rather
# than naming an option in a list:
#
#   - usage.md's "Common Use Cases" prints them as fenced lines, which is the
#     form the UI field takes — and this is where the drift of 05/12 lived:
#     "Authentication" offered --cookies, --username and --password, and
#     "Quality Override" offered --max-downloads. All four are refused, and
#     usage.md's own accepted list says so about --cookies 80 lines below.
#   - README's "Advanced configurations" prints them as inline code in bullets.
#
# Each region declares the *shape* it prints examples in, and only that shape is
# read. Guessing instead would walk straight into #210's trap — a parser that
# harvests claims from prose cannot tell an assertion from its negation — and
# the trap is live in both regions: usage.md's "Authentication" entry names
# `--cookies`, `--username` and `--password` in backticks precisely to say they
# are *refused*, and README's region is followed by the paragraph naming
# `--exec` and `--downloader` the same way. Reading only fenced lines in the one
# and only bullet spans in the other keeps every negation out of reach, and the
# end markers keep each region short enough to check by eye.
FENCED, INLINE = "fenced", "inline"

EXAMPLE_REGIONS = (
    (
        USAGE_DOC,
        "#### 📝 Common Use Cases",
        "### 🌍 Environment Variables Configuration",
        FENCED,
    ),
    (
        REPO_ROOT / "README.md",
        "### 🔧 Advanced configurations",
        "Custom yt-dlp arguments can be added directly from the UI",
        INLINE,
    ),
)

# A value to pair with an option that needs one. The allowlist decides on the
# option, never on the value, so any non-flag token does.
PLACEHOLDER_VALUE = "1"

INLINE_CODE = re.compile(r"`([^`]+)`")
ASSIGNMENT = re.compile(r"YTDLP_CUSTOM_ARGS=(.+)$")
OPTION = re.compile(r"^--?[a-z0-9][a-z0-9-]*[a-z0-9]$|^-[a-z0-9]$")

# ``--no-`` appears on its own as the marker of the "counterpart of each"
# clause. It is a prefix being named, not an option being promised.
NOT_AN_OPTION = frozenset({"--no-"})


def _accepted_section_lines() -> list[str]:
    """The bullet lines of usage.md's "which arguments are accepted" list."""
    text = USAGE_DOC.read_text(encoding="utf-8")
    lines = text.splitlines()

    start = next(
        (i for i, line in enumerate(lines) if ACCEPTED_SECTION_START in line),
        None,
    )
    assert start is not None, (
        f"{USAGE_DOC.relative_to(REPO_ROOT)} no longer carries "
        f"{ACCEPTED_SECTION_START!r}. The allowlist's documentation moved or "
        "was renamed; point this module at it rather than deleting the rules."
    )

    end = next(
        (
            i
            for i, line in enumerate(lines[start:], start)
            if ACCEPTED_SECTION_END in line
        ),
        None,
    )
    assert end is not None, (
        f"{USAGE_DOC.relative_to(REPO_ROOT)} no longer carries "
        f"{ACCEPTED_SECTION_END!r}, which is what closes the accepted list."
    )

    return [line for line in lines[start:end] if line.lstrip().startswith("- ")]


def _documented_options() -> set[str]:
    """Every option usage.md promises the field accepts.

    Expands the literal "``--no-`` counterpart of each" clause a bullet may
    carry, because that clause is a promise like any other: it is exactly how
    ``--no-verbose`` came to be documented and refused at the same time.
    """
    documented: set[str] = set()

    for line in _accepted_section_lines():
        listed = {
            token
            for code in INLINE_CODE.findall(line)
            for token in (code.strip(),)
            if OPTION.match(token) and token not in NOT_AN_OPTION
        }
        documented |= listed
        if "`--no-` counterpart of each" in line:
            documented |= {
                f"--no-{token.lstrip('-')}"
                for token in listed
                if not token.startswith("--no-")
            }

    return documented


def _documented_recipes() -> list[tuple[str, int, str]]:
    """Every ``YTDLP_CUSTOM_ARGS=`` value the shipped files hand a reader."""
    recipes: list[tuple[str, int, str]] = []

    for path in RECIPE_SOURCES:
        for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            # .env.sample comments its examples out; a reader uncomments them.
            stripped = raw.strip().lstrip("#").strip()
            match = ASSIGNMENT.search(stripped)
            if not match:
                continue
            value = match.group(1).strip().strip("`")
            if not value or value.startswith("*"):
                continue
            recipes.append((str(path.relative_to(REPO_ROOT)), lineno, value))

    return recipes


def _region_lines(
    path: Path, start_marker: str, end_marker: str
) -> list[tuple[int, str]]:
    """The ``(lineno, text)`` pairs of one example region, markers asserted.

    Both markers are required rather than optional. A restructure that renames a
    heading then fails loudly here, instead of silently reducing the rule below
    to checking nothing.
    """
    lines = path.read_text(encoding="utf-8").splitlines()
    where = path.relative_to(REPO_ROOT)

    start = next((i for i, line in enumerate(lines) if start_marker in line), None)
    assert start is not None, (
        f"{where} no longer carries {start_marker!r}, which opens the worked "
        "examples of the custom-arguments field. Point this module at the "
        "section rather than deleting the rule."
    )

    end = next(
        (
            i
            for i, line in enumerate(lines[start + 1 :], start + 1)
            if end_marker in line
        ),
        None,
    )
    assert end is not None, (
        f"{where} no longer carries {end_marker!r}, which is what closes the "
        f"worked examples opened by {start_marker!r}."
    )

    return [(i + 1, lines[i]) for i in range(start + 1, end)]


def _documented_examples() -> list[tuple[str, int, str]]:
    """Every whole value the documents print as an example for the field.

    ``FENCED`` regions are read inside their code fences only, which is the form
    a reader pastes into the UI field. ``INLINE`` regions are read as inline-code
    spans in bullets. In both, a candidate counts only if it begins with a dash.
    """
    examples: list[tuple[str, int, str]] = []

    for path, start_marker, end_marker, shape in EXAMPLE_REGIONS:
        where = str(path.relative_to(REPO_ROOT))
        in_fence = False

        for lineno, line in _region_lines(path, start_marker, end_marker):
            if line.lstrip().startswith("```"):
                in_fence = not in_fence
                continue

            candidates: list[str] = []
            if shape == FENCED and in_fence:
                candidates = [line.strip()]
            elif shape == INLINE and not in_fence:
                candidates = [code.strip() for code in INLINE_CODE.findall(line)]

            examples.extend(
                (where, lineno, candidate)
                for candidate in candidates
                if candidate.startswith("-")
            )

    return examples


def _refusals(tokens: list[str]) -> list[str]:
    """What ``filter_allowed_ytdlp_args()`` refuses out of ``tokens``."""
    _accepted, refused = filter_allowed_ytdlp_args(tokens)
    return refused


DOCUMENTED_OPTIONS = sorted(_documented_options())
DOCUMENTED_RECIPES = _documented_recipes()
DOCUMENTED_EXAMPLES = _documented_examples()


# --- the rules ---------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("option", DOCUMENTED_OPTIONS)
def test_every_documented_option_is_really_accepted(option: str) -> None:
    """An option the guide lists must survive the allowlist.

    This is the direction that reaches a stranger: they read the list, paste an
    option from it, and the download log refuses it.
    """
    tokens = [option]
    if option in ALLOWED_ARGS_WITH_VALUES:
        tokens.append(PLACEHOLDER_VALUE)

    assert not _refusals(tokens), (
        f"docs/usage.md lists {option} as accepted and "
        "filter_allowed_ytdlp_args() refuses it. Either add it to "
        "ALLOWED_ARGS_WITH_VALUES / ALLOWED_BOOLEAN_ARGS in app/core.py, or "
        "stop promising it in the guide — the code is what the user hits."
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "where,lineno,recipe",
    [(w, n, r) for w, n, r in DOCUMENTED_RECIPES],
    ids=[f"{w}:{n}" for w, n, _ in DOCUMENTED_RECIPES],
)
def test_every_documented_recipe_is_accepted_whole(
    where: str, lineno: int, recipe: str
) -> None:
    """A ready-made ``YTDLP_CUSTOM_ARGS=`` value must pass entirely.

    A recipe that is half refused is worse than one that is wholly refused: the
    download runs, and it quietly does not do what the guide said it would.
    """
    refused = _refusals(shlex.split(recipe))

    assert not refused, (
        f"{where}:{lineno} offers YTDLP_CUSTOM_ARGS={recipe!r} and the "
        f"allowlist refuses {refused}. A documented recipe must work as "
        "printed."
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "where,lineno,example",
    DOCUMENTED_EXAMPLES,
    ids=[f"{w}:{n}" for w, n, _ in DOCUMENTED_EXAMPLES],
)
def test_every_worked_example_is_accepted_whole(
    where: str, lineno: int, example: str
) -> None:
    """An example printed for this field must pass the allowlist entirely.

    The list rule above pins what the guide *names*; this pins what it *shows*,
    and the two are not the same promise. On 05/12 the guide's own "Common Use
    Cases" — the section its "How to Use" steps send a reader to — offered
    ``--cookies /path/to/cookies.txt``, ``--username``/``--password`` and
    ``--max-downloads 5``, all four refused, while the accepted list 80 lines
    below said in plain words that ``--cookies`` is refused here. A reader does
    not read a 150-line page in order; they copy the block with their use case
    on it.
    """
    refused = _refusals(shlex.split(example))

    assert not refused, (
        f"{where}:{lineno} offers {example!r} as a worked example of the custom "
        f"arguments field, and the allowlist refuses {refused}. Either add the "
        "option to app/core.py, or print an example that works — the code is "
        "what the user hits."
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "option",
    [
        "--exec",
        "--exec-before-download",
        "--downloader",
        "--external-downloader",
        "--downloader-args",
        "--postprocessor-args",
        "--ppa",
        "--config-location",
        "--plugin-dirs",
        "-o",
        "--output",
        "--paths",
        "--cookies",
        "--cookies-from-browser",
        "--batch-file",
        "--load-info-json",
    ],
)
def test_the_options_the_guide_calls_refused_are_refused(option: str) -> None:
    """The guide names these as refused, and the fix exists for them.

    Listed here rather than parsed: the prose names them in sentences, and a
    security claim made to a reader is worth stating twice. If one of these
    ever becomes accepted, this module is the wrong place to discover it — but
    it should still fail.
    """
    assert _refusals([option, PLACEHOLDER_VALUE]) == [option] or _refusals(
        [option]
    ) == [option], f"{option} is documented as refused and the allowlist accepts it."


@pytest.mark.unit
def test_the_documented_list_covers_both_allowlist_families() -> None:
    """The guide must describe value-taking *and* boolean options.

    Not a count: the rule is that neither family is wholly absent from the
    documentation, which is what would happen if a bullet were dropped in an
    edit and the parser above then had nothing to check.
    """
    documented = set(DOCUMENTED_OPTIONS)

    assert documented & ALLOWED_ARGS_WITH_VALUES, (
        "docs/usage.md's accepted list names no option from "
        "ALLOWED_ARGS_WITH_VALUES."
    )
    assert documented & ALLOWED_BOOLEAN_ARGS, (
        "docs/usage.md's accepted list names no option from " "ALLOWED_BOOLEAN_ARGS."
    )


# --- vacuity guards ----------------------------------------------------------


@pytest.mark.unit
def test_the_parser_found_a_documented_list() -> None:
    """Stop the rules above passing because nothing was parsed."""
    assert len(DOCUMENTED_OPTIONS) >= 20, (
        "docs/usage.md's accepted list parsed to "
        f"{len(DOCUMENTED_OPTIONS)} options, which is too few to be the real "
        "list. The bullets' shape changed, and the rules above are now "
        "checking almost nothing."
    )


@pytest.mark.unit
def test_the_parser_found_examples_in_every_region() -> None:
    """Stop the example rule passing because a region yielded nothing.

    Per region, not in total: the two regions print examples in different
    shapes, so one of them going quiet — a fence turned into a table, a bullet
    list turned into prose — would leave the other covering for it and the rule
    would silently stop checking half of what it claims to.
    """
    for path, start_marker, _end, _shape in EXAMPLE_REGIONS:
        where = str(path.relative_to(REPO_ROOT))
        found = [e for e in DOCUMENTED_EXAMPLES if e[0] == where]
        assert found, (
            f"no worked example was parsed out of {where} under "
            f"{start_marker!r}. The section's shape changed, and the example "
            "rule is now checking nothing there."
        )


@pytest.mark.unit
def test_the_parser_found_the_documented_recipes() -> None:
    """Stop the recipe rule passing because no recipe was found."""
    assert len(DOCUMENTED_RECIPES) >= 5, (
        f"only {len(DOCUMENTED_RECIPES)} YTDLP_CUSTOM_ARGS= recipes were "
        "found across .env.sample, README.md, docs/usage.md and "
        "docs/docker.md. The guide used to carry several; the parser is "
        "probably matching nothing."
    )
