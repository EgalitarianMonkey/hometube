"""
Keyframe mode must return an interval that can hold video.

The "⚡ Keyframes" cutting mode -- the default, `CUTTING_MODE=keyframes` -- snaps
the requested section to the nearest keyframe at each end so ffmpeg can stream
copy without re-encoding. The mode advertises "approximate cuts depending of the
keyframes", and approximate is fine.

What is not fine is that the two bounds were snapped *independently*. Any
requested section shorter than the keyframe interval can put both of them on the
same keyframe, and `app/main.py` turns the pair straight into
`duration = actual_end - actual_start`. A zero duration makes ffmpeg write a
file with no video in it, return 0, and create the output -- so the
`ret_cut != 0 or not cut_output.exists()` check passes, HomeTube logs
"✅ Cut complete", and the full source file is then deleted. The user asked for a
three-second clip and received 0.067 s.

The invariant these tests hold the code to: whatever the keyframes look like,
`find_nearest_keyframes()` never returns an interval whose duration is zero or
negative. The nearest-keyframe behaviour itself is unchanged -- that is the
documented promise, and the tests below pin it so a future change cannot quietly
trade it away.
"""

import shutil
import subprocess
from unittest.mock import patch

import pytest

from app.cut_utils import build_cut_command, find_nearest_keyframes, get_keyframes


@pytest.fixture(autouse=True)
def _silence_logs():
    """`find_nearest_keyframes` pushes log lines through the Streamlit session."""
    with patch("app.cut_utils.push_log"):
        yield


def duration_of(keyframes, start_sec, end_sec):
    start_kf, end_kf = find_nearest_keyframes(keyframes, start_sec, end_sec)
    return end_kf - start_kf


# === THE DEFECT: BOTH BOUNDS LANDING ON ONE KEYFRAME ===


def test_section_shorter_than_the_keyframe_interval_still_has_a_duration():
    """The regression. Keyframes every 12s, a 3s section asked between two of them.

    Nearest to 10 is 12.0 and nearest to 13 is 12.0, so the old code returned
    (12.0, 12.0) and ffmpeg was handed `-ss 12.0 -t 0.0`.
    """
    start_kf, end_kf = find_nearest_keyframes([0.0, 12.0, 24.0], 10, 13)

    assert end_kf > start_kf, "a requested section must not collapse to nothing"
    assert start_kf == 12.0, "the start still snaps to its nearest keyframe"
    assert end_kf == 24.0, "the end widens to the next keyframe, not past it"


def test_the_widened_end_is_the_next_keyframe_not_an_arbitrary_offset():
    """Widening takes the first keyframe after the start, so the cut stays on a
    keyframe boundary and the mode's promise survives the repair."""
    _, end_kf = find_nearest_keyframes([0.0, 5.0, 10.0, 15.0, 20.0], 11, 12)

    assert end_kf == 15.0


def test_one_second_section_on_a_dense_keyframe_set_is_still_not_empty():
    """Dense keyframes make the collapse rarer, not impossible: a sub-second gap
    between the request and a keyframe puts both bounds on it."""
    assert duration_of([0.0, 2.0, 4.0, 6.0], 2, 3) > 0


@pytest.mark.parametrize(
    "keyframes,start_sec,end_sec",
    [
        ([0.0, 12.0, 24.0], 10, 13),
        ([0.0, 10.0, 20.0, 30.0], 12, 14),
        ([0.0, 5.0], 1, 2),
        ([0.0, 30.0], 14, 16),
        ([0.0, 10.0], 100, 110),
        ([50.0, 60.0], 10, 13),
        ([50.0], 10, 13),
        ([0.0], 10, 13),
        ([7.5, 19.25], 12, 13),
    ],
)
def test_no_keyframe_set_ever_produces_a_non_positive_duration(
    keyframes, start_sec, end_sec
):
    """The invariant, over the shapes that reach this function: a sparse set, a
    request past the last keyframe, a request before the first, and a single
    keyframe with nothing to widen onto."""
    assert duration_of(keyframes, start_sec, end_sec) > 0


# === THE SHAPES WHERE WIDENING HAS NOTHING TO WIDEN ONTO ===


def test_request_past_the_last_keyframe_keeps_the_requested_end():
    """Both bounds snap to the last keyframe and there is nothing after it, so
    the requested end is kept rather than inventing a keyframe. ffmpeg stops at
    end of file, which is the honest approximation."""
    start_kf, end_kf = find_nearest_keyframes([0.0, 10.0], 100, 110)

    assert (start_kf, end_kf) == (10.0, 110.0)


def test_keyframe_set_that_cannot_describe_the_request_falls_back_to_exact():
    """A single keyframe sitting after the whole requested section: there is no
    later keyframe, and the requested end is behind the start keyframe. The
    keyframe set cannot describe this request, so the exact timestamps are
    handed back -- the same answer the no-keyframes path gives."""
    assert find_nearest_keyframes([50.0], 10, 13) == (10.0, 13.0)


def test_no_keyframes_at_all_still_returns_the_exact_request():
    """Pre-existing behaviour, pinned so the repair above did not disturb it."""
    assert find_nearest_keyframes([], 10, 13) == (10.0, 13.0)


# === THE REQUEST THAT WAS ALREADY EMPTY BEFORE IT GOT HERE ===


def test_a_zero_length_request_is_left_exactly_as_it_was():
    """`app/main.py` remaps the section onto the SponsorBlock-shortened video
    before cutting, and a section SponsorBlock removed *entirely* arrives here
    as `start == end` -- measured: a 05:00 -> 06:00 section under a sponsor span
    covering it comes out of `calculate_sponsor_overlap()` as (290, 290).

    Widening that would hand back neighbouring video the user never asked for,
    so the repair deliberately does not fire. What HomeTube should do with a
    section SponsorBlock swallowed is a product question, and not this
    function's to answer.
    """
    assert find_nearest_keyframes([0.0, 120.0, 240.0, 360.0], 290, 290) == (
        240.0,
        240.0,
    )


def test_an_inverted_request_is_also_left_alone():
    """Same reasoning, for the shape that should never reach here at all."""
    start_kf, end_kf = find_nearest_keyframes([0.0, 10.0, 20.0], 18, 2)

    assert (start_kf, end_kf) == (20.0, 0.0)


# === THE DOCUMENTED BEHAVIOUR THE REPAIR MUST NOT TRADE AWAY ===


def test_an_ordinary_section_is_untouched_by_the_repair():
    """A section comfortably longer than the keyframe interval snaps to the
    nearest keyframe at each end, exactly as before."""
    keyframes = [float(k) for k in range(0, 400, 10)]

    assert find_nearest_keyframes(keyframes, 300, 360) == (300.0, 360.0)


def test_bounds_still_snap_to_the_nearest_keyframe_in_either_direction():
    """ "Nearest" means nearest, not "the one before": the mode documents
    approximate cuts and this is what makes them approximate."""
    start_kf, end_kf = find_nearest_keyframes([0.0, 10.0, 20.0, 30.0], 12, 17)

    assert (start_kf, end_kf) == (10.0, 20.0)


def test_a_section_already_aligned_on_keyframes_is_exact():
    assert find_nearest_keyframes([0.0, 15.0, 30.0, 45.0], 15, 30) == (15.0, 30.0)


# === END TO END, THROUGH REAL FFMPEG ===


def _ffmpeg_available():
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _probe_duration(path):
    probed = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(probed.stdout.strip())


@pytest.fixture
def sparse_keyframe_video(tmp_path):
    """A 30s video whose only keyframes sit at 0, 12 and 24 -- the shape that
    makes a short requested section collapse."""
    source = tmp_path / "source.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=30:size=320x240:rate=30",
            "-c:v",
            "libx264",
            "-g",
            "360",
            "-pix_fmt",
            "yuv420p",
            str(source),
        ],
        check=True,
    )
    return source


@pytest.mark.skipif(not _ffmpeg_available(), reason="ffmpeg/ffprobe not installed")
def test_the_cut_file_actually_contains_the_requested_moment(
    tmp_path, sparse_keyframe_video
):
    """The whole chain on a real file: a 3s section requested between two
    keyframes, and the cut executed.

    This is the test that would have caught the defect, because it asserts on
    the file the user receives rather than on the numbers. Before the fix it
    produced 0.067 s of video and ffmpeg still exited 0.
    """
    source = sparse_keyframe_video

    keyframes = get_keyframes(source)
    assert keyframes == [0.0, 12.0, 24.0], "fixture must have the sparse keyframes"

    start_sec, end_sec = 10, 13
    actual_start, actual_end = find_nearest_keyframes(keyframes, start_sec, end_sec)
    duration = actual_end - actual_start
    assert duration > 0

    cut_output = tmp_path / "final.mp4"
    result = subprocess.run(
        build_cut_command(source, actual_start, duration, [], cut_output, ".mp4"),
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert cut_output.exists()

    cut_duration = _probe_duration(cut_output)

    assert cut_duration >= (end_sec - start_sec), (
        f"the user asked for {end_sec - start_sec}s and the file holds "
        f"{cut_duration}s -- keyframe mode may be approximate, not empty"
    )


@pytest.mark.skipif(not _ffmpeg_available(), reason="ffmpeg/ffprobe not installed")
def test_zero_duration_really_does_produce_a_file_ffmpeg_calls_a_success(
    tmp_path, sparse_keyframe_video
):
    """The reason this defect went unseen: the failure mode is a success.

    The interval the old code returned for a 10->13 request is replayed
    directly, so this pins why the downstream
    `ret_cut != 0 or not cut_output.exists()` check could never have caught it.
    """
    cut_output = tmp_path / "final.mp4"
    result = subprocess.run(
        build_cut_command(sparse_keyframe_video, 12.0, 0.0, [], cut_output, ".mp4"),
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, "ffmpeg reports success"
    assert cut_output.exists(), "and the output file exists, so the guard passes"
    assert _probe_duration(cut_output) < 1.0, "while holding essentially no video"


# === THE WARNING THE REPAIR OWES THE USER ===


def test_widening_the_cut_is_announced():
    """A silent repair is how the previous defect in this area survived fifteen
    months. When the requested section could not be honoured, the log says so."""
    with patch("app.cut_utils.push_log") as push_log:
        find_nearest_keyframes([0.0, 12.0, 24.0], 10, 13)

    logged = " ".join(str(call.args[0]) for call in push_log.call_args_list)
    assert "widening" in logged.lower(), (
        "the ordinary 'Selected keyframes' line already prints both numbers, so "
        "the collapse has to be named for the user to know it happened"
    )
    assert "12" in logged and "24" in logged


def test_an_ordinary_cut_says_nothing_about_widening():
    """The warning is specific to the collapse, so it must not fire on a cut
    that needed no repair."""
    with patch("app.cut_utils.push_log") as push_log:
        find_nearest_keyframes([0.0, 10.0, 20.0, 30.0], 10, 30)

    logged = " ".join(str(call.args[0]) for call in push_log.call_args_list)
    assert "widening" not in logged.lower()


def test_the_collapse_warning_exists_in_both_languages():
    """`log_keyframes_collapsed` is a new key and the app asks for it by name."""
    from app.translations.en import TRANSLATIONS as EN
    from app.translations.fr import TRANSLATIONS as FR

    for catalogue in (EN, FR):
        assert "log_keyframes_collapsed" in catalogue
        message = catalogue["log_keyframes_collapsed"]
        for field in ("{keyframe:.6f}", "{start:.6f}", "{end:.6f}"):
            assert field in message
