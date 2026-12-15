"""
Mapping a requested section onto the video SponsorBlock shortened.

When the user asks for a section *and* SponsorBlock removal is active, HomeTube
downloads the whole video with `--sponsorblock-remove` -- so yt-dlp hands back a
file with the sponsor spans cut out -- and only then cuts the section with
ffmpeg. The timestamps the user typed belong to the *original* video, so they
have to be mapped onto the shortened one before ffmpeg sees them.

`calculate_sponsor_overlap()` adjusted the end and left the start where it was.
That keeps the duration right and takes it from the wrong place: a sponsor read
removed *before* the requested start pulls everything after it earlier, so the
cut landed late by exactly that much. Worse, the function reported nothing at
all in that case, because its log was gated on a segment overlapping the
section -- which is false precisely when the shift is the only effect.

The invariant these tests hold the code to is one line: an instant `t` of the
original timeline sits at `t - (removed time before t)` in the shortened file.
"""

import pytest

from app.sponsors_utils import (
    calculate_sponsor_overlap,
    merge_sponsor_spans,
    sponsor_time_before,
)


def seg(start, end, category="sponsor"):
    return {"start": start, "end": end, "category": category}


def shortened_position(instant, segments):
    """Where `instant` ends up once `segments` are cut out, computed independently
    of the module under test: walk the spans and subtract what precedes it."""
    removed = 0.0
    for segment in sorted(segments, key=lambda s: s["start"]):
        seg_start, seg_end = segment["start"], segment["end"]
        if seg_end <= instant:
            removed += seg_end - seg_start
        elif seg_start < instant:
            removed += instant - seg_start
    return instant - removed


# === THE DEFECT: A SPONSOR BEFORE THE SECTION MOVES THE SECTION ===


def test_sponsor_entirely_before_the_section_shifts_the_cut():
    """A 60s sponsor read before the requested start pulls the cut 60s earlier.

    This is the regression. The old code returned (0, 360) -- no time removed
    inside the section, so the end was left alone and the start was never
    considered -- and ffmpeg cut 05:00 -> 06:00 of a file where that content had
    moved to 04:00 -> 05:00. The user got the wrong minute of video, silently.
    """
    segments = [seg(0, 60)]

    removed, start, end = calculate_sponsor_overlap(300, 360, segments)

    assert (start, end) == (240, 300)
    assert removed == 0, "nothing was removed from inside the section"
    assert end - start == 60, "the requested duration is unchanged"


def test_an_intro_before_the_section_shifts_it_too():
    """The ordinary YouTube shape: something removed near 0:00, a cut later on."""
    segments = [seg(0, 15, "intro"), seg(310, 330)]

    removed, start, end = calculate_sponsor_overlap(300, 360, segments)

    assert (start, end) == (285, 325)
    assert removed == 20, "only the segment inside the section shortens the cut"


def test_a_segment_straddling_the_start_moves_the_start_to_what_survives():
    """A span the start falls inside no longer exists in the file.

    The first surviving frame at or after 05:00 is the original 05:20, which the
    removal has pulled back to 04:40 -- so that is where the cut begins.
    """
    segments = [seg(280, 320)]

    removed, start, end = calculate_sponsor_overlap(300, 360, segments)

    assert (start, end) == (280, 320)
    assert removed == 20, "the removed part inside the section is 300 -> 320"
    assert end - start == 40, "40s of the requested minute survive"


# === WHAT MUST NOT CHANGE ===


def test_a_sponsor_inside_the_section_only_shortens_the_end():
    """The one case the original code got right, pinned so the fix keeps it."""
    segments = [seg(310, 330)]

    assert calculate_sponsor_overlap(300, 360, segments) == (20, 300, 340)


def test_a_sponsor_after_the_section_changes_nothing():
    segments = [seg(400, 460)]

    assert calculate_sponsor_overlap(300, 360, segments) == (0, 300, 360)


def test_no_segments_returns_the_section_untouched():
    assert calculate_sponsor_overlap(300, 360, []) == (0, 300, 360)


def test_segments_that_are_all_empty_are_treated_as_no_segments():
    """A zero-length or inverted span removes nothing and must not move a bound."""
    segments = [seg(100, 100), seg(200, 150)]

    assert calculate_sponsor_overlap(300, 360, segments) == (0, 300, 360)


# === OVERLAPPING SUBMISSIONS ARE A UNION, NOT A SUM ===


def test_two_overlapping_segments_count_once():
    """yt-dlp removes the union of the spans, so the time removed is 40s, not 60s.

    SponsorBlock returns a `sponsor` and a `selfpromo` over the same read often
    enough that summing them is a live over-count: the cut would be shortened by
    more than the file actually lost.
    """
    segments = [seg(300, 340), seg(320, 340, "selfpromo")]

    removed, start, end = calculate_sponsor_overlap(300, 400, segments)

    assert removed == 40
    assert (start, end) == (300, 360)


def test_overlapping_segments_before_the_section_shift_it_once():
    segments = [seg(0, 60), seg(30, 90, "selfpromo")]

    removed, start, end = calculate_sponsor_overlap(300, 360, segments)

    assert (start, end) == (210, 270), "90s of union removed, not 120s"
    assert removed == 0


def test_adjacent_segments_merge_into_one_span():
    assert merge_sponsor_spans([seg(0, 30), seg(30, 60)]) == [(0.0, 60.0)]


def test_disjoint_segments_stay_separate_and_sorted():
    assert merge_sponsor_spans([seg(100, 120), seg(10, 20)]) == [
        (10.0, 20.0),
        (100.0, 120.0),
    ]


def test_a_nested_segment_does_not_shrink_the_span_around_it():
    """A `selfpromo` submitted inside a longer `sponsor` is a real SponsorBlock
    shape, and merging has to keep the outer span's start: the union of
    0 -> 100 and 50 -> 60 is 0 -> 100, not 50 -> 100."""
    assert merge_sponsor_spans([seg(0, 100), seg(50, 60, "selfpromo")]) == [
        (0.0, 100.0)
    ]

    removed, start, end = calculate_sponsor_overlap(
        300, 360, [seg(0, 100), seg(50, 60)]
    )

    assert (start, end) == (200, 260), "100s removed before the section, not 50s"
    assert removed == 0


def test_malformed_segments_are_skipped_rather_than_raising():
    """The API's own parser is lenient, so this one must be too."""
    segments = [
        {"category": "sponsor"},
        {"start": "nope", "end": 10, "category": "sponsor"},
        {"start": None, "end": None, "category": "sponsor"},
        seg(10, 20),
    ]

    assert merge_sponsor_spans(segments) == [(10.0, 20.0)]


def test_a_section_survives_segments_it_cannot_read():
    """The whole function, not just the parser: a malformed entry alongside a
    readable one must still produce a mapped section instead of an exception.

    The per-segment log loop reads `start` and `end` a second time, so a guard
    in merge_sponsor_spans() alone does not cover this path.
    """
    segments = [
        {"category": "sponsor"},
        {"start": "nope", "end": 10, "category": "sponsor"},
        seg(0, 60),
    ]

    assert calculate_sponsor_overlap(300, 360, segments) == (0, 240, 300)


def test_a_section_survives_segments_that_are_all_unreadable():
    segments = [{"category": "sponsor"}, {"start": None, "end": None}]

    assert calculate_sponsor_overlap(300, 360, segments) == (0, 300, 360)


# === THE MAPPING ITSELF ===


@pytest.mark.parametrize(
    "instant,expected",
    [
        (0, 0.0),
        (10, 0.0),
        (30, 20.0),
        (40, 20.0),
        (100, 20.0),
    ],
)
def test_sponsor_time_before_counts_only_what_precedes(instant, expected):
    spans = merge_sponsor_spans([seg(10, 30)])

    assert sponsor_time_before(instant, spans) == expected


@pytest.mark.parametrize(
    "segments",
    [
        [seg(0, 60)],
        [seg(0, 15, "intro"), seg(310, 330)],
        [seg(280, 320)],
        [seg(310, 330)],
        [seg(400, 460)],
        [seg(0, 10), seg(100, 110), seg(305, 315), seg(350, 355)],
    ],
    ids=["before", "intro+inside", "straddling", "inside", "after", "scattered"],
)
def test_both_bounds_land_where_the_shortened_file_puts_them(segments):
    """The general contract, against an independent computation of the mapping.

    Every case above is one instance of this; it is stated separately so a future
    rewrite of the function is held to the mapping rather than to six examples.
    """
    _, start, end = calculate_sponsor_overlap(300, 360, segments)

    assert start == int(shortened_position(300, segments))
    assert end == int(shortened_position(360, segments))


@pytest.mark.parametrize(
    "segments",
    [
        [seg(0, 60)],
        [seg(400, 460)],
        [seg(0, 15, "intro"), seg(310, 330)],
        [seg(280, 320)],
    ],
)
def test_the_cut_never_starts_before_the_file_does(segments):
    """A mapped start is a real coordinate in a real file: never negative."""
    _, start, end = calculate_sponsor_overlap(300, 360, segments)

    assert start >= 0
    assert end >= start


# === THE MOVE IS REPORTED, NOT SILENT ===


def test_a_shift_with_no_overlap_is_still_reported(monkeypatch):
    """Half of the defect was that this case logged nothing at all.

    The old gate was "a segment overlaps the section", so the one case where the
    section moved without shrinking produced no line in the download log -- the
    user had no way to know the cut had been displaced.
    """
    lines = []
    monkeypatch.setattr("app.sponsors_utils.push_log", lines.append)

    calculate_sponsor_overlap(300, 360, [seg(0, 60)])

    assert lines, "a section that moved must say so"
    assert any(
        "240" in line or "04:00" in line for line in lines
    ), f"the new start must appear in the log, got: {lines}"


def test_an_untouched_section_stays_quiet(monkeypatch):
    """The other direction: nothing moved, nothing to say."""
    lines = []
    monkeypatch.setattr("app.sponsors_utils.push_log", lines.append)

    calculate_sponsor_overlap(300, 360, [seg(400, 460)])

    assert lines == []


@pytest.mark.parametrize(
    "segments,duration",
    [
        ([seg(0, 60)], 60),
        ([seg(310, 330)], 40),
        ([seg(0, 15, "intro"), seg(310, 330)], 40),
        ([seg(280, 320)], 40),
    ],
    ids=["before", "inside", "intro+inside", "straddling"],
)
def test_the_reported_duration_is_the_one_the_user_will_get(
    monkeypatch, segments, duration
):
    """The log's closing line must measure between the two *mapped* bounds.

    Measuring from the unadjusted start was how the shift stayed invisible even
    once it was computed: for a pure displacement it reports 0s of useful
    content for a cut that is a full minute long.
    """
    lines = []
    monkeypatch.setattr("app.sponsors_utils.push_log", lines.append)

    _, start, end = calculate_sponsor_overlap(300, 360, segments)

    assert end - start == duration
    assert any(
        f"{duration}s" in line for line in lines
    ), f"expected the log to state {duration}s of content, got: {lines}"
