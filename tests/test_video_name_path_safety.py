"""Guards on where a single video can land, and on what its name can delete.

The *Video name* field is kept as typed, so a name can hold a path. It used to go
as it was into four places:

* the join with the destination folder: ``../x`` or ``/x`` saved the video
  outside the library;
* the join with the workspace, which is another folder: a name aimed from there
  replaced a video already in the library, because the "file already exists"
  check was looking somewhere else;
* yt-dlp's output template, where ``.%(id&.|.)s/`` holds no ``..`` until yt-dlp
  expands it to ``../``;
* the pattern "remove temporary files" deletes with: ``../../../../videos/**/*``
  emptied the library.

Two rules replace that. A name that would leave the destination folder is refused,
on screen, before anything uses it. Any other name is kept as typed for the file
in the library, and only there: in the workspace the download goes by a cleaned
name, as a playlist video's already did.

Most of this runs the real page, in its own process because ``conftest.py`` mocks
Streamlit in this one, with yt-dlp replaced by a stub: no network, no media tool.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

# Answers what the page asks yt-dlp, and records every command line. The template
# is written out as received, so a path in it lands where that path points.
FAKE_YTDLP = """#!{python} -IS
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
with open(os.environ["FAKE_YTDLP_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")

fmt = dict(format_id="399+251", ext="webm", height=1080, vcodec="av01.0",
           acodec="opus", protocol="https", filesize_approx=9)
if "--version" in args:
    print("2026.01.01")
elif "-J" in args:
    print(json.dumps(dict(_type="video", id="vid00000001", title="The Title",
                          formats=[fmt])))
elif "--print" in args:
    print(json.dumps(fmt))
elif "-o" in args:
    home = args[args.index("--paths") + 1].removeprefix("home:")
    name = args[args.index("-o") + 1].replace("%(ext)s", "mkv")
    target = Path(home) / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("new video")
"""

DRIVER = """
import json, shutil, sys
from pathlib import Path

from streamlit.testing.v1 import AppTest

import app.file_system_utils
import app.text_utils
from app.config import get_settings

main_py, top, log, scenarios = sys.argv[1:]
top, log = Path(top), Path(log)
data = top / "1" / "2" / "3" / "4" / "data"
videos, tmp = data / "videos", data / "tmp"

# This test types names that delete files: never let it near a real library.
settings = get_settings()
assert (settings.VIDEOS_FOLDER, settings.TMP_DOWNLOAD_FOLDER) == (videos, tmp)


def files(folder):
    return {
        str(p.relative_to(folder)): p.read_text(errors="replace")
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


is_contained = app.text_utils.is_contained_relative_path


def play(name, folder="/", remove_tmp=False, field_check=True):
    # The page imports this name on every run; safe_child_path() keeps its own.
    app.text_utils.is_contained_relative_path = (
        is_contained if field_check else lambda name: True
    )
    shutil.rmtree(top)
    (videos / "a" / "b" / "c").mkdir(parents=True)
    tmp.mkdir()
    (videos / "Family film.mkv").write_text("kept")
    (videos / "a" / "Episode.nfo").write_text("kept")
    log.write_text("")

    page = AppTest.from_file(main_py, default_timeout=60).run()
    page.text_input(key="main_url").input("https://youtu.be/vid00000001").run()
    if folder != "/":
        page.selectbox(key="folder_selectbox_0").select(folder).run()
    if remove_tmp:
        page.checkbox(key="remove_tmp_files_after_download_checkbox").check().run()
    next(w for w in page.text_input if w.label == "Video name").input(name).run()
    errors_once_typed = [e.value for e in page.error]
    for button in [b for b in page.button if "Download" in b.label][:1]:
        button.click().run()  # not there when the page stopped on an exception

    calls = [json.loads(line) for line in log.read_text().splitlines()]
    everything = files(top)
    inside = str(data.relative_to(top))
    return {
        "crashed": [e.value for e in page.exception],
        "errors_once_typed": errors_once_typed,
        "errors_once_clicked": [e.value for e in page.error],
        "templates": [c[c.index("-o") + 1] for c in calls if "-o" in c],
        "library": files(videos),
        "workspace": files(tmp),
        "elsewhere": [p for p in everything
                      if not p.startswith((inside + "/videos/", inside + "/tmp/"))],
    }


results = {key: play(**options) for key, options in json.loads(scenarios).items()}
print("RESULTS" + json.dumps(results))
"""

# What is in the library before every download.
LIBRARY = {"Family film.mkv": "kept", "a/Episode.nfo": "kept"}

# From the workspace (data/tmp/videos/youtube/<id>), four levels up is `data`.
# The nested destination makes it so from there too, which is what let the last
# step, the cleanup, run.
REFUSED = {
    "climbs": {"name": "../escape"},
    "climbs past a folder": {"name": "a/../../escape"},
    "is absolute": {"name": "{top}/escape"},
    "uses backslashes": {"name": "..\\..\\escape"},
    "aims at a video in the library": {"name": "../../../../videos/Family film"},
    "aims at the whole library": {
        "name": "../../../../videos/**/*",
        "folder": "a/b/c",
        "remove_tmp": True,
    },
}

# Name typed, and the file it gives in the library.
KEPT = {
    "Movie (2020) [tmdbid-123]": "Movie (2020) [tmdbid-123].mkv",
    "Wait... what? 100% *real*": "Wait... what? 100% *real*.mkv",
    "Season 1/Episode 1": "Season 1/Episode 1.mkv",
    # Not one "..", and still "../../x" once yt-dlp has expanded it.
    ".%(id&.|.)s/.%(id&.|.)s/x": ".%(id&.|.)s/.%(id&.|.)s/x.mkv",
}


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    """Every scenario, played once through the real page."""
    if os.name == "nt":
        pytest.skip("the yt-dlp stub is a script started by its shebang line")
    base = tmp_path_factory.mktemp("page")
    top, log, bin_dir = base / "top", base / "ytdlp.log", base / "bin"
    data = top / "1" / "2" / "3" / "4" / "data"
    for folder in (data / "videos", data / "tmp", bin_dir):
        folder.mkdir(parents=True)
    fake = bin_dir / "yt-dlp"
    fake.write_text(FAKE_YTDLP.format(python=sys.executable))
    fake.chmod(0o755)

    scenarios = {
        key: {**options, "name": options["name"].replace("{top}", str(top))}
        for key, options in REFUSED.items()
    }
    scenarios |= {name: {"name": name, "remove_tmp": True} for name in KEPT}
    scenarios["no name"] = {"name": ""}
    scenarios["climbs, field check off"] = {"name": "../escape", "field_check": False}

    nowhere = "http://127.0.0.1:9"  # SponsorBlock and version checks fail at once
    env = os.environ | {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "PYTHONPATH": str(REPO_ROOT),
        "FAKE_YTDLP_LOG": str(log),
        "VIDEOS_FOLDER": str(data / "videos"),
        "TMP_DOWNLOAD_FOLDER": str(data / "tmp"),
        "UI_LANGUAGE": "en",
        "YOUTUBE_COOKIES_FILE_PATH": "",
        "COOKIES_FROM_BROWSER": "",
        "JELLYFIN_BASE_URL": "",
        "JELLYFIN_API_KEY": "",
        "HTTP_PROXY": nowhere,
        "HTTPS_PROXY": nowhere,
        "http_proxy": nowhere,
        "https_proxy": nowhere,
    }
    main_py = str(REPO_ROOT / "app" / "main.py")
    done = subprocess.run(
        [sys.executable, "-c", DRIVER, main_py, top, log, json.dumps(scenarios)],
        capture_output=True,
        text=True,
        env=env,
        cwd=base,
        timeout=300,
    )
    marked = [x for x in done.stdout.splitlines() if x.startswith("RESULTS")]
    assert marked, done.stdout[-2000:] + done.stderr[-4000:]
    return json.loads(marked[0].removeprefix("RESULTS"))


class TestANameThatLeavesTheFolder:
    @pytest.mark.parametrize("case", REFUSED)
    def test_nothing_in_the_library_moves(self, page, case):
        assert page[case]["library"] == LIBRARY

    @pytest.mark.parametrize("case", REFUSED)
    def test_nothing_is_written_elsewhere(self, page, case):
        assert page[case]["elsewhere"] == []

    @pytest.mark.parametrize("case", REFUSED)
    def test_the_download_does_not_start(self, page, case):
        assert page[case]["templates"] == []

    @pytest.mark.parametrize("case", REFUSED)
    def test_the_page_says_so_twice(self, page, case):
        # Under the field as soon as it is typed, and by the button on a click:
        # the two are a screen apart.
        assert page[case]["crashed"] == []
        assert len(page[case]["errors_once_typed"]) == 1
        assert "destination folder" in page[case]["errors_once_typed"][0]
        assert page[case]["errors_once_clicked"] == (
            page[case]["errors_once_typed"] * 2
        )


def test_the_joins_refuse_it_too(page):
    # The second layer alone: without the check on the field, the page stops on an
    # error rather than write outside.
    result = page["climbs, field check off"]
    assert any("Refusing a file name" in message for message in result["crashed"])
    assert result["library"] == LIBRARY
    assert result["elsewhere"] == []


class TestEveryOtherName:
    @pytest.mark.parametrize("name", KEPT)
    def test_the_library_gets_the_name_as_typed(self, page, name):
        # "(2020) [tmdbid-123]" is how Plex and Jellyfin identify a film: cleaning
        # the name like a video title would have broken it.
        assert page[name]["crashed"] == []
        assert page[name]["errors_once_clicked"] == []
        assert page[name]["library"] == LIBRARY | {KEPT[name]: "new video"}
        assert page[name]["elsewhere"] == []

    @pytest.mark.parametrize("name", KEPT)
    def test_yt_dlp_gets_a_plain_name(self, page, name):
        assert page[name]["templates"]
        for template in page[name]["templates"]:
            stem = template.removesuffix(".%(ext)s")
            assert stem != template
            assert not set(stem) & set("/\\%*?["), f"{stem!r} is not a plain name"

    @pytest.mark.parametrize("name", KEPT)
    def test_the_cleanup_still_empties_the_workspace(self, page, name):
        left = [p for p in page[name]["workspace"] if not p.endswith(".json")]
        assert left == []

    def test_no_name_still_means_the_title(self, page):
        assert page["no name"]["library"] == LIBRARY | {"The Title.mkv": "new video"}


class TestTheCleanupStaysInItsFolder:
    """The second layer, on the function that deletes."""

    @pytest.fixture
    def folders(self, tmp_path, monkeypatch):
        import app.file_system_utils as fs

        monkeypatch.setattr(fs, "should_remove_tmp_files", lambda: True)
        videos, workspace = tmp_path / "videos", tmp_path / "tmp" / "vid"
        for folder in (videos, workspace):
            folder.mkdir(parents=True)
        (videos / "Family film.mkv").write_text("kept")
        return videos, workspace

    @pytest.mark.parametrize("kind", ["all", "download", "subtitles", "cutting"])
    @pytest.mark.parametrize("name", ["../../videos/*", "../../videos/Family film"])
    def test_a_name_that_climbs_deletes_nothing(self, folders, name, kind):
        from app.file_system_utils import cleanup_tmp_files

        videos, workspace = folders
        (videos / "Family film.en.srt").write_text("kept")
        (videos / "Family film-cut.mkv").write_text("kept")
        before = sorted(videos.iterdir())

        cleanup_tmp_files(name, workspace, kind)

        assert sorted(videos.iterdir()) == before

    def test_a_wildcard_in_the_name_is_only_a_character(self, folders):
        from app.file_system_utils import cleanup_tmp_files

        _, workspace = folders
        for name in ("Part [1].en.srt", "Part 1.en.srt", "Part [1].srt"):
            (workspace / name).write_text("x")

        cleanup_tmp_files("Part [1]", workspace, "subtitles")

        assert [p.name for p in workspace.iterdir()] == ["Part 1.en.srt"]


def test_every_join_in_the_page_goes_through_the_guard():
    # Held by the text of the page, for two reasons. The first join that refuses a
    # name hides the later ones. And the folder comes from a list that Streamlit
    # checks, except before 1.53, where it returns whatever the browser sent, listed
    # or not; pyproject.toml still accepts 1.49.
    main = (REPO_ROOT / "app" / "main.py").read_text(encoding="utf-8")
    for joined in ('f"{filename}', "video_subfolder", "parent_folder"):
        assert main.count(f"/ {joined}") == 0, f"{joined} is joined without the guard"
        assert main.count(f", {joined}") >= 2
