"""Guards on what the documentation promises exists in the repository.

The sibling of ``test_makefile_contract.py``. That file closed the loop for
``make`` targets: a command the docs hand to a stranger must be a target that
runs. This one closes the same loop for *files*: a file the docs tell a reader
to execute, pass to ``docker compose -f``, copy, or download from this
repository must actually be in the repository.

What it was written for. ``docs/deployment.md`` is the production guide
``README.md`` links to twice, and eight of its commands referenced files that do
not exist on ``main``:

* ``curl -sSL .../main/deploy.sh | bash`` — ``deploy.sh`` is in ``.gitignore``
  on purpose ("Deployment scripts (may contain sensitive info)"), so the URL
  answered 404 and the pipe fed ``404: Not Found`` into ``bash``.
* ``./deploy.sh`` five more times, with flags no script in the tree parses.
* ``docker-compose -f docker-compose.prod.yml up -d`` — a name nothing creates.
* ``cp .env.example .env`` — the file shipped is ``.env.sample``.

Nothing connected the two lists, which is the same defect ``#150``, ``#156`` and
``#157`` were: a thing that silently does nothing instead of failing. The rules
below are deliberately narrow — each requires a file *extension* or a ``.sample``
counterpart — so that files the reader is told to create (``docker-compose.yml``,
``.env``, ``nginx.conf``) do not register as broken promises.

A later addition, and the same defect one level down: a link can name a document
that exists and a *section of it* that does not. ``MD_LINK`` below throws the
``#fragment`` away on purpose and nothing else ever read it, so ten
cross-references pointed at headings no document has — four of them in
``README.md``, the first page a stranger reads. The anchor and relative-target
rules at the bottom of this module close that half.
"""

import posixpath
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

# A script the docs tell the reader to execute from the repository root. The
# extension is what keeps plain directory listings out: docs/testing.md shows
# `./tmp/tests/videos/` as a path, not as a command, and a looser pattern would
# report it.
SCRIPT_CALL = re.compile(r"\./([A-Za-z0-9_][A-Za-z0-9_./-]*\.(?:sh|py))\b")

# A compose/conda file handed to `-f`.
DASH_F_FILE = re.compile(r"-f\s+([A-Za-z0-9_][A-Za-z0-9_./-]*\.ya?ml)\b")

# A `cp <source> <dest>` whose source is a sample shipped by the repository.
SAMPLE_COPY = re.compile(
    r"\bcp\s+([A-Za-z0-9_.][A-Za-z0-9_./-]*\.(?:sample|example))\b"
)

# A relative Markdown link to another document, `#anchor` stripped. Scanned over
# the whole file rather than over fenced blocks alone, unlike the four patterns
# above: prose mentions a *command* in passing, but it never mentions a link in
# passing — a link is clicked, and a dead relative link in a GitHub-rendered
# document answers 404.
MD_LINK = re.compile(r"\[[^\]]*\]\((?!\w+:)([^)#\s]+\.md)(?:#[^)\s]*)?\)")

# A YAML file the documentation names in backticks. The workflow tables of
# docs/contributing.md and docs/development.md named `tests.yml` and
# `docker-build.yml`, neither of which has ever existed in this repository
# (the real ones are ci.yml, release.yml, build-image.yml, refresh-ytdlp.yml
# and pr-labeler.yml), and nothing compared the two lists.
BACKTICKED_YAML = re.compile(r"`([A-Za-z0-9_][A-Za-z0-9_./-]*\.ya?ml)`")

# `` `tests/test_core_functions.py` `` or `` `conftest.py` `` anywhere in the prose.
BACKTICKED_PY = re.compile(r"`([A-Za-z0-9_][A-Za-z0-9_./-]*\.py)`")

# `pytest tests/x.py`, `python -m pytest tests/x.py::Class::test`, `python run.py`
# inside a fenced block. The `::` selector is left off the capture.
COMMAND_PY = re.compile(
    r"(?:pytest|python3?)\s+(?:-m\s+pytest\s+)?([A-Za-z0-9_][A-Za-z0-9_./-]*\.py)\b"
)

# A raw.githubusercontent.com URL pointing into *this* repository's own tree.
# Scoped to the owner/repo so that URLs for Yann's other projects (README.md
# links one for LatentNoise/content) are not read as promises made here.
OWN_RAW_URL = re.compile(
    r"raw\.githubusercontent\.com/EgalitarianMonkey/hometube/[^/\s]+/([^\s)\"']+)"
)

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None, reason="git is not available on this machine"
)


def tracked_files():
    """Every path git actually tracks.

    `Path.exists()` is the wrong question and is the trap this whole module
    exists for: `deploy.sh` sits in the working tree of anyone who wrote one,
    while being absent from every clone because `.gitignore` excludes it.
    """
    result = subprocess.run(
        ["git", "ls-files"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return set(result.stdout.split())


def doc_sources():
    sources = sorted((REPO_ROOT / "docs").glob("*.md"))
    sources += sorted((REPO_ROOT / "docs").glob("**/*.md"))
    sources += [REPO_ROOT / "README.md", REPO_ROOT / "CONTRIBUTING.md"]
    return [path for path in dict.fromkeys(sources) if path.exists()]


def fenced_lines():
    """Every (file, lineno, line) inside a fenced code block in the docs.

    Only fenced blocks, for the reason test_makefile_contract.py gives: prose
    mentions commands in passing, code blocks promise them.
    """
    for path in doc_sources():
        in_fence = False
        for lineno, raw in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if raw.lstrip().startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                yield path.relative_to(REPO_ROOT), lineno, raw


def references(pattern):
    """(file, lineno, captured path) for every fenced line matching `pattern`."""
    found = []
    for path, lineno, line in fenced_lines():
        for match in pattern.finditer(line):
            found.append((path, lineno, match.group(1)))
    return found


def report(broken):
    return "\n".join(f"{path}:{lineno} → {target}" for path, lineno, target in broken)


def test_every_documented_script_is_in_the_repository():
    """`./deploy.sh` was documented six times and is in no clone."""
    tracked = tracked_files()
    broken = [
        (path, lineno, f"`./{target}`")
        for path, lineno, target in references(SCRIPT_CALL)
        if target not in tracked
    ]
    assert not broken, (
        "the docs tell the reader to run scripts the repository does not ship:\n"
        + report(broken)
        + "\n(a file present in your working tree but gitignored is not shipped)"
    )


def test_every_compose_file_passed_to_dash_f_exists_or_has_a_sample():
    """`-f docker-compose.prod.yml` named a file no documented step creates.

    A file the reader is told to create is legitimate — but only if the
    repository ships the sample it is created from, which is what the
    prerequisites section copies.
    """
    tracked = tracked_files()
    broken = [
        (path, lineno, f"`-f {target}`")
        for path, lineno, target in references(DASH_F_FILE)
        if target not in tracked and f"{target}.sample" not in tracked
    ]
    assert not broken, (
        "the docs pass files to -f that are neither tracked nor generated from a "
        "tracked .sample:\n" + report(broken)
    )


def test_every_copied_sample_is_in_the_repository():
    """`cp .env.example .env` — the shipped file is `.env.sample`."""
    tracked = tracked_files()
    broken = [
        (path, lineno, f"`cp {target}`")
        for path, lineno, target in references(SAMPLE_COPY)
        if target not in tracked
    ]
    assert (
        not broken
    ), "the docs copy sample files the repository does not ship:\n" + report(broken)


def test_every_self_referencing_raw_url_resolves():
    """The worst of the family: `curl -sSL <404> | bash`.

    `curl -sSL` has neither `-f` nor a visible error, so a 404 exits 0 and the
    body — GitHub's `404: Not Found` — goes straight into the interpreter.
    """
    tracked = tracked_files()
    broken = [
        (path, lineno, f"raw URL → {target}")
        for path, lineno, target in references(OWN_RAW_URL)
        if target not in tracked
    ]
    assert not broken, (
        "the docs download files from this repository that are not on main:\n"
        + report(broken)
        + "\n(these URLs return 404, and a piped `curl -sSL` feeds that to a shell)"
    )


def whole_file_references(pattern):
    """(file, lineno, captured path) for every line of the docs, fences included.

    The two rules below are about links and file names rather than commands, and
    those promise something wherever they are written — see `MD_LINK`.
    """
    found = []
    for path in doc_sources():
        for lineno, raw in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            for match in pattern.finditer(raw):
                found.append((path.relative_to(REPO_ROOT), lineno, match.group(1)))
    return found


def test_every_relative_document_link_resolves():
    """`docs/development.md` linked `automatic-ytdlp-updates.md`, which is in no clone.

    The real document is `docs/architecture/ytdlp-version-management.md`. On
    GitHub a dead relative link renders as a normal link and answers 404 on
    click, which is the same silence as the rest of this module's subjects.
    """
    tracked = tracked_files()
    broken = []
    for path, lineno, target in whole_file_references(MD_LINK):
        resolved = posixpath.normpath((path.parent / target).as_posix())
        if resolved not in tracked:
            broken.append((path, lineno, f"[...]({target}) → {resolved}"))
    assert (
        not broken
    ), "the docs link to documents that are not in the repository:\n" + report(broken)


def test_every_yaml_file_the_docs_name_is_one_the_repository_has():
    """The workflow tables named `tests.yml` and `docker-build.yml` for a year.

    Matched by basename, not by path, because the docs name a workflow both
    ways — `.github/workflows/ci.yml` in one guide and `` `ci.yml` `` in the
    other's table. A file the reader is told to *create* is legitimate when the
    repository ships the sample it is created from, the same exemption the
    `-f` rule above makes.
    """
    basenames = {Path(name).name for name in tracked_files()}
    samples = {
        Path(name).name.removesuffix(".sample")
        for name in tracked_files()
        if name.endswith(".sample")
    }
    broken = [
        (path, lineno, f"`{target}`")
        for path, lineno, target in whole_file_references(BACKTICKED_YAML)
        if Path(target).name not in basenames and Path(target).name not in samples
    ]
    assert not broken, (
        "the docs name YAML files the repository does not ship:\n"
        + report(broken)
        + "\n(a workflow table that names a workflow nobody wrote describes a "
        "CI pipeline that does not exist)"
    )


def test_every_python_file_the_docs_name_is_one_the_repository_has():
    """Four modules named in the guides were deleted in the #83 refactor.

    `docs/testing.md` documented a whole section on `test_utils.py` and a
    `scripts/check_tests.py` verification script; `docs/development.md` offered
    `python -m pytest tests/test_utils.py -v` as a copy-pasteable command;
    `docs/architecture/intelligent-caching.md` cited "11 unit tests" in
    `tests/test_url_info_reuse.py`; and `generic-file-naming.md` told the reader
    to run `pytest tests/test_generic_file_naming.py`. All four existed once and
    none has been in a clone for a year.

    The sibling rule above matched YAML by basename only, which is why a `.py`
    could rot unnoticed. Here a reference *with* a directory must resolve at
    exactly that path — `tests/test_utils.py` is a claim about where a file is —
    while a bare name is matched by basename, because the prose legitimately
    says `` `config.py` `` for `app/config.py`.
    """
    tracked = tracked_files()
    basenames = {Path(name).name for name in tracked}

    broken = []
    for path, lineno, target in whole_file_references(BACKTICKED_PY) + references(
        COMMAND_PY
    ):
        resolved = target in tracked if "/" in target else target in basenames
        if not resolved:
            broken.append((path, lineno, target))

    assert not broken, (
        "the docs name Python files the repository does not ship:\n"
        + report(sorted(set(broken)))
        + "\n(a guide that tells a contributor to run a test module nobody "
        "wrote describes a suite that does not exist)"
    )


def test_the_parsers_actually_find_something():
    """Guard the guards: four rules that match nothing would all pass."""
    assert len(tracked_files()) > 50, "git ls-files returned almost nothing"
    assert any(True for _ in fenced_lines()), "the code-fence parser found no lines"

    copies = {target for _, _, target in references(SAMPLE_COPY)}
    assert (
        ".env.sample" in copies and "docker-compose.yml.sample" in copies
    ), f"the `cp <sample>` parser is broken — found {copies}"

    dash_f = {target for _, _, target in references(DASH_F_FILE)}
    assert "environment.yml" in dash_f, f"the `-f` parser is broken — found {dash_f}"

    links = {target for _, _, target in whole_file_references(MD_LINK)}
    assert (
        len(links) > 10 and "docs/installation.md" in links
    ), f"the Markdown-link parser is broken — found {sorted(links)[:5]}"

    yamls = {
        Path(target).name for _, _, target in whole_file_references(BACKTICKED_YAML)
    }
    assert {
        "ci.yml",
        "release.yml",
        "refresh-ytdlp.yml",
    } <= yamls, (
        f"the backticked-YAML parser no longer finds the workflows — found {yamls}"
    )

    pys = {
        target
        for _, _, target in whole_file_references(BACKTICKED_PY)
        + references(COMMAND_PY)
    }
    assert {"app/main.py", "conftest.py", "run.py"} <= pys, (
        "the Python-reference parsers no longer find the files the guides name "
        f"— found {sorted(pys)[:8]}"
    )


def test_a_gitignored_script_does_not_count_as_shipped():
    """Pin the distinction the whole module rests on.

    `deploy.sh` is matched by `.gitignore`, so even when it exists on a
    maintainer's disk it reaches nobody who clones. If this ever starts failing,
    `deploy.sh` became a tracked file and the docs may reference it again.
    """
    assert "deploy.sh" not in tracked_files()
    ignored = subprocess.run(
        ["git", "check-ignore", "deploy.sh"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert ignored.returncode == 0, (
        "deploy.sh is no longer gitignored — if it is now shipped, this test and "
        "the deployment guide should both be revisited"
    )


# ---------------------------------------------------------------------------
# Anchors: a link can name a document that exists and a section that does not.
# ---------------------------------------------------------------------------

# `[text](other.md#section)` or `[text](#section)` — the target may be empty,
# which is the same-document form. Scheme-qualified URLs are excluded: an
# anchor on github.com is not this repository's claim to keep.
ANCHOR_LINK = re.compile(r"\[[^\]]*\]\((?!\w+:)([^)\s#]*)#([^)\s]+)\)")

# Any relative link target, whatever its extension, `#fragment` included so it
# can be split off. The `.md`-only rule above is kept as it is — this one is
# what catches `../app/tmp_files.py` (one `..` short, so it resolved to
# `docs/app/...`) and `../../actions/workflows/ci.yml` (no such directory).
RELATIVE_LINK = re.compile(r"\[[^\]]*\]\((?!\w+:|#)([^)\s]+)\)")

# `<a id="x">` / `<a name="x">`: an anchor a document declares by hand rather
# than through a heading. None exists today; the rule reads them so that adding
# one does not turn a working link red.
HTML_ANCHOR = re.compile(r"<a\s[^>]*(?:id|name)=[\"']([^\"']+)[\"']", re.IGNORECASE)

# Everything github-slugger strips out of a heading before slugging it:
# punctuation, symbols and emoji — i.e. whatever is not a word character, a
# hyphen or whitespace. `\w` is Unicode-aware here, so accented letters stay.
NOT_IN_SLUG = re.compile(r"[^\w\s-]", re.UNICODE)

# The inline markup a heading renders away: images, links (the text survives),
# code spans, bold/italic/strikethrough, and raw HTML tags.
INLINE_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
INLINE_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
INLINE_EMPHASIS = re.compile(r"\*\*|__|\*|~~")
HTML_TAG = re.compile(r"<[^>]+>")

HEADING = re.compile(r"(#{1,6})\s+(.*)")


def rendered_lines():
    """(file, lineno, line) for every doc line a reader can actually click.

    Fenced blocks are skipped because a link inside one is printed, not
    rendered; HTML comments are skipped for the same reason, and that exclusion
    is load-bearing rather than theoretical — `README.md` carries a commented-out
    `![Application Demo](./docs/images/options_ui_demo.gif)` for an image the
    repository does not ship, which is not a broken promise to anyone because
    nothing renders it.
    """
    for path in doc_sources():
        in_fence = False
        in_comment = False
        for lineno, raw in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if raw.lstrip().startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            line = raw
            if in_comment:
                if "-->" not in line:
                    continue
                line = line.split("-->", 1)[1]
                in_comment = False
            while "<!--" in line:
                before, rest = line.split("<!--", 1)
                if "-->" in rest:
                    line = before + rest.split("-->", 1)[1]
                else:
                    line = before
                    in_comment = True
                    break
            if line.strip():
                yield path.relative_to(REPO_ROOT), lineno, line


def slugify(heading_text):
    """GitHub's heading anchor for `heading_text`.

    `github-slugger`, which is what GitHub runs: render the inline markup away,
    lowercase, drop everything that is not a word character / hyphen /
    whitespace, then turn each remaining whitespace character into a hyphen.
    Two consequences this repository's headings hit constantly, and that every
    hand-written anchor here got wrong at least once:

    * a leading emoji leaves the space behind it, so `## 🚨 Troubleshooting`
      is `#-troubleshooting` and not `#troubleshooting`;
    * `&` is dropped but the spaces around it are not, so
      `## 🏆 Quality System & Download Strategies` is
      `#-quality-system--download-strategies`, with two hyphens.
    """
    text = INLINE_IMAGE.sub(r"\1", heading_text)
    text = INLINE_LINK.sub(r"\1", text)
    text = HTML_TAG.sub("", text)
    text = text.replace("`", "")
    text = INLINE_EMPHASIS.sub("", text)
    return re.sub(r"\s", "-", NOT_IN_SLUG.sub("", text.strip().lower()))


def anchors_of(path):
    """Every fragment a reader can reach inside `path`.

    Duplicate headings get GitHub's `-1`, `-2` suffixes — `docs/installation.md`
    genuinely has two `### Prerequisites`, so `#prerequisites-1` is a real
    target and dropping the suffixes would make it look dead.
    """
    seen, found = {}, set()
    in_fence = False
    for raw in path.read_text(encoding="utf-8").splitlines():
        if raw.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue  # `# comment` in a shell example is not a heading
        found.update(HTML_ANCHOR.findall(raw))
        match = HEADING.match(raw)
        if not match:
            continue
        base = slugify(match.group(2))
        if not base:
            continue
        count = seen.get(base, 0)
        seen[base] = count + 1
        found.add(base if count == 0 else f"{base}-{count}")
    return found


def anchor_references():
    """(file, lineno, target doc, fragment, as written) for every in-repo anchor.

    A target outside the tree is left to `test_every_relative_link_target_...`
    below: reporting it twice would say the link is broken for two reasons when
    the reader only needs the first.
    """
    tracked = tracked_files()
    for path, lineno, line in rendered_lines():
        for match in ANCHOR_LINK.finditer(line):
            target, fragment = match.group(1), match.group(2)
            shown = f"[...]({target}#{fragment})"
            if not target:
                yield path, lineno, path, fragment, shown
                continue
            if not target.endswith(".md"):
                continue  # `file.py#L44` is a line number, not a heading
            resolved = posixpath.normpath((path.parent / target).as_posix())
            if resolved in tracked:
                yield path, lineno, Path(resolved), fragment, shown


def test_every_in_repo_anchor_resolves():
    """`README.md` sent four of its "learn more" links to sections that are gone.

    The usage guide was reorganised and the README was not: `#-sponsorblock-
    integration` lost its `(YouTube)`, `## 🏆 Quality Profiles & Download Modes`
    became `## 🏆 Quality System & Download Strategies`, and `## 📺 Basic Video
    Download` was absorbed into `## 🎯 Getting Started`. A dead fragment is the
    quietest failure in this whole module's family: GitHub renders the link
    normally, answers 200, and drops the reader at the top of the right page —
    so it never looks broken, it just silently stops answering the question the
    link text asked.
    """
    cache = {}
    broken = []
    for path, lineno, doc, fragment, shown in anchor_references():
        key = doc.as_posix()
        if key not in cache:
            cache[key] = anchors_of(REPO_ROOT / doc)
        if fragment not in cache[key]:
            broken.append((path, lineno, f"{shown} → no `#{fragment}` in {key}"))
    assert not broken, (
        "the docs link to sections that no document has:\n"
        + report(broken)
        + "\n(GitHub answers 200 and lands the reader at the top of the page, "
        "so this never reads as a broken link)"
    )


def test_every_relative_link_target_is_in_the_repository():
    """`docs/architecture/` counted its `../` wrong, and `docs/README.md` hid it.

    Three links in `generic-file-naming.md` were one `..` short — from
    `docs/architecture/`, `../app/tmp_files.py` is `docs/app/tmp_files.py` — and
    `../README.md` resolved to `docs/README.md`, a file that does exist, which is
    exactly why the `.md`-only rule above passed it for a year. Widening the rule
    to every extension is what makes the depth mistake visible.
    """
    tracked = tracked_files()
    directories = {posixpath.dirname(name) for name in tracked} - {""}
    broken = []
    for path, lineno, line in rendered_lines():
        for match in RELATIVE_LINK.finditer(line):
            target = match.group(1).split("#")[0]
            if not target:
                continue
            resolved = posixpath.normpath((path.parent / target).as_posix())
            if resolved in tracked or resolved.rstrip("/") in directories:
                continue
            broken.append((path, lineno, f"[...]({target}) → {resolved}"))
    assert not broken, (
        "the docs link to paths that are in no clone:\n"
        + report(broken)
        + "\n(a relative link one `..` short can still resolve to a real file, "
        "which is how these survived the `.md`-only rule above)"
    )


def test_the_anchor_parser_actually_finds_something():
    """Guard the two guards above: parsers that match nothing would both pass.

    The three slug forms are asserted by name because each is a rule the
    hand-written anchors in this repository got wrong at least once: the
    leading hyphen an emoji leaves behind, the doubled hyphen `&` leaves
    behind, and the `-1` suffix a duplicated heading gets.
    """
    assert any(True for _ in rendered_lines()), "the rendered-line parser found nothing"

    seen = list(anchor_references())
    assert len(seen) >= 10, f"the anchor parser found only {len(seen)} anchors"

    usage = anchors_of(REPO_ROOT / "docs" / "usage.md")
    assert "-sponsorblock-integration-youtube" in usage, "emoji + parenthesis slug"
    assert "-quality-system--download-strategies" in usage, "`&` leaves two hyphens"
    assert "-getting-started" in usage, "leading emoji leaves a leading hyphen"

    installation = anchors_of(REPO_ROOT / "docs" / "installation.md")
    assert "prerequisites-1" in installation, "a duplicated heading keeps its suffix"

    # The exclusions are load-bearing, so they are asserted rather than trusted.
    commented = [
        line for _, _, line in rendered_lines() if "options_ui_demo.gif" in line
    ]
    assert not commented, "the HTML-comment exclusion stopped working"
