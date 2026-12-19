"""Guards on where a playlist video can land on disk.

A playlist's files are named by ``render_title()`` from a pattern the operator
chooses (``PLAYLIST_VIDEOS_TITLES_PATTERN``, or the *Video titles pattern*
field). Three of its placeholders are filled from the remote side — ``{title}``,
``{channel}``, ``{id}`` — and ``{ext}`` from the downloaded file. ``pretty()``
and ``slug()`` have always cleaned their own input; until this module the raw
placeholders went into the name exactly as received.

So a video titled ``../../../../tmp/pwn`` under a ``{title}.{ext}`` pattern
rendered as ``../../../../tmp/pwn.mkv``, and every caller joined that onto the
playlist folder before moving, renaming or copying the file: the media landed
wherever the title pointed, with every missing directory created on the way.
The documented example ``{pretty(title)} - {channel}.{ext}`` was exposed through
the channel name, and the pattern field could do it on its own
(``../{title}.{ext}``) — the page has no login of its own.

The fix has two layers, and these rules hold each one separately:

1. ``render_title()`` keeps a raw value as written *except* for what can move
   the file: ``/`` and ``\\`` become ``-``, control characters are dropped, and
   a value made only of dots names nothing and falls back. Whatever the pattern
   then produces must stay inside the folder, or the safe default name is used
   — the fallback a malformed pattern already gets.
2. Every place that joins a rendered name onto a folder goes through
   ``safe_child_path()``, which refuses a name that leaves it. With layer 1 in
   place it never fires; it exists so that a regression in layer 1 fails loudly
   instead of writing outside the library.

What did *not* change is pinned as well: the default pattern and every
``pretty`` / ``slug`` placeholder render byte for byte as before, and so does a
raw title with no separator in it. A sync renames every file whose name no
longer matches, so drift there would rename files in people's libraries.
"""

import json
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from app.text_utils import DEFAULT_PLAYLIST_TITLE_PATTERN, render_title

# What a remote title, channel name or id can be set to. Separators of both
# families, a parent reference alone, the folder itself, and a climb hidden
# behind an ordinary-looking first component.
TRAVERSALS = [
    "../../../../tmp/pwn",
    "/tmp/pwn",
    "..\\..\\..\\pwn",
    "..",
    ".",
    "a/b/c",
    "/",
    "\\",
    "x/../../y",
    "....//....//pwn",
]

# Patterns that put a raw value in the name. The last one is the example the
# field's own help text gives.
RAW_PATTERNS = [
    "{title}.{ext}",
    "{channel}.{ext}",
    "{id}.{ext}",
    "{title}",
    "{idx} - {title} - {channel} [{id}].{ext}",
    "{pretty(title)} - {channel}.{ext}",
]


def render(pattern, title="Title", channel="Chan", video_id="dQw4w9WgXcQ", ext="mkv"):
    return render_title(
        pattern,
        i=3,
        title=title,
        video_id=video_id,
        ext=ext,
        total=12,
        channel=channel,
    )


def assert_one_component(name):
    """The name adds no directory: no separator of either family, nothing rooted."""
    assert name, "an empty name names the folder itself"
    assert "/" not in name and "\\" not in name, f"{name!r} carries a separator"
    assert "\x00" not in name
    assert name not in (".", ".."), f"{name!r} is path syntax, not a file"


def assert_inside(name):
    """The name may contain the operator's own separators, but cannot leave."""
    assert name and "\x00" not in name
    for flavour in (PurePosixPath, PureWindowsPath):
        path = flavour(name)
        assert not path.anchor, f"{name!r} is rooted under {flavour.__name__}"
        assert ".." not in path.parts, f"{name!r} climbs out under {flavour.__name__}"
        assert path.parts, f"{name!r} names the folder itself"


class TestRawPlaceholdersCannotAddAPathComponent:
    """Layer 1, on the values: what the remote side controls."""

    @pytest.mark.parametrize("pattern", RAW_PATTERNS)
    @pytest.mark.parametrize("payload", TRAVERSALS)
    def test_every_raw_value_stays_one_component(self, pattern, payload):
        name = render(pattern, title=payload, channel=payload, video_id=payload)
        assert_one_component(name)

    @pytest.mark.parametrize("payload", TRAVERSALS)
    def test_the_documented_example_through_the_channel_alone(self, payload):
        # The reported shape: an ordinary title, the climb in the channel name.
        name = render(
            "{pretty(title)} - {channel}.{ext}", title="Demo", channel=payload
        )
        assert_one_component(name)
        assert name.startswith("Demo - ") and name.endswith(".mkv")

    def test_the_extension_is_cleaned_too(self):
        name = render("{title}.{ext}", ext="../../../x")
        assert_one_component(name)

    def test_a_separator_becomes_a_dash_and_nothing_else_moves(self):
        assert render("{title}.{ext}", title="AC/DC: Live?") == "AC-DC: Live?.mkv"
        assert render("{title}.{ext}", title="1/2 Final") == "1-2 Final.mkv"
        assert render("{title}.{ext}", title="a\\b") == "a-b.mkv"
        assert render("[{id}].{ext}", video_id="x/y") == "[x-y].mkv"

    def test_control_characters_are_dropped(self):
        assert render("{title}.{ext}", title="a\x00b\nc\td") == "abcd.mkv"

    @pytest.mark.parametrize("dots", [".", "..", "...", " .. ", ". ."])
    def test_a_value_made_only_of_dots_falls_back(self, dots):
        assert render("{title}", title=dots) == "Untitled"
        assert render("{id}.{ext}", video_id=dots) == "unknown.mkv"
        name = render("{channel}", channel=dots)
        assert_one_component(name)


class TestThePatternCannotLeaveTheFolder:
    """Layer 1, on the result: what the operator — or anyone on the page — types."""

    @pytest.mark.parametrize(
        "pattern",
        [
            "../{title}.{ext}",
            "../../escape-{i}.{ext}",
            "/tmp/{title}.{ext}",
            "{title}/../../x.{ext}",
            "..\\{title}.{ext}",
            "{i:/>12}.{ext}",  # a format spec whose fill character is a slash
        ],
    )
    def test_an_escaping_pattern_gets_the_default_name(self, pattern):
        name = render(pattern)
        assert_inside(name)
        assert name == render(DEFAULT_PLAYLIST_TITLE_PATTERN)

    def test_an_operator_subfolder_inside_the_folder_is_kept(self):
        # Pre-existing behaviour, deliberately left alone: a separator the
        # operator wrote into the pattern and that stays inside the playlist
        # folder is not what this fix is about. (Sync scans one level only.)
        assert render("{channel}/{pretty(title)}.{ext}") == "Chan/Title.mkv"


class TestNothingElseMoved:
    """A sync renames every file whose expected name drifts. None may drift."""

    # Rendered by the code as it stood before this fix, i=3 of 12.
    DEFAULT_PATTERN_BEFORE = {
        "AC/DC: Live at River Plate?": "03 - Ac-Dc- Live At River Plate-.mkv",
        "Why? The Answer: 42 *Live* <HD> |x|": "03 - Why- The Answer- 42 -Live- -Hd- -X-.mkv",
        "L'été — vidéo «spéciale» 🎬": "03 - L'Été — Vidéo «Spéciale» 🎬.mkv",
        "  spaced   out  ": "03 - Spaced Out.mkv",
        "1/2 Final": "03 - 1-2 Final.mkv",
        "trailing dots...": "03 - Trailing Dots.mkv",
        # A separator next to another invalid character: pretty() collapses the
        # whole run into one dash only when it sees the raw text.
        "Q&A /:: Live": "03 - Q&A - Live.mkv",
    }

    RAW_TITLE_BEFORE = {
        "Why? The Answer: 42 *Live* <HD> |x|": "Why? The Answer: 42 *Live* <HD> |x|.mkv",
        "L'été — vidéo «spéciale» 🎬": "L'été — vidéo «spéciale» 🎬.mkv",
        "  spaced   out  ": "  spaced   out  .mkv",
        "trailing dots...": "trailing dots....mkv",
        # Zero-width joiners hold an emoji sequence together; they are format
        # characters, not control characters, and must survive.
        "Family 👨\u200d👩\u200d👧 trip": "Family 👨\u200d👩\u200d👧 trip.mkv",
    }

    @pytest.mark.parametrize("title,expected", DEFAULT_PATTERN_BEFORE.items())
    def test_the_default_pattern_is_byte_identical(self, title, expected):
        assert render(DEFAULT_PLAYLIST_TITLE_PATTERN, title=title) == expected

    @pytest.mark.parametrize("title,expected", RAW_TITLE_BEFORE.items())
    def test_a_raw_title_without_a_separator_is_byte_identical(self, title, expected):
        assert render("{title}.{ext}", title=title) == expected

    def test_slug_and_pretty_placeholders_see_the_raw_value(self):
        assert (
            render(
                "{slug(title)} - {pretty(channel)} - {slug(channel)}.{ext}",
                title="Q&A /:: Live",
                channel="Chan /:: Two",
            )
            == "q-a-live - Chan - Two - chan-two.mkv"
        )

    def test_the_documented_example_with_a_plain_channel(self):
        assert (
            render(
                "{pretty(title)} - {channel}.{ext}", title="Test", channel="Chan: One"
            )
            == "Test - Chan: One.mkv"
        )


class TestContainedRelativePath:
    """The predicate both layers share."""

    @pytest.mark.parametrize(
        "name",
        ["01 - Title.mkv", "Chan/Title.mkv", "./x.mkv", "..x.mkv", "x..mkv", "....mkv"],
    )
    def test_accepted(self, name):
        from app.text_utils import is_contained_relative_path

        assert is_contained_relative_path(name)

    @pytest.mark.parametrize(
        "name",
        [
            "",
            "   ",
            ".",
            "./",
            "..",
            "../x.mkv",
            "a/../../x.mkv",
            "a/..",
            "/tmp/x.mkv",
            "\\x.mkv",
            "..\\x.mkv",
            "a\\..\\..\\x.mkv",
            "a\x00b.mkv",
        ],
    )
    def test_refused(self, name):
        from app.text_utils import is_contained_relative_path

        assert not is_contained_relative_path(name)


class TestSafeChildPath:
    """Layer 2: the join itself."""

    def test_a_contained_name_is_joined(self, tmp_path):
        from app.file_system_utils import safe_child_path

        assert safe_child_path(tmp_path, "01 - X.mkv") == tmp_path / "01 - X.mkv"
        assert safe_child_path(tmp_path, "Chan/X.mkv") == tmp_path / "Chan" / "X.mkv"

    @pytest.mark.parametrize(
        "name", ["../x.mkv", "/tmp/x.mkv", "a/../../x.mkv", "..", ".", "", "a\x00b"]
    )
    def test_a_name_that_leaves_is_refused(self, tmp_path, name):
        from app.file_system_utils import safe_child_path

        with pytest.raises(ValueError):
            safe_child_path(tmp_path, name)


@pytest.fixture
def library(tmp_path):
    """A playlist folder, a sibling folder it must never write into, a workspace."""
    playlist = tmp_path / "videos" / "My Playlist"
    playlist.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    workspace = tmp_path / "tmp" / "playlists" / "youtube" / "PL123"
    workspace.mkdir(parents=True)
    return playlist, outside, workspace


def files_under(folder):
    return sorted(p.relative_to(folder) for p in folder.rglob("*") if p.is_file())


class TestWhereTheDownloadLands:
    """The download path, composed the way app/main.py composes it."""

    def test_a_hostile_title_lands_inside_the_playlist_folder(self, library, tmp_path):
        from app.file_system_utils import move_final_to_destination, safe_child_path

        playlist, outside, _ = library
        source = tmp_path / "final.mkv"
        source.write_bytes(b"media")

        name = render("{title}.{ext}", title="../../outside/pwn")
        landed = move_final_to_destination(source, safe_child_path(playlist, name))

        assert landed.parent == playlist
        assert files_under(outside) == []
        assert landed.read_bytes() == b"media"

    def test_main_joins_the_rendered_title_through_the_guard(self):
        # app/main.py's download loop runs inside the Streamlit script, so it is
        # held by its text: the rendered title reaches the disk through
        # safe_child_path() and never through a bare join.
        main = (Path(__file__).resolve().parent.parent / "app" / "main.py").read_text()
        assert "safe_child_path(playlist_dest, resolved_title)" in main
        assert "playlist_dest / resolved_title" not in main


def playlist_info(*entries, uploader="Chan"):
    return {
        "_type": "playlist",
        "id": "PL123",
        "title": "My Playlist",
        "uploader": uploader,
        "webpage_url": "https://www.youtube.com/playlist?list=PL123",
        "entries": [dict(entry) for entry in entries],
    }


def ready_to_move_plan(old_path, video_id="vid00000001", title="t"):
    from app.playlist_sync import PlaylistSyncPlan, SyncAction

    plan = PlaylistSyncPlan(playlist_id="PL123", playlist_title="My Playlist")
    plan.videos_ready_to_move.append(
        SyncAction(
            action_type="move_from_tmp",
            video_id=video_id,
            title=title,
            old_path=old_path,
            new_index=1,
        )
    )
    return plan


class TestSyncWritesStayInside:
    """apply_sync_plan() and sync_playlist(), each join site through the guard."""

    def test_a_hostile_entry_title_is_copied_inside(self, library, tmp_path):
        from app.playlist_sync import apply_sync_plan

        playlist, outside, workspace = library
        tmp_file = tmp_path / "video-1.mkv"
        tmp_file.write_bytes(b"media")
        # Two levels up from `videos/My Playlist` is exactly the `outside` sibling.
        info = playlist_info({"id": "vid00000001", "title": "../../outside/pwn"})

        assert apply_sync_plan(
            ready_to_move_plan(tmp_file),
            workspace,
            playlist,
            "/",
            "{title}.{ext}",
            info,
        )
        assert files_under(outside) == []
        assert [p.parent for p in files_under(playlist)] == [Path(".")]

    def test_the_copy_refuses_a_name_that_leaves(self, library, tmp_path, monkeypatch):
        # Layer 2 alone: take layer 1 away and the join must still refuse.
        import app.playlist_sync as sync

        playlist, outside, workspace = library
        tmp_file = tmp_path / "video-1.mkv"
        tmp_file.write_bytes(b"media")
        monkeypatch.setattr(
            sync, "render_video_filename", lambda **_: "../../outside/pwn.mkv"
        )
        info = playlist_info({"id": "vid00000001", "title": "t"})

        ok = sync.apply_sync_plan(
            ready_to_move_plan(tmp_file),
            workspace,
            playlist,
            "/",
            "{title}.{ext}",
            info,
        )
        assert ok is False
        assert files_under(outside) == []

    def test_the_relocation_refuses_a_name_that_leaves(
        self, library, tmp_path, monkeypatch
    ):
        import app.playlist_sync as sync

        playlist, outside, workspace = library
        old_dir = tmp_path / "videos" / "Old Place"
        old_dir.mkdir()
        old_file = old_dir / "01 - T.mkv"
        old_file.write_bytes(b"media")
        monkeypatch.setattr(
            sync, "render_video_filename", lambda **_: "../../outside/pwn.mkv"
        )

        plan = sync.PlaylistSyncPlan(
            playlist_id="PL123", playlist_title="My Playlist", location_changed=True
        )
        plan.videos_to_relocate.append(
            sync.SyncAction(
                action_type="relocate",
                video_id="vid00000001",
                title="t",
                old_path=old_file,
                new_index=1,
            )
        )
        info = playlist_info({"id": "vid00000001", "title": "t"})

        ok = sync.apply_sync_plan(plan, workspace, playlist, "/", "{title}.{ext}", info)
        assert ok is False
        assert files_under(outside) == []
        assert old_file.exists()

    def test_the_rename_plan_stays_inside(self, library, monkeypatch):
        import app.playlist_sync as sync

        playlist, outside, workspace = library
        existing = playlist / "01 - Old Name.mkv"
        existing.write_bytes(b"media")
        write_status(workspace, resolved_title=existing.name)
        monkeypatch.setattr(sync, "scan_destination_videos", lambda _dir: {})
        info = playlist_info({"id": "vid00000001", "title": "../../../outside/pwn"})

        plan = sync.sync_playlist(workspace, playlist, info, "/", "{title}.{ext}")

        targets = [a.new_path for a in plan.videos_to_rename]
        assert targets, "the pattern changed, so the file must be planned for a rename"
        for target in targets:
            assert target.parent == playlist

    def test_a_file_found_by_scanning_is_renamed_inside(self, library, monkeypatch):
        # The second way sync finds an existing file: status.json says it was
        # downloaded, no name matches, so the folder is scanned for it. Here the
        # name comes from the title stored in status.json, which apply_sync_plan
        # refreshes from the remote entries.
        import app.playlist_sync as sync

        playlist, outside, workspace = library
        existing = playlist / "renamed by hand.mkv"
        existing.write_bytes(b"media")
        write_status(workspace, title="../../../outside/pwn")
        monkeypatch.setattr(sync, "scan_destination_videos", lambda _dir: {})
        monkeypatch.setattr(sync, "_find_renamed_video", lambda *a: {"path": existing})
        info = playlist_info({"id": "vid00000001", "title": "../../../outside/pwn"})

        plan = sync.sync_playlist(workspace, playlist, info, "/", "{title}.{ext}")

        targets = [a.new_path for a in plan.videos_to_rename]
        assert targets, "the file is misnamed, so it must be planned for a rename"
        for target in targets:
            assert target.parent == playlist

    @pytest.mark.parametrize("found_by", ["stored name", "scan"])
    def test_the_rename_plan_refuses_a_name_that_leaves(
        self, library, monkeypatch, found_by
    ):
        # Layer 2 at plan time, on both ways of finding the file. The plan is
        # computed before anything moves, so refusing here moves nothing.
        import app.playlist_sync as sync

        playlist, outside, workspace = library
        existing = playlist / "01 - Old Name.mkv"
        existing.write_bytes(b"media")
        stored = existing.name if found_by == "stored name" else None
        write_status(workspace, resolved_title=stored)
        monkeypatch.setattr(sync, "scan_destination_videos", lambda _dir: {})
        monkeypatch.setattr(sync, "_find_renamed_video", lambda *a: {"path": existing})
        monkeypatch.setattr(
            sync, "render_video_filename", lambda **_: "../../outside/pwn.mkv"
        )
        info = playlist_info({"id": "vid00000001", "title": "t"})

        with pytest.raises(ValueError):
            sync.sync_playlist(workspace, playlist, info, "/", "{title}.{ext}")
        assert existing.exists()
        assert files_under(outside) == []

    def test_a_stored_name_that_leaves_is_not_trusted(self, library, monkeypatch):
        # status.json is HomeTube's own file, but a version without this fix
        # could have written a climbing resolved_title into it. Sync must not
        # adopt a file outside the folder as this playlist's video.
        import app.playlist_sync as sync

        playlist, outside, workspace = library
        stray = outside / "pwn.mkv"
        stray.write_bytes(b"not this playlist's")
        write_status(
            workspace,
            title="t",
            resolved_title="../../outside/pwn.mkv",
            pattern="{title}.{ext}",
        )
        monkeypatch.setattr(sync, "scan_destination_videos", lambda _dir: {})
        info = playlist_info({"id": "vid00000001", "title": "t"})

        plan = sync.sync_playlist(workspace, playlist, info, "/", "{title}.{ext}")

        # Compared resolved: `My Playlist/../../outside/pwn.mkv` and `stray` are
        # the same file and two different Path values.
        for bucket in (plan.videos_to_rename, plan.videos_already_synced):
            for action in bucket:
                assert action.old_path.resolve() != stray.resolve()
        assert stray.read_bytes() == b"not this playlist's"


def write_status(
    workspace,
    *,
    title="Old Name",
    resolved_title=None,
    pattern="{idx} - {pretty(title)}.{ext}",
):
    """A status.json with one completed video, as a past download leaves it."""
    video = {"title": title, "status": "completed", "playlist_index": 1}
    if resolved_title is not None:
        video["resolved_title"] = resolved_title
    (workspace / "status.json").write_text(
        json.dumps(
            {
                "title": "My Playlist",
                "playlist_location": "/",
                "title_pattern": pattern,
                "videos": {"vid00000001": video},
            }
        )
    )
