"""Guards on the contract between the published image, the sample compose file
and the documents that describe them.

These are not characterisation tests. They pin defects that were public and
silent, in the same family as the Makefile's catch-all, the deployment guide's
absent files, the conda environment's drifted pin list, ``run.py``'s
``STREAMLIT_PORT`` and the Streamlit config the image's ``CMD`` overrode: *a
thing that silently does the wrong thing instead of failing.*

``docs/docker.md`` is the guide a stranger reads before running anything, and it
described a container this project does not publish:

* It offered three image tags, and **two of them do not exist**. Nothing builds
  a ``main`` tag — only ``release.yml`` (on a ``v*`` tag) and
  ``refresh-ytdlp.yml`` (daily, when yt-dlp moves) call ``build-image.yml`` with
  ``push: true``, while ``ci.yml`` builds with ``push: false`` — and ``2.4.1``,
  the version it gave as an example, was never released. ``docker pull`` on
  either answers ``manifest unknown``.
* The yaml block presented as *the content of* ``docker-compose.yml.sample`` was
  not that file: no ``env_file``, no ``TZ``, volumes the file does not use, two
  ``STREAMLIT_*`` variables it does not set, and none of the three
  ``*_DOCKER_HOST`` variables it requires — two of them declared ``:?``, which
  stops ``docker compose up`` outright when they are unset. Those three were
  documented nowhere in the guide.
* It listed ``STREAMLIT_SERVER_PORT`` and ``STREAMLIT_SERVER_ADDRESS`` as
  configuration knobs. The address is not one: the ``CMD`` passes
  ``--server.address`` and a command-line flag wins over an environment
  variable. The port is worse than not working — it works, and leaves ``EXPOSE``
  and the ``HEALTHCHECK``'s hard-coded port behind, so the container runs
  reported unhealthy.
* Its troubleshooting section gave ``docker exec -it hometube /bin/bash`` as
  *the* way to get a shell in the container, and the image has no bash. The
  base is Alpine (busybox ``sh`` and ``ash``), this Dockerfile adds only
  ``tini``, ``ca-certificates``, ``curl`` and ``deno``, and it creates its own
  user with ``-s /bin/sh``. The command answers ``exec: "/bin/bash": stat
  /bin/bash: no such file or directory`` — measured on the published image
  rather than reasoned: ``ghcr.io/egalitarianmonkey/hometube:latest`` was read
  straight from the registry over HTTP and its layers carry ``/bin/sh``,
  ``/bin/ash`` and ``/bin/busybox`` and no bash at all.
* And the ``ENV`` block set ``STREAMLIT_HEADLESS``, which is not a name
  Streamlit reads. It builds one variable per option, always
  ``STREAMLIT_<SECTION>_<OPTION>``, so the name is ``STREAMLIT_SERVER_HEADLESS``.
  The ``CMD`` passes ``--server.headless=true`` too, which is why no container
  ever showed the omission.

The rules below decide nothing about how the image should be configured. They
make the two sides state the same thing: a tag a document offers must be one the
workflows publish, a variable the sample file requires must be documented, a
variable the tree sets must be one something reads, a knob the documents offer
must be one the launch command leaves alone, and a program or path a documented
``docker exec`` names must be one the image actually has.

Everything is derived from the tree. The flags, ports and environment come from
the Dockerfile; the tag shapes from the two workflows that publish; the required
variables from the sample compose file; the programs and directories the image
has from the Dockerfile's own ``apk add``, ``adduser -s``, ``ENTRYPOINT``,
``mkdir`` and ``WORKDIR``; and the set of environment variables
Streamlit honours from ``streamlit.web.cli`` — the click command ``streamlit
run`` is, which is what actually reads the environment — rather than from this
module's reading of Streamlit's naming rules. Streamlit is a core dependency, so
the harness needs no network, no container runtime and no external tool, and it
runs in CI.

``tests/`` is outside the scan on purpose: this module and
``test_launcher_contract.py`` both name dead variables in prose in order to pin
them, and a scan that read its own docstring would have nothing to say. For the
same reason the scan matches *assignments* (``NAME=`` and ``"NAME"``) rather
than any occurrence of a name — the Dockerfile's comment names the dead variable
deliberately.

Two rules are about the base image rather than about a document, and they pin an
outage rather than a lie: on 2026-12-20 ``jauderho/yt-dlp`` purged ``apk-tools``
from its own final layer, and because the ``FROM`` here is unpinned on purpose,
HomeTube inherited it the moment it was published. Every ``apk`` line exited
**127** with ``apk: not found``, and the image stopped building altogether —
CI's ``docker-build`` with it, on ``main`` as much as on a pull request. The
build hands the package manager back now, and the two rules hold the order (the
restore before the first use) and the pair (``/sbin/apk`` is useless without the
library it is linked against). This one was never silent, which makes it the
odd member of the family above: it failed loudly, and only in a job nobody
reads until a release needs it.

Four of the seventeen rules exist only to stop the other thirteen passing on nothing:
a ``CMD`` that was never found, a table parser that silently matched zero rows,
a tag scan that found no image reference, or a ``docker exec`` parse that
yielded no command would make every assertion above vacuously true. The third
of them also asserts that a ``--virtual .build-deps`` package is *not* derived
as provided: that group is removed by ``apk del`` before the layer is
committed, so a parse that swallowed it would vouch for programs the published
image does not carry.
"""

import functools
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE = REPO_ROOT / "Dockerfile"
COMPOSE_SAMPLE = REPO_ROOT / "docker-compose.yml.sample"
DOCKER_GUIDE = REPO_ROOT / "docs" / "docker.md"
RELEASE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release.yml"
REFRESH_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "refresh-ytdlp.yml"

# The files that configure or describe the container. `tests/` is excluded (see
# the module docstring), and so is everything untracked: a developer's own
# `docker-compose.yml` or `.env` is not a claim this project makes.
SCANNED_TEXT_FILES = (
    [DOCKERFILE, COMPOSE_SAMPLE, REPO_ROOT / ".env.sample", REPO_ROOT / "run.py"]
    + sorted((REPO_ROOT / "docs").rglob("*.md"))
    + [REPO_ROOT / "README.md"]
)

# `CMD ["python","-m","streamlit", ...]` — the exec form, which is what the
# Dockerfile uses and the only form whose arguments can be read without a shell.
CMD_LINE = re.compile(r"^\s*CMD\s+(\[.*\])\s*$", re.MULTILINE)

# `--server.enableCORS=false`, as Streamlit's own CLI accepts it.
CMD_FLAG = re.compile(r"^--([A-Za-z]\w*\.\w+)=(.*)$")

# The `ENV` instruction, including its backslash continuations, and one
# `NAME=value` out of it.
ENV_INSTRUCTION = re.compile(r"^\s*ENV\s+((?:[^\n]*\\\n)*[^\n]*)$", re.MULTILINE)
ENV_ASSIGNMENT = re.compile(r"\b([A-Z][A-Z0-9_]*)=(\S*)")

# `EXPOSE 8501`, and the port the health check probes out of
# `wget -qO- http://127.0.0.1:8501/_stcore/health`.
EXPOSE_LINE = re.compile(r"^\s*EXPOSE\s+(\d+)\s*$", re.MULTILINE)
HEALTHCHECK_URL_PORT = re.compile(r"https?://[\w.]+:(\d+)/")

# A `STREAMLIT_*` variable the tree *sets*: `NAME=value` in a Dockerfile, a
# compose file or a shell line, or `"NAME"` in the JSON of a task definition.
STREAMLIT_ASSIGNED = re.compile(r"\b(STREAMLIT_[A-Z0-9_]+)(?=\s*=)")
STREAMLIT_QUOTED = re.compile(r'"(STREAMLIT_[A-Z0-9_]+)"')

# A row of one of the guide's variable tables: the first cell, backticked.
TABLE_ROW_VARIABLE = re.compile(r"^\|\s*`([A-Z][A-Z0-9_]*)`\s*\|", re.MULTILINE)

# `${VAR}`, `${VAR:-default}`, `${VAR:?message}` as compose interpolates them.
COMPOSE_INTERPOLATION = re.compile(r"\$\{([A-Z][A-Z0-9_]*)[:}\-?]")

# The container side of a published port: `- "${PORT:-8501}:8501"`.
COMPOSE_PUBLISHED_PORT = re.compile(r'^\s*-\s*"[^"]*:(\d+)"\s*$', re.MULTILINE)

# A full image reference with a tag, as a document offers it to a reader.
IMAGE_REFERENCE = re.compile(r"ghcr\.io/[\w-]+/hometube:([A-Za-z0-9._<>-]+)")

# The registry and repository part of any image reference a document names, with
# or without a tag: everything up to the first character a repository name
# cannot contain.
IMAGE_REPOSITORY = re.compile(r"ghcr\.io/[^\s:@`\"')]+")

# `docker exec -it hometube /bin/bash`, as a document hands it to a reader. The
# `compose` form is accepted too, and a leading prompt marker is tolerated.
DOCKER_EXEC_LINE = re.compile(
    r"^\s*(?:[$#]\s+)?docker\s+(?:compose\s+)?exec\s+(.+?)\s*$", re.MULTILINE
)

# `docker exec` flags that swallow the following token, so the container name is
# not mistaken for one of their values. Everything else that starts with `-` is
# a boolean (`-it`, `--privileged`) or carries its value with `=`.
DOCKER_EXEC_VALUE_FLAGS = frozenset(
    {
        "-e",
        "--env",
        "--env-file",
        "-u",
        "--user",
        "-w",
        "--workdir",
        "--detach-keys",
    }
)

# `RUN apk add --no-cache tini ca-certificates curl deno`. A `--virtual` install
# is deliberately *not* matched: those are the build deps, and `apk del
# .build-deps` removes them before the layer is committed, so a program they
# provide is not in the published image.
APK_ADD = re.compile(r"^\s*(?:RUN\s+)?apk\s+add\s+([^\n]*)$", re.MULTILINE)

# `COPY --from=apktools /sbin/apk /sbin/apk` — the restore of the package
# manager the base deletes from itself. The source path is what the rule reads,
# not the stage name.
COPY_FROM = re.compile(r"^\s*COPY\s+--from=(\S+)\s+(.+?)\s+(\S+)\s*$", re.MULTILINE)

# An `apk` in command position: the start of a RUN, or after a shell separator
# inside one. Position matters rather than occurrence, because the stage name
# `apktools` and the path `/lib/apk/exec` both carry the three letters without
# invoking anything.
APK_COMMAND = re.compile(r"(?:^|&&|\|\||;)[ \t]*(?:RUN[ \t]+)?apk[ \t]+", re.MULTILINE)

# A `FROM`, for scoping a rule to the stage that becomes the published image.
FROM_LINE = re.compile(r"^\s*FROM\s+\S+", re.MULTILINE)

# The login shell the Dockerfile gives its own user, and the entrypoint it
# relies on: two absolute program paths the image is asserted to have.
ADDUSER_SHELL = re.compile(r"^\s*adduser\b[^\n]*?-s\s+(/\S+)", re.MULTILINE)
ENTRYPOINT_LINE = re.compile(r"^\s*ENTRYPOINT\s+(\[.*\])\s*$", re.MULTILINE)

# The directories the image creates, and the working directory it sets.
MKDIR_LINE = re.compile(r"^\s*mkdir\s+(?:-\S+\s+)*([^\n]*)$", re.MULTILINE)
WORKDIR_LINE = re.compile(r"^\s*WORKDIR\s+(\S+)\s*$", re.MULTILINE)

# `container_name: hometube` in the sample compose file — the name the guide's
# own `docker exec` lines address.
COMPOSE_CONTAINER_NAME = re.compile(r"^\s*container_name:\s*(\S+)\s*$", re.MULTILINE)

# A volume target in the sample compose file, long form and short form.
COMPOSE_TARGET = re.compile(r"^\s*target:\s*(/\S+)\s*$", re.MULTILINE)
COMPOSE_SHORT_MOUNT = re.compile(r"^\s*-\s*\"[^\"]*:(/[^\":]+)\"\s*$", re.MULTILINE)

# Where a package manager puts an executable, for mapping an apk package name
# onto the absolute paths a program of that name could occupy.
BIN_DIRS = ("/bin", "/usr/bin", "/sbin", "/usr/sbin", "/usr/local/bin")

# Programs whose basename makes them an interactive shell. A document that
# execs one of these is making a claim about the image's filesystem, which is
# the claim `/bin/bash` got wrong.
SHELL_NAMES = frozenset({"sh", "ash", "bash", "dash", "zsh", "ksh", "fish", "csh"})

# The tag templates the publishing workflows feed to the registry:
# `type=semver,pattern={{version}}` and `type=raw,value=latest` in release.yml,
# and `${BASE}:yt-dlp-${YTDLP}` in the refresh workflow's shell heredoc.
METADATA_SEMVER_PATTERN = re.compile(r"type=semver,pattern=(\S+)")
METADATA_RAW_VALUE = re.compile(r"type=raw,value=(\S+)")
SHELL_TAG_TEMPLATE = re.compile(r"^\s*\$\{BASE\}:(\S+)\s*$", re.MULTILINE)

# What a version looks like in a published tag, and how a document is allowed to
# spell the same thing as a placeholder. This is the one piece of knowledge the
# module supplies rather than derives: a workflow template says `{{version}}`,
# and only a human knows that `X.Y.Z` is how a guide writes an example of one.
_VERSION = r"(?:\d+\.\d+\.\d+(?:[-.][0-9A-Za-z.]+)?|X\.Y\.Z|<version>)"
_MAJOR_MINOR = r"(?:\d+\.\d+|X\.Y)"
_MAJOR = r"(?:\d+|X)"
_YTDLP_VERSION = r"(?:\d{4}\.\d{2}\.\d{2}|<version>|<date>)"
TEMPLATE_TOKENS = {
    "{{version}}": _VERSION,
    "{{major}}.{{minor}}": _MAJOR_MINOR,
    "{{major}}": _MAJOR,
    "${APP}": _VERSION,
    "${YTDLP}": _YTDLP_VERSION,
}


def _dockerfile_text():
    return DOCKERFILE.read_text(encoding="utf-8")


def _final_stage_text():
    """The Dockerfile from its last ``FROM`` on — the stage that is published.

    An earlier stage may legitimately have a package manager of its own; only
    the final one inherits the base's missing ``apk``.
    """
    text = _dockerfile_text()
    starts = [match.start() for match in FROM_LINE.finditer(text)]
    return text[starts[-1] :] if starts else text


def _without_comments(text):
    """``text`` with whole-line comments blanked, their newlines kept.

    Blanking rather than dropping keeps every offset, so a rule can still
    compare where two instructions sit relative to each other. The Dockerfile
    talks about ``apk`` at length in prose, including the command that removed
    it upstream, and none of that is an invocation.
    """
    return "\n".join(
        "" if line.lstrip().startswith("#") else line for line in text.split("\n")
    )


def _parse_cmd_flags():
    """The config options the image's launch command sets, and their values.

    Returns ``(argv, flags)`` so a rule can assert the command found is really a
    Streamlit launch before trusting the flags read out of it.
    """
    match = CMD_LINE.search(_dockerfile_text())
    if match is None:
        return [], {}
    argv = json.loads(match.group(1))
    flags = {}
    for token in argv:
        flag = CMD_FLAG.match(token)
        if flag:
            flags[flag.group(1)] = flag.group(2)
    return argv, flags


def _parse_env_assignments():
    """Every ``NAME=value`` of every ``ENV`` instruction in the Dockerfile."""
    assignments = {}
    for instruction in ENV_INSTRUCTION.finditer(_dockerfile_text()):
        body = instruction.group(1).replace("\\\n", " ")
        for name, value in ENV_ASSIGNMENT.findall(body):
            assignments[name] = value
    return assignments


PROBE = """
import json
from streamlit.web import cli as streamlit_cli
from streamlit import config as streamlit_config

run_command = streamlit_cli.main.commands["run"]
env_vars = sorted(
    parameter.envvar
    for parameter in run_command.params
    if isinstance(getattr(parameter, "envvar", None), str)
)
option_of_env_var = {
    option.env_var: key
    for key, option in streamlit_config._config_options_template.items()
}
print(
    json.dumps(
        {
            "env_vars": env_vars,
            "option_of": {
                name: option_of_env_var[name]
                for name in env_vars
                if name in option_of_env_var
            },
        }
    )
)
"""


@functools.lru_cache(maxsize=1)
def _streamlit_cli_facts():
    """The environment variables ``streamlit run`` reads, and their options.

    Streamlit builds one variable per config option — ``config_option.env_var``
    is ``STREAMLIT_`` plus the snake-cased key — and ``streamlit.web.cli`` hands
    each one to click as that parameter's ``envvar``. The click command is
    therefore the authoritative list of names that have any effect, which is why
    this module asks it instead of recomputing the naming rule.

    It asks in a subprocess for two reasons. ``tests/conftest.py`` replaces
    ``sys.modules["streamlit"]`` with a ``MagicMock`` for the whole suite, so the
    real package cannot be imported in process at all; and a throwaway ``HOME``
    and a scrubbed environment mean no developer's ``~/.streamlit/config.toml``
    and no stray ``STREAMLIT_*`` can change the answer.
    """
    with tempfile.TemporaryDirectory() as sandbox:
        completed = subprocess.run(
            [sys.executable, "-c", PROBE],
            capture_output=True,
            text=True,
            cwd=sandbox,
            env={"PATH": os.environ.get("PATH", ""), "HOME": sandbox},
            check=False,
        )
    assert (
        completed.returncode == 0
    ), f"could not ask Streamlit what it reads: {completed.stderr[-2000:]}"
    facts = json.loads(completed.stdout)
    return frozenset(facts["env_vars"]), facts["option_of"]


def _streamlit_env_vars_read_by_the_cli():
    return _streamlit_cli_facts()[0]


def _env_var_name_to_option(env_var, cli_env_vars):
    """``STREAMLIT_SERVER_HEADLESS`` → ``server.headless``, or ``None``.

    Derived by matching against the options the CLI knows rather than by
    splitting the name, which cannot be done unambiguously: ``server.headless``
    and a hypothetical ``server.head.less`` would share a variable name.
    """
    if env_var not in cli_env_vars:
        return None
    return _streamlit_cli_facts()[1].get(env_var)


def _streamlit_variables_the_tree_sets():
    """Every ``STREAMLIT_*`` variable the scanned files set, with its origin."""
    found = {}
    for path in SCANNED_TEXT_FILES:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for name in STREAMLIT_ASSIGNED.findall(text) + STREAMLIT_QUOTED.findall(text):
            found.setdefault(name, set()).add(path.relative_to(REPO_ROOT).as_posix())
    return found


def _documented_table_variables(path=DOCKER_GUIDE):
    """The variables the guide presents in a table, i.e. offers as knobs."""
    return set(TABLE_ROW_VARIABLE.findall(path.read_text(encoding="utf-8")))


def _quoted_compose_block():
    """The fenced yaml block the guide presents as the sample compose file.

    Found by its caption rather than by position: the block that follows the
    line naming ``docker-compose.yml.sample``.
    """
    lines = DOCKER_GUIDE.read_text(encoding="utf-8").splitlines()
    for index, line in enumerate(lines):
        if "docker-compose.yml.sample" not in line or not line.startswith("**"):
            continue
        for start in range(index + 1, min(index + 4, len(lines))):
            if lines[start].startswith("```"):
                body = []
                for text in lines[start + 1 :]:
                    if text.startswith("```"):
                        return "\n".join(body)
                    body.append(text)
    return None


def _published_tag_templates():
    """The tag shapes the two publishing workflows produce, as regexes."""
    release = RELEASE_WORKFLOW.read_text(encoding="utf-8")
    refresh = REFRESH_WORKFLOW.read_text(encoding="utf-8")

    templates = (
        METADATA_SEMVER_PATTERN.findall(release)
        + METADATA_RAW_VALUE.findall(release)
        + SHELL_TAG_TEMPLATE.findall(refresh)
    )

    patterns = []
    for template in templates:
        pattern = ""
        rest = template
        while rest:
            for token, fragment in TEMPLATE_TOKENS.items():
                if rest.startswith(token):
                    pattern += fragment
                    rest = rest[len(token) :]
                    break
            else:
                pattern += re.escape(rest[0])
                rest = rest[1:]
        patterns.append((template, re.compile(f"^{pattern}$")))
    return patterns


def _documented_image_tags():
    """Every tag a document offers inside a full ``ghcr.io/...`` reference."""
    found = {}
    for path in SCANNED_TEXT_FILES:
        if not path.is_file():
            continue
        for tag in IMAGE_REFERENCE.findall(path.read_text(encoding="utf-8")):
            found.setdefault(tag, set()).add(path.relative_to(REPO_ROOT).as_posix())
    return found


def _container_name():
    """The container the sample compose file names, hence the one the docs exec."""
    match = COMPOSE_CONTAINER_NAME.search(COMPOSE_SAMPLE.read_text(encoding="utf-8"))
    return match.group(1) if match else ""


def _documented_docker_exec_commands():
    """Every ``docker exec`` a document hands a reader, parsed.

    Yields ``(origin, argv)`` for the commands addressed to HomeTube's own
    container, where ``argv`` is the program and its arguments — the flags and
    the container name removed.
    """
    container = _container_name()
    commands = []
    for path in SCANNED_TEXT_FILES:
        if not path.is_file():
            continue
        origin = path.relative_to(REPO_ROOT).as_posix()
        for line in DOCKER_EXEC_LINE.findall(path.read_text(encoding="utf-8")):
            try:
                tokens = shlex.split(line)
            except ValueError:
                continue

            argv, target, index = [], None, 0
            while index < len(tokens):
                token = tokens[index]
                if token.startswith("-"):
                    if token in DOCKER_EXEC_VALUE_FLAGS:
                        index += 1
                elif target is None:
                    target = token
                else:
                    argv = tokens[index:]
                    break
                index += 1

            # Another project's container is not a claim about this image.
            if target == container and argv:
                commands.append((origin, argv))
    return commands


def _absolute_programs_the_image_provides():
    """The absolute program paths the Dockerfile accounts for.

    Derived three ways: the login shell it gives its own user, the entrypoint it
    launches, and the conventional locations of every package it ``apk add``s
    outside the throwaway ``.build-deps`` group. Installing a program therefore
    makes a document free to name it.
    """
    text = _dockerfile_text()
    provided = set(ADDUSER_SHELL.findall(text))

    entrypoint = ENTRYPOINT_LINE.search(text)
    if entrypoint:
        for token in json.loads(entrypoint.group(1)):
            if token.startswith("/"):
                provided.add(token)

    for arguments in APK_ADD.findall(text):
        words = arguments.split()
        if "--virtual" in words:
            continue
        for word in words:
            if not word.startswith("-"):
                provided.update(f"{directory}/{word}" for directory in BIN_DIRS)
    return provided


def _container_paths_the_image_creates():
    """The absolute directories the image is known to contain.

    The Dockerfile's ``mkdir`` and ``WORKDIR``, plus the volume targets the
    sample compose file mounts — a bind mount creates its target too.
    """
    text = _dockerfile_text()
    created = set(WORKDIR_LINE.findall(text))
    for arguments in MKDIR_LINE.findall(text):
        created.update(word for word in arguments.split() if word.startswith("/"))

    compose = COMPOSE_SAMPLE.read_text(encoding="utf-8")
    created.update(COMPOSE_TARGET.findall(compose))
    created.update(COMPOSE_SHORT_MOUNT.findall(compose))
    return created


# --------------------------------------------------------------------------- #
# The image's own declarations
# --------------------------------------------------------------------------- #


def test_every_streamlit_variable_the_tree_sets_is_one_streamlit_reads():
    """A ``STREAMLIT_*`` name that matches no option is read by nothing.

    This is the rule ``STREAMLIT_HEADLESS`` failed, in the ``ENV`` block of every
    published image, for as long as the line existed. The valid names come from
    the click command ``streamlit run`` is, so a Streamlit release that renames
    an option moves this rule with it.
    """
    cli_env_vars = _streamlit_env_vars_read_by_the_cli()
    unread = {
        name: sorted(origins)
        for name, origins in _streamlit_variables_the_tree_sets().items()
        if name not in cli_env_vars
    }
    assert not unread, (
        "these STREAMLIT_* variables are set but Streamlit reads none of them "
        f"(it reads STREAMLIT_<SECTION>_<OPTION>, {len(cli_env_vars)} names in "
        f"this version): {unread}"
    )


def test_the_env_block_never_contradicts_the_launch_command():
    """An ``ENV`` default and a ``CMD`` flag for the same option must agree.

    A command-line flag wins, so a contradiction here is a declaration the image
    silently ignores — the shape of the defect ``.streamlit/config.toml`` carried
    before the launch command's overrides were written down on their own lines.
    """
    _, flags = _parse_cmd_flags()
    cli_env_vars = _streamlit_env_vars_read_by_the_cli()

    contradictions = {}
    for name, value in _parse_env_assignments().items():
        if not name.startswith("STREAMLIT_"):
            continue
        option = _env_var_name_to_option(name, cli_env_vars)
        if option is None or option not in flags:
            continue
        if value.strip().lower() != flags[option].strip().lower():
            contradictions[name] = {"ENV": value, f"--{option}": flags[option]}

    assert not contradictions, (
        "the ENV block and the CMD set the same option to different values, and "
        f"the flag wins: {contradictions}"
    )


def test_the_container_port_is_the_same_on_all_three_sides():
    """``EXPOSE``, the health check and the sample's mapping name one port.

    The health check's URL is hard-coded, so a port changed anywhere else leaves
    it probing the old one and the container is reported unhealthy for as long as
    it runs — a failure that looks like a broken application.
    """
    text = _dockerfile_text()
    exposed = EXPOSE_LINE.search(text)
    probed = HEALTHCHECK_URL_PORT.search(text)
    published = COMPOSE_PUBLISHED_PORT.search(
        COMPOSE_SAMPLE.read_text(encoding="utf-8")
    )

    assert exposed and probed and published, (
        "could not read the three ports to compare: "
        f"EXPOSE={exposed}, health check={probed}, compose={published}"
    )
    assert exposed.group(1) == probed.group(1) == published.group(1), (
        f"EXPOSE says {exposed.group(1)}, the health check probes "
        f"{probed.group(1)} and the sample compose file publishes "
        f"{published.group(1)} on the container side"
    )


# --------------------------------------------------------------------------- #
# What the documents offer a reader
# --------------------------------------------------------------------------- #


def test_the_guide_offers_no_knob_the_launch_command_overrides():
    """A variable in a table is an offer; the ``CMD`` must leave it alone.

    ``STREAMLIT_SERVER_ADDRESS`` was offered with a default of ``0.0.0.0`` while
    the ``CMD`` passed ``--server.address`` itself, so setting it did nothing and
    said nothing. Prose may still *name* such a variable to explain why it is
    not a knob, which is why only table rows are read here.
    """
    _, flags = _parse_cmd_flags()
    cli_env_vars = _streamlit_env_vars_read_by_the_cli()

    overridden = {}
    for variable in _documented_table_variables():
        if not variable.startswith("STREAMLIT_"):
            continue
        option = _env_var_name_to_option(variable, cli_env_vars)
        if option in flags:
            overridden[variable] = f"--{option}={flags[option]}"

    assert not overridden, (
        "docs/docker.md offers these variables as configuration, but the image's "
        f"CMD sets the same options and a flag wins: {overridden}"
    )


def test_the_guide_does_not_offer_the_port_inside_the_container():
    """``STREAMLIT_SERVER_PORT`` works, and that is the problem.

    Nothing in the ``CMD`` pins it, so setting it really does move the server —
    away from the port ``EXPOSE`` and the health check name. The knob a reader
    wants is the host side of the mapping, so the guide must not present the
    internal port as configurable.
    """
    _, flags = _parse_cmd_flags()
    cli_env_vars = _streamlit_env_vars_read_by_the_cli()
    port_variable = next(
        (
            name
            for name in cli_env_vars
            if _env_var_name_to_option(name, cli_env_vars) == "server.port"
        ),
        None,
    )

    assert port_variable, "Streamlit no longer has a server.port option"
    assert "server.port" not in flags, (
        "the CMD now pins server.port, so this rule and the guide's explanation "
        "both need rewriting"
    )
    assert port_variable not in _documented_table_variables(), (
        f"docs/docker.md offers {port_variable} as configuration: setting it "
        "moves the server away from the port the health check probes"
    )


def test_the_quoted_sample_compose_block_is_the_sample_file():
    """A block captioned with a file name must be that file.

    The guide's block had drifted into a different container: no ``env_file``,
    volumes the file does not use, and none of the variables it requires. Same
    family as the deployment guide's absent scripts and the testing guide's
    absent modules — a document quoting the repository, wrongly.
    """
    quoted = _quoted_compose_block()
    assert quoted is not None, (
        "no fenced block follows the line naming docker-compose.yml.sample in "
        "docs/docker.md — the caption or the block moved"
    )
    assert quoted.strip() == COMPOSE_SAMPLE.read_text(encoding="utf-8").strip(), (
        "the yaml block docs/docker.md presents as docker-compose.yml.sample is "
        "not that file's content"
    )


def test_every_variable_the_sample_compose_needs_is_documented():
    """A variable the sample interpolates must be in the guide's tables.

    Two of the three host paths are declared ``:?``, so ``docker compose up``
    stops at once when they are unset — and all three were documented nowhere.
    The rule is one-directional on purpose: it requires that what the sample
    *needs* be documented, not that everything documented be used by the sample.
    """
    needed = set(
        COMPOSE_INTERPOLATION.findall(COMPOSE_SAMPLE.read_text(encoding="utf-8"))
    )
    undocumented = sorted(needed - _documented_table_variables())
    assert not undocumented, (
        "docker-compose.yml.sample interpolates these variables and "
        f"docs/docker.md documents none of them: {undocumented}"
    )


def test_every_image_tag_the_documents_offer_is_one_the_workflows_publish():
    """A tag a document names must be a tag something pushes.

    ``:main`` was offered as the development image and no workflow has ever
    built it: only ``release.yml`` and ``refresh-ytdlp.yml`` publish, and
    ``ci.yml`` builds with ``push: false``. The accepted shapes are derived from
    those two workflows, so adding a tag there makes it legal here.
    """
    patterns = _published_tag_templates()
    unpublished = {}
    for tag, origins in _documented_image_tags().items():
        if not any(pattern.match(tag) for _, pattern in patterns):
            unpublished[tag] = sorted(origins)

    assert not unpublished, (
        "these image tags are offered by a document and produced by no "
        f"workflow: {unpublished} (publishable shapes: "
        f"{[template for template, _ in patterns]})"
    )


def test_every_image_reference_the_documents_offer_is_one_docker_accepts():
    """A repository name must be lowercase, or Docker refuses the reference.

    Four guides wrote the image as ``ghcr.io/EgalitarianMonkey/hometube``,
    fifteen times: every ``docker run``, ``docker pull`` and compose ``image:``
    that ``docker.md``, ``deployment.md`` and ``installation.md`` offered, and
    the tag list in ``development.md``. Docker answers
    ``invalid reference format: repository name (EgalitarianMonkey/hometube)
    must be lowercase`` before it contacts any registry, so each of those
    commands failed as written. The README had it right all along.
    """
    references = {}
    for path in SCANNED_TEXT_FILES:
        if not path.is_file():
            continue
        origin = path.relative_to(REPO_ROOT).as_posix()
        for reference in IMAGE_REPOSITORY.findall(path.read_text(encoding="utf-8")):
            references.setdefault(reference, set()).add(origin)

    assert references, "the scan found no ghcr.io reference in any document"
    refused = {
        reference: sorted(origins)
        for reference, origins in references.items()
        if reference != reference.lower()
    }
    assert not refused, (
        "Docker refuses these image references, a repository name must be "
        f"lowercase: {refused}"
    )


def test_every_absolute_program_the_documents_exec_is_one_the_image_has():
    """A program a document execs by absolute path must be in the image.

    The troubleshooting section offered ``docker exec -it hometube /bin/bash``
    and the image is Alpine: the base installs busybox, this Dockerfile adds
    only ``tini``, ``ca-certificates``, ``curl`` and ``deno``, and it gives its
    own user ``-s /bin/sh``. There is no bash, so the one command a reader is
    given for *access the container* answers ``exec: "/bin/bash": stat
    /bin/bash: no such file or directory``.

    Only absolute paths are checked, and on purpose: a bare ``df`` or ``ls``
    resolves through ``PATH`` against a base image this Dockerfile deliberately
    leaves unpinned, so what busybox provides is not this repository's claim to
    make. An absolute path is — it names a file and asserts it exists.
    """
    provided = _absolute_programs_the_image_provides()
    missing = {}
    for origin, argv in _documented_docker_exec_commands():
        program = argv[0]
        if program.startswith("/") and program not in provided:
            missing.setdefault(program, set()).add(origin)

    assert not missing, (
        "these programs are exec'd by absolute path in a document and the "
        f"Dockerfile accounts for none of them: { {k: sorted(v) for k, v in missing.items()} } "
        f"(the image provides: {sorted(provided & {f'{d}/{n}' for d in BIN_DIRS for n in SHELL_NAMES})})"
    )


def test_every_container_path_the_documents_name_is_one_the_image_creates():
    """A path a documented command inspects must be one the image has.

    ``docker exec hometube ls -la /data/videos`` is only useful if that is
    really where downloads land. The accepted set is derived from the
    Dockerfile's own ``mkdir`` and ``WORKDIR`` and from the sample compose
    file's volume targets, so moving the download directory on either side
    makes the guide's command fail here rather than in a reader's terminal.
    """
    created = _container_paths_the_image_creates()
    unknown = {}
    for origin, argv in _documented_docker_exec_commands():
        for argument in argv[1:]:
            if not argument.startswith("/"):
                continue
            path = Path(argument)
            if not any(path == Path(c) or Path(c) in path.parents for c in created):
                unknown.setdefault(argument, set()).add(origin)

    assert not unknown, (
        "these container paths are named by a documented command and the image "
        f"creates none of them: { {k: sorted(v) for k, v in unknown.items()} } "
        f"(the image creates: {sorted(created)})"
    )


def test_the_image_never_assumes_the_base_provides_apk():
    """The base deletes its own package manager; the build must hand it back.

    ``jauderho/yt-dlp`` purges ``apk-tools`` from itself in its final layer
    (``fffd8137``, 2026-12-20, *"Remove the package manager from final
    images"*). The base here is unpinned on purpose, so HomeTube inherited that
    the moment it was published: every ``apk`` line exited **127** with ``apk:
    not found`` and the image stopped building altogether on 2026-12-21 —
    CI's ``docker-build`` with it, on ``main`` as much as on a pull request.

    So the restore has to come *before* the first use, and the rule is about
    order rather than presence: a ``COPY --from`` of ``/sbin/apk`` that landed
    after the first ``apk add`` would read as a fix and build no image.
    """
    stage = _without_comments(_final_stage_text())

    restores = [
        match.start()
        for match in COPY_FROM.finditer(stage)
        if "/sbin/apk" in match.group(2)
    ]
    uses = [match.start() for match in APK_COMMAND.finditer(stage)]

    assert uses, (
        "the published stage invokes apk nowhere, so this rule would pass on "
        "nothing — if that is deliberate, the restore below is dead weight"
    )
    assert restores, (
        "the published stage invokes apk but never copies /sbin/apk into "
        "itself; the base has not shipped one since 2026-12-20, so the build "
        "fails with `apk: not found` (exit 127)"
    )
    assert min(restores) < min(uses), (
        "apk is used before it is restored: the first invocation sits at "
        f"offset {min(uses)} of the final stage and the COPY at {min(restores)}"
    )


def test_the_restored_apk_comes_with_the_library_it_is_linked_against():
    """``/sbin/apk`` alone is not a working apk.

    It is dynamically linked against ``libapk``, which the base purges in the
    same breath (``usr/lib/.wh.libapk.so.3.0.0`` in its final layer). Copying
    only the binary gets one layer further and then fails on every invocation
    with ``Error loading shared library libapk.so.3``, which is the same outage
    wearing a different message — so the pair is the contract, not the binary.
    """
    stage = _without_comments(_final_stage_text())
    sources = [match.group(2) for match in COPY_FROM.finditer(stage)]

    assert any("libapk" in source for source in sources), (
        "/sbin/apk is restored without libapk, so apk cannot load: copied " f"{sources}"
    )


# --------------------------------------------------------------------------- #
# Rules that exist so the ones above cannot pass on nothing
# --------------------------------------------------------------------------- #


def test_the_apk_harness_tells_prose_from_an_invocation():
    """The two rules above read code; the Dockerfile's prose is full of apk.

    It quotes the upstream purge, names the package that collided, and explains
    the ``--force-overwrite``, so a scan that counted occurrences rather than
    command positions would find "uses" of apk in comments alone — and would
    keep passing with every real invocation deleted. It must also not be fooled
    the other way: ``/lib/apk/exec`` and the ``apktools`` stage name are not
    invocations either.

    The stripper is pinned on a constructed comment rather than on one of the
    Dockerfile's own. None of its current comments happens to put ``apk`` in
    command position, so asserting that one does would pin today's prose and
    turn red the day someone rewords it.
    """
    stage = _final_stage_text()
    assert APK_COMMAND.search(stage), "the Dockerfile's final stage runs no apk at all"
    assert len(APK_COMMAND.findall(_without_comments(stage))) == len(
        APK_COMMAND.findall(stage)
    ), "a comment is being counted as an invocation of apk in the tree as it stands"

    assert not APK_COMMAND.search(
        _without_comments("#    apk add --no-cache tini\n  # apk del .build-deps")
    ), "a commented-out invocation still counts, so the rules above read prose as code"

    assert not APK_COMMAND.search(
        "RUN mkdir -p /lib/apk/exec\nFROM alpine AS apktools"
    ), (
        "a path component and a stage name are being read as invocations, "
        "which would let the order rule pass on a Dockerfile that never runs apk"
    )


def test_the_docker_exec_harness_reads_real_commands():
    container = _container_name()
    assert container, (
        "no container_name was read from docker-compose.yml.sample, so every "
        "documented `docker exec` would be treated as another project's"
    )

    commands = _documented_docker_exec_commands()
    assert len(commands) >= 3, (
        f"expected the documents to hand the reader several `docker exec` "
        f"commands for the {container} container, parsed {commands}"
    )
    assert any(
        argv[0].startswith("/") for _, argv in commands
    ), f"no documented command execs an absolute path, so the rule above checks nothing: {commands}"
    assert any(
        argument.startswith("/") for _, argv in commands for argument in argv[1:]
    ), f"no documented command names an absolute container path: {commands}"

    provided = _absolute_programs_the_image_provides()
    assert "/bin/sh" in provided, (
        "the Dockerfile's own user shell was not derived, so the program check "
        f"would reject everything: {sorted(provided)[:10]}"
    )
    # The throwaway build group must not count: `apk del .build-deps` removes
    # it before the layer is committed. Asserted on a package only that group
    # installs, rather than on bash, so installing bash stays a legal change.
    assert not {f"{directory}/build-base" for directory in BIN_DIRS} & provided, (
        "a `--virtual .build-deps` package was derived as provided, so the rule "
        "above would accept a program that is not in the published image"
    )

    created = _container_paths_the_image_creates()
    assert {"/app", "/data/videos", "/data/tmp"} <= created, (
        "the Dockerfile's mkdir/WORKDIR were not parsed, so the path check "
        f"would reject everything: {sorted(created)}"
    )


def test_the_dockerfile_harness_reads_a_real_launch_command():
    argv, flags = _parse_cmd_flags()
    assert argv[:3] == [
        "python",
        "-m",
        "streamlit",
    ], f"the CMD read from the Dockerfile is not a Streamlit launch: {argv}"
    assert len(flags) >= 3, f"expected the CMD to pin several options, got {flags}"

    env = _parse_env_assignments()
    streamlit_env = {k: v for k, v in env.items() if k.startswith("STREAMLIT_")}
    assert (
        len(streamlit_env) >= 2
    ), f"expected the ENV block to set several STREAMLIT_* variables, got {env}"
    # The probe answered with a real option list, not an empty or stub one.
    # Anchors rather than a count, because the count moves with Streamlit: the
    # declared floor 1.49.0 exposes exactly 100 of these variables and 1.67.0
    # exposes 360, so a threshold read off one version fails on another. These
    # two options have existed for as long as the CLI has.
    cli_env_vars = _streamlit_env_vars_read_by_the_cli()
    assert {"STREAMLIT_SERVER_PORT", "STREAMLIT_SERVER_HEADLESS"} <= cli_env_vars, (
        "the click command does not report the two most basic server options, "
        f"so the name check above would accept anything: {sorted(cli_env_vars)[:10]}"
    )
    assert len(cli_env_vars) >= 50, (
        f"the click command yielded only {len(cli_env_vars)} environment "
        "variables, so the name check above would accept almost anything"
    )


def test_the_document_harness_reads_real_tables_and_references():
    documented = _documented_table_variables()
    assert (
        len(documented) >= 20
    ), f"expected docs/docker.md to document many variables, found {documented}"

    needed = COMPOSE_INTERPOLATION.findall(COMPOSE_SAMPLE.read_text(encoding="utf-8"))
    assert len(set(needed)) >= 4, (
        f"expected the sample compose file to interpolate several variables, "
        f"found {needed}"
    )

    tags = _documented_image_tags()
    assert (
        "latest" in tags
    ), f"the tag scan did not even find :latest in the documents: {tags}"
    assert len(_published_tag_templates()) >= 4, (
        "fewer tag templates were derived from the workflows than the two of "
        "them declare"
    )

    assert _streamlit_variables_the_tree_sets(), (
        "the scan found no STREAMLIT_* variable set anywhere, so the name check "
        "above would pass on an empty set"
    )


if __name__ == "__main__":  # pragma: no cover - parity with the other modules
    pytest.main([__file__, "-v"])
