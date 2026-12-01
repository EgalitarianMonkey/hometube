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

Everything is derived from the tree. The documented list is parsed out of
``docs/usage.md``'s own bullets, not copied here, so a future edit to either
side is what the rules compare — and the recipes come from every
``YTDLP_CUSTOM_ARGS=`` assignment the shipped files carry, which is the form a
user actually pastes into a ``.env``. ``filter_allowed_ytdlp_args()`` itself
answers whether an option is accepted; this module never reimplements the
decision. No network and no external tool, so it runs in CI.

Two of the six rules exist only to stop the other four passing on nothing: a
parser that matched zero options or zero recipes would make every assertion
above vacuously true.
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


def _refusals(tokens: list[str]) -> list[str]:
    """What ``filter_allowed_ytdlp_args()`` refuses out of ``tokens``."""
    _accepted, refused = filter_allowed_ytdlp_args(tokens)
    return refused


DOCUMENTED_OPTIONS = sorted(_documented_options())
DOCUMENTED_RECIPES = _documented_recipes()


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
def test_the_parser_found_the_documented_recipes() -> None:
    """Stop the recipe rule passing because no recipe was found."""
    assert len(DOCUMENTED_RECIPES) >= 5, (
        f"only {len(DOCUMENTED_RECIPES)} YTDLP_CUSTOM_ARGS= recipes were "
        "found across .env.sample, README.md, docs/usage.md and "
        "docs/docker.md. The guide used to carry several; the parser is "
        "probably matching nothing."
    )
