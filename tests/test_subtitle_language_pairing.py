"""
Pairing each cut subtitle file with the language it actually contains.

When a section is cut from a download that carries subtitles,
`process_subtitles_for_cutting()` cuts every subtitle file and hands
`build_cut_command()` a list of `(language, path)` pairs. That language becomes
the subtitle track's name in the delivered video -- `-metadata:s:s:0
language=<lang>` -- and it also names the file on disk,
`subtitles-cut.<lang>.srt`.

The search it feeds on, `find_subtitle_files_with_languages()`, walks the
requested languages in order but returns an entry only for the ones whose file
exists and validates. The result is therefore *dense*: a language whose file
never arrived is simply absent. The caller used to re-derive the language by
position -- `subtitle_languages[i]` for the i-th file -- which is only correct
while nothing is missing. One gap, and every file after it is labelled with the
language of a different one.

This is the shape that makes it quiet. The download succeeds, a subtitle track
is present, and it is plausible: asking for English and French on a video that
only has French yields a track announced as English that is French throughout,
while the English the user asked for is absent without a word. Asking for
en/fr/es on a video missing French yields a track announced as French that is
Spanish. Nothing fails, so nothing is reported.

The invariant these tests hold the code to is one line: a subtitle file is
labelled with the language it was found under, never with the language that
happens to sit at its index.
"""

import shutil

import pytest

from app.subtitles_utils import (
    find_subtitle_files_optimized,
    find_subtitle_files_with_languages,
    process_subtitles_for_cutting,
)

# Distinct, recognisable text per language, so a mislabelled track is caught by
# what it *contains* and not only by what it is called.
SRT_BODY = {
    "en": "the quick brown fox",
    "fr": "le vif renard brun",
    "es": "el zorro marron rapido",
}


def write_srt(directory, lang):
    """Write a two-cue subtitle file whose text identifies its language."""
    path = directory / f"subtitles.{lang}.srt"
    path.write_text(
        "1\n00:00:05,000 --> 00:00:08,000\n"
        f"{SRT_BODY[lang]} one\n\n"
        "2\n00:00:12,000 --> 00:00:15,000\n"
        f"{SRT_BODY[lang]} two\n",
        encoding="utf-8",
    )
    return path


@pytest.fixture
def recorded_cuts(monkeypatch):
    """
    Replace the ffmpeg cut with a recorder.

    The pairing is what is under test, not the trim, and keeping it off ffmpeg
    lets these rules run in CI, which installs no ffmpeg.
    """
    calls = []

    def fake_cut(subtitle_path, start_time, duration, output_path, **kwargs):
        calls.append((subtitle_path, output_path))
        output_path.write_text(
            subtitle_path.read_text(encoding="utf-8"), encoding="utf-8"
        )
        return True

    monkeypatch.setattr("app.subtitles_utils.cut_subtitle_file", fake_cut)
    return calls


class TestFindSubtitleFilesWithLanguages:
    """The search reports the language it found each file under."""

    def test_pairs_every_requested_language(self, tmp_path):
        for lang in ("en", "fr"):
            write_srt(tmp_path, lang)

        found = find_subtitle_files_with_languages("video", tmp_path, ["en", "fr"])

        assert [(lang, path.name) for lang, path in found] == [
            ("en", "subtitles.en.srt"),
            ("fr", "subtitles.fr.srt"),
        ]

    def test_missing_language_is_absent_rather_than_shifting_the_rest(self, tmp_path):
        """A gap drops its own entry and leaves the others correctly labelled."""
        write_srt(tmp_path, "en")
        write_srt(tmp_path, "es")

        found = find_subtitle_files_with_languages(
            "video", tmp_path, ["en", "fr", "es"]
        )

        assert [(lang, path.name) for lang, path in found] == [
            ("en", "subtitles.en.srt"),
            ("es", "subtitles.es.srt"),
        ]

    def test_language_matches_the_file_it_was_found_under(self, tmp_path):
        """The only file present keeps its own language, whatever its position."""
        write_srt(tmp_path, "fr")

        found = find_subtitle_files_with_languages("video", tmp_path, ["en", "fr"])

        assert len(found) == 1
        lang, path = found[0]
        assert lang == "fr"
        assert SRT_BODY["fr"] in path.read_text(encoding="utf-8")

    def test_no_file_found_yields_no_pair(self, tmp_path):
        assert find_subtitle_files_with_languages("video", tmp_path, ["en", "fr"]) == []


class TestFindSubtitleFilesOptimizedContract:
    """`find_subtitle_files_optimized()` still answers a plain list of paths."""

    def test_returns_paths_not_pairs(self, tmp_path):
        """app/main.py passes this straight to embed_subtitles_manually()."""
        write_srt(tmp_path, "en")
        write_srt(tmp_path, "fr")

        found = find_subtitle_files_optimized("video", tmp_path, ["en", "fr"])

        assert [path.name for path in found] == [
            "subtitles.en.srt",
            "subtitles.fr.srt",
        ]
        for path in found:
            assert path.exists()
            assert path.suffix == ".srt"

    def test_drops_missing_languages_without_placeholders(self, tmp_path):
        """A gap shortens the list; it never yields a None the caller would unlink."""
        write_srt(tmp_path, "fr")

        found = find_subtitle_files_optimized("video", tmp_path, ["en", "fr"])

        assert [path.name for path in found] == ["subtitles.fr.srt"]


class TestProcessSubtitlesForCutting:
    """The cut file is named, and announced, for the language it contains."""

    def test_all_languages_present_is_unchanged(self, tmp_path, recorded_cuts):
        """The shape that always worked, pinned so the fix does not move it."""
        for lang in ("en", "fr"):
            write_srt(tmp_path, lang)

        result = process_subtitles_for_cutting(
            "video", tmp_path, ["en", "fr"], 4.0, 12.0
        )

        assert [(lang, path.name) for lang, path in result] == [
            ("en", "subtitles-cut.en.srt"),
            ("fr", "subtitles-cut.fr.srt"),
        ]

    def test_first_language_missing_does_not_relabel_the_second(
        self, tmp_path, recorded_cuts
    ):
        """
        Requesting en+fr on a video that only has French.

        The returned language is what ffmpeg writes as the track's language, so
        this is the difference between a French track called French and a French
        track called English.
        """
        write_srt(tmp_path, "fr")

        result = process_subtitles_for_cutting(
            "video", tmp_path, ["en", "fr"], 4.0, 12.0
        )

        assert len(result) == 1
        lang, cut_path = result[0]
        assert lang == "fr"
        assert cut_path.name == "subtitles-cut.fr.srt"

    def test_middle_language_missing_does_not_relabel_the_last(
        self, tmp_path, recorded_cuts
    ):
        """Requesting en+fr+es on a video missing French: es must stay es."""
        write_srt(tmp_path, "en")
        write_srt(tmp_path, "es")

        result = process_subtitles_for_cutting(
            "video", tmp_path, ["en", "fr", "es"], 4.0, 12.0
        )

        assert [(lang, path.name) for lang, path in result] == [
            ("en", "subtitles-cut.en.srt"),
            ("es", "subtitles-cut.es.srt"),
        ]

    def test_cut_file_holds_the_text_of_the_language_it_claims(
        self, tmp_path, recorded_cuts
    ):
        """Read the delivered bytes, not just the name it was given."""
        write_srt(tmp_path, "en")
        write_srt(tmp_path, "es")

        result = process_subtitles_for_cutting(
            "video", tmp_path, ["en", "fr", "es"], 4.0, 12.0
        )

        for lang, cut_path in result:
            content = cut_path.read_text(encoding="utf-8")
            assert SRT_BODY[lang] in content
            for other, text in SRT_BODY.items():
                if other != lang:
                    assert text not in content

    def test_each_found_file_is_cut_exactly_once(self, tmp_path, recorded_cuts):
        """No language is skipped and none is cut twice into another's name."""
        write_srt(tmp_path, "en")
        write_srt(tmp_path, "es")

        process_subtitles_for_cutting("video", tmp_path, ["en", "fr", "es"], 4.0, 12.0)

        assert [
            (source.name, destination.name) for source, destination in recorded_cuts
        ] == [
            ("subtitles.en.srt", "subtitles-cut.en.srt"),
            ("subtitles.es.srt", "subtitles-cut.es.srt"),
        ]

    def test_no_subtitle_file_yields_no_work(self, tmp_path, recorded_cuts):
        result = process_subtitles_for_cutting(
            "video", tmp_path, ["en", "fr"], 0.0, 10.0
        )

        assert result == []
        assert recorded_cuts == []


@pytest.mark.external
@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
class TestProcessSubtitlesForCuttingWithRealFfmpeg:
    """The same rule through the real trim, on the file the user receives."""

    def test_mislabelled_track_through_a_real_cut(self, tmp_path):
        """A real ffmpeg trim of French subtitles must land in the fr file."""
        write_srt(tmp_path, "fr")

        result = process_subtitles_for_cutting(
            "video", tmp_path, ["en", "fr"], 4.0, 12.0
        )

        assert len(result) == 1
        lang, cut_path = result[0]
        assert lang == "fr"
        assert cut_path.name == "subtitles-cut.fr.srt"
        assert cut_path.exists()
        content = cut_path.read_text(encoding="utf-8")
        assert SRT_BODY["fr"] in content
        assert SRT_BODY["en"] not in content
