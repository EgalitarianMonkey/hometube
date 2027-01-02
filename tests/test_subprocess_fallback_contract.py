"""Tests for the fallback result ``run_subprocess_safe()`` hands back on failure.

``app/process_utils.py`` is the one place that turns a failed process into a
uniform answer: on a timeout or an ``OSError`` it swallows the exception and
returns a *synthetic* ``CompletedProcess`` instead of raising. Two live callers
read that object and both of them read it as if it came from a real process:

* ``app/cut_utils.py:40`` (``get_keyframes``) does ``result.stdout.strip()`` and
  interpolates ``result.stderr`` into a log line — inside a blanket
  ``except Exception`` that returns ``[]``. Anything raising there silently
  downgrades every keyframe-mode cut to an exact cut, with no line saying so.
* ``app/medias_utils.py:1037`` (``customize_video_metadata``) does
  ``result.stderr.strip()`` on the failure branch.

So the fallback owes its callers three things that are easy to break and that
nothing pinned: it must **not raise**, its ``returncode`` must be non-zero, and
``stdout``/``stderr`` must be strings rather than ``None``. Before this module
lines 42-54 — both fallback branches, the whole error contract — were executed
by no test at all, while the happy path was covered incidentally.

``FileNotFoundError`` is the case that matters in production: it is what a
missing ``ffprobe``/``ffmpeg`` raises, and it is an ``OSError``, so it lands in
the second branch rather than escaping.

The tests drive the real fallback by making ``subprocess.run`` raise; they never
stub ``run_subprocess_safe`` itself, so it is the shipped code that answers.
"""

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from app.process_utils import run_subprocess_safe

FFPROBE_CMD = ["ffprobe", "-v", "error", "-show_packets", "video.mkv"]


def _raise_timeout(*args, **kwargs):
    """Stand in for a process that outlived its timeout."""
    raise subprocess.TimeoutExpired(cmd=FFPROBE_CMD, timeout=kwargs.get("timeout", 60))


def _raise_missing_binary(*args, **kwargs):
    """Stand in for a binary that is not in the image at all."""
    raise FileNotFoundError(2, "No such file or directory", "ffprobe")


class TestTimeoutFallback:
    """A timeout becomes a result, not an exception."""

    def test_timeout_does_not_raise(self, monkeypatch):
        """The caller gets an object back rather than a propagating exception."""
        monkeypatch.setattr(subprocess, "run", _raise_timeout)

        result = run_subprocess_safe(FFPROBE_CMD, timeout=120)

        assert isinstance(result, subprocess.CompletedProcess)

    def test_timeout_returncode_is_non_zero(self, monkeypatch):
        """Both callers branch on ``returncode != 0`` / ``== 0``."""
        monkeypatch.setattr(subprocess, "run", _raise_timeout)

        assert run_subprocess_safe(FFPROBE_CMD, timeout=120).returncode != 0

    def test_timeout_stdout_is_a_string(self, monkeypatch):
        """``get_keyframes`` calls ``result.stdout.strip()`` unconditionally."""
        monkeypatch.setattr(subprocess, "run", _raise_timeout)

        result = run_subprocess_safe(FFPROBE_CMD, timeout=120)

        assert isinstance(result.stdout, str)
        assert result.stdout.strip() == ""

    def test_timeout_stderr_is_a_string(self, monkeypatch):
        """``customize_video_metadata`` calls ``result.stderr.strip()``."""
        monkeypatch.setattr(subprocess, "run", _raise_timeout)

        result = run_subprocess_safe(FFPROBE_CMD, timeout=120)

        assert isinstance(result.stderr, str)
        assert result.stderr.strip()

    def test_timeout_message_names_the_limit(self, monkeypatch):
        """The only diagnostic a user sees must say how long was waited."""
        monkeypatch.setattr(subprocess, "run", _raise_timeout)

        result = run_subprocess_safe(FFPROBE_CMD, timeout=120)

        assert "120" in result.stderr
        assert "timed out" in result.stderr.lower()

    def test_timeout_message_carries_the_error_context(self, monkeypatch):
        """Without the context the log cannot say *which* step timed out."""
        monkeypatch.setattr(subprocess, "run", _raise_timeout)

        result = run_subprocess_safe(
            FFPROBE_CMD, timeout=120, error_context="Keyframes extraction"
        )

        assert result.stderr.startswith("Keyframes extraction: ")

    def test_timeout_message_omits_the_separator_without_context(self, monkeypatch):
        """An empty context must not produce a dangling ``": "`` prefix."""
        monkeypatch.setattr(subprocess, "run", _raise_timeout)

        result = run_subprocess_safe(FFPROBE_CMD, timeout=120)

        assert not result.stderr.startswith(": ")
        assert result.stderr.startswith("Command timed out")

    def test_timeout_result_carries_the_command(self, monkeypatch):
        """``args`` is what lets a caller report the command that failed."""
        monkeypatch.setattr(subprocess, "run", _raise_timeout)

        assert run_subprocess_safe(FFPROBE_CMD, timeout=120).args == FFPROBE_CMD

    def test_timeout_is_logged(self, monkeypatch):
        """A swallowed exception that logs nothing is an invisible failure."""
        monkeypatch.setattr(subprocess, "run", _raise_timeout)

        with patch("app.process_utils.safe_push_log") as logged:
            run_subprocess_safe(FFPROBE_CMD, timeout=120, error_context="Keyframes")

        assert logged.call_count == 1
        assert "Keyframes" in str(logged.call_args.args[0])


class TestMissingBinaryFallback:
    """A missing ffprobe/ffmpeg is an OSError, and must not escape."""

    def test_missing_binary_does_not_raise(self, monkeypatch):
        """``FileNotFoundError`` is an ``OSError`` and belongs to the fallback."""
        monkeypatch.setattr(subprocess, "run", _raise_missing_binary)

        result = run_subprocess_safe(FFPROBE_CMD)

        assert isinstance(result, subprocess.CompletedProcess)
        assert result.returncode != 0

    def test_missing_binary_reports_strings(self, monkeypatch):
        """Same string contract as the timeout branch — callers cannot tell them apart."""
        monkeypatch.setattr(subprocess, "run", _raise_missing_binary)

        result = run_subprocess_safe(FFPROBE_CMD)

        assert isinstance(result.stdout, str)
        assert isinstance(result.stderr, str)
        assert result.stderr.strip()

    def test_missing_binary_message_names_the_cause(self, monkeypatch):
        """The user's only clue that the tool is absent rather than broken."""
        monkeypatch.setattr(subprocess, "run", _raise_missing_binary)

        result = run_subprocess_safe(FFPROBE_CMD, error_context="Keyframes extraction")

        assert result.stderr.startswith("Keyframes extraction: ")
        assert "ffprobe" in result.stderr

    def test_permission_error_is_also_caught(self, monkeypatch):
        """Any ``OSError`` — a non-executable binary included — takes this path."""

        def _raise_permission(*args, **kwargs):
            raise PermissionError(13, "Permission denied", "ffmpeg")

        monkeypatch.setattr(subprocess, "run", _raise_permission)

        result = run_subprocess_safe(["ffmpeg", "-i", "in.mkv"])

        assert result.returncode != 0
        assert "ffmpeg" in result.stderr

    def test_missing_binary_is_logged(self, monkeypatch):
        """As above: swallowing this without a line makes it invisible."""
        monkeypatch.setattr(subprocess, "run", _raise_missing_binary)

        with patch("app.process_utils.safe_push_log") as logged:
            run_subprocess_safe(FFPROBE_CMD)

        assert logged.call_count == 1


class TestTimeoutIsHonoured:
    """A caller asking for 120 s must not silently get the 60 s default."""

    def test_callers_timeout_reaches_subprocess_run(self, monkeypatch):
        """``get_keyframes`` passes 120; packet listing needs every second of it."""
        seen = {}

        def _record(*args, **kwargs):
            seen.update(kwargs)
            return subprocess.CompletedProcess(args[0], 0, "", "")

        monkeypatch.setattr(subprocess, "run", _record)
        run_subprocess_safe(FFPROBE_CMD, timeout=120)

        assert seen["timeout"] == 120

    def test_default_timeout_is_sixty_seconds(self, monkeypatch):
        """The documented default, which the signature and the docstring agree on."""
        seen = {}

        def _record(*args, **kwargs):
            seen.update(kwargs)
            return subprocess.CompletedProcess(args[0], 0, "", "")

        monkeypatch.setattr(subprocess, "run", _record)
        run_subprocess_safe(FFPROBE_CMD)

        assert seen["timeout"] == 60

    def test_output_is_captured_as_text(self, monkeypatch):
        """Both callers read ``.stdout``/``.stderr`` as ``str``, never bytes."""
        seen = {}

        def _record(*args, **kwargs):
            seen.update(kwargs)
            return subprocess.CompletedProcess(args[0], 0, "", "")

        monkeypatch.setattr(subprocess, "run", _record)
        run_subprocess_safe(FFPROBE_CMD)

        assert seen["capture_output"] is True
        assert seen["text"] is True


class TestSuccessIsPassedThrough:
    """The happy path must not be reshaped by the error handling."""

    def test_successful_result_is_returned_unchanged(self, monkeypatch):
        """A real result reaches the caller as-is, log-free."""
        real = subprocess.CompletedProcess(FFPROBE_CMD, 0, "12.0,K_\n", "")
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: real)

        with patch("app.process_utils.safe_push_log") as logged:
            result = run_subprocess_safe(FFPROBE_CMD, timeout=120)

        assert result is real
        assert logged.call_count == 0

    def test_non_zero_exit_is_not_rewritten(self, monkeypatch):
        """A process that ran and failed keeps its own code and stderr."""
        real = subprocess.CompletedProcess(FFPROBE_CMD, 3, "", "Invalid data found")
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: real)

        result = run_subprocess_safe(FFPROBE_CMD, timeout=120)

        assert result.returncode == 3
        assert result.stderr == "Invalid data found"


class TestLiveCallersSurviveAFailedProcess:
    """The chain, not the unit: what the two real call sites do with the fallback."""

    def test_get_keyframes_returns_empty_when_ffprobe_is_missing(self, monkeypatch):
        """No keyframes, no exception — the cut falls back to exact timestamps."""
        from app.cut_utils import get_keyframes

        monkeypatch.setattr(subprocess, "run", _raise_missing_binary)

        with patch("app.cut_utils.push_log"):
            assert get_keyframes(Path("video.mkv")) == []

    def test_get_keyframes_returns_empty_on_timeout(self, monkeypatch):
        """A long packet listing that overruns 120 s degrades, it does not crash."""
        from app.cut_utils import get_keyframes

        monkeypatch.setattr(subprocess, "run", _raise_timeout)

        with patch("app.cut_utils.push_log"):
            assert get_keyframes(Path("video.mkv")) == []

    def test_get_keyframes_reports_the_failure_to_the_user(self, monkeypatch):
        """The blanket ``except Exception`` must not be what handles this."""
        from app.cut_utils import get_keyframes

        monkeypatch.setattr(subprocess, "run", _raise_missing_binary)

        with patch("app.cut_utils.push_log") as push_log:
            get_keyframes(Path("video.mkv"))

        logged = " ".join(str(call.args[0]) for call in push_log.call_args_list)
        assert "ffprobe" in logged

    def test_metadata_customization_returns_false_when_ffmpeg_is_missing(
        self, monkeypatch, tmp_path
    ):
        """``result.stderr.strip()`` on the failure branch needs a real string."""
        from app.medias_utils import customize_video_metadata

        video = tmp_path / "video.mkv"
        video.write_bytes(b"not a real video")

        monkeypatch.setattr(subprocess, "run", _raise_missing_binary)

        # customize_video_metadata imports safe_push_log inside its own body,
        # so the name resolves from app.logs_utils at call time.
        with patch("app.logs_utils.safe_push_log"):
            assert customize_video_metadata(video, "A Title", duration=42) is False

        assert video.exists(), "the original must survive a failed metadata pass"


class TestDeadSiblingsAreStillDead:
    """Three helpers in this module are called by nothing, and that is load-bearing.

    ``run_subprocess_with_progress``, ``check_command_available`` and
    ``get_command_version`` are imported by no ``app/`` module. The first one
    carries two real defects that only matter if it ever goes live: its read
    loop drains ``stdout`` while leaving ``stderr`` piped and unread, which
    deadlocks on any command that writes more than a pipe buffer to stderr —
    ffmpeg writes its progress there — and its ``TimeoutExpired`` branch returns
    without killing the child, leaving an orphan behind. Neither is fixed here,
    because fixing unreachable code is not this pass's business; this rule makes
    wiring one of them up a deliberate act rather than an accident.
    """

    def test_progress_and_probe_helpers_have_no_callers_in_app(self):
        """If this turns red, the defects in the docstring above became live."""
        app_dir = Path(__file__).resolve().parents[1] / "app"
        dead = (
            "run_subprocess_with_progress",
            "check_command_available",
            "get_command_version",
        )

        callers = {name: [] for name in dead}
        for module in sorted(app_dir.rglob("*.py")):
            if module.name == "process_utils.py":
                continue
            text = module.read_text(encoding="utf-8")
            for name in dead:
                if name in text:
                    callers[name].append(module.name)

        assert callers == {name: [] for name in dead}, (
            f"a dead process helper gained a caller: {callers} — read this "
            "class's docstring before wiring it up"
        )


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
