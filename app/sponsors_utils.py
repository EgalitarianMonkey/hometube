"""
SponsorBlock Integration Utilities for HomeTube

Provides functions for SponsorBlock segment retrieval, analysis, and configuration
for skipping sponsor segments, introductions, outros, and other video segments.
"""

import json
import requests
from urllib.parse import urlparse

from app.translations import t
from app.logs_utils import push_log_generic as push_log, safe_push_log
from app.medias_utils import video_id_from_url
from app.display_utils import fmt_hhmmss
from app.core import (
    build_sponsorblock_params as core_build_sponsorblock_params,
    get_sponsorblock_config as core_get_sponsorblock_config,
)

# SponsorBlock API configuration
SPONSORBLOCK_API = "https://sponsor.ajay.app"


def fetch_sponsorblock_segments(
    url_or_id: str,
    categories=("sponsor", "selfpromo", "interaction", "intro", "outro", "preview"),
    api=SPONSORBLOCK_API,
    timeout=15,
):
    """
    Fetch SponsorBlock segments for a video.

    Args:
        url_or_id: Video URL or YouTube video ID
        categories: Categories to fetch
        api: SponsorBlock API endpoint
        timeout: Request timeout

    Returns:
        List of segments or empty list if unavailable/error
    """
    try:
        # Extract video ID - this will return empty string for non-YouTube URLs
        vid = url_or_id if len(url_or_id) == 11 else video_id_from_url(url_or_id)

        # If no valid YouTube video ID found, return empty list (not an error)
        if not vid or len(vid) != 11:
            return []

        # Validate that the video ID contains only valid characters
        if not vid.replace("-", "").replace("_", "").isalnum():
            return []

        r = requests.get(
            f"{api}/api/skipSegments",
            params={"videoID": vid, "categories": json.dumps(list(categories))},
            timeout=timeout,
        )

        # Handle different status codes appropriately
        if r.status_code == 404:
            # No sponsor segments found for this video (normal case)
            return []
        elif r.status_code == 400:
            # Bad request - likely invalid video ID format
            return []
        elif r.status_code == 403:
            # Forbidden - video might be private or restricted
            return []
        elif r.status_code >= 500:
            # Server error - SponsorBlock API issue
            return []

        r.raise_for_status()

        # Parse response
        raw = r.json()
        if not isinstance(raw, list):
            return []

        segments = []
        for x in raw:
            try:
                if isinstance(x, dict) and "segment" in x and "category" in x:
                    segment_data = x["segment"]
                    if isinstance(segment_data, list) and len(segment_data) >= 2:
                        segments.append(
                            {
                                "start": float(segment_data[0]),
                                "end": float(segment_data[1]),
                                "category": x["category"],
                            }
                        )
            except (ValueError, TypeError, KeyError):
                # Skip malformed segment data
                continue

        return segments

    except requests.exceptions.Timeout:
        # Timeout - SponsorBlock API is slow
        return []
    except requests.exceptions.ConnectionError:
        # Network issues
        return []
    except requests.exceptions.RequestException:
        # Other request errors
        return []
    except Exception:
        # Any other unexpected error
        return []


def get_sponsorblock_segments(
    url: str, cookies_part: list[str], categories: list[str] = None
) -> list[dict]:
    """
    Retrieves SponsorBlock segments from a video via direct API.
    Returns a list of segments with 'start' and 'end' in seconds.

    Args:
        url: Video URL
        cookies_part: Cookie parameters (not used for direct API)
        categories: List of categories to retrieve (default: all)
    """
    try:
        push_log(t("log_fetching_sponsorblock"))

        # Check if this is a YouTube URL
        parsed_url = urlparse(url)
        is_youtube = parsed_url.netloc.endswith(
            "youtube.com"
        ) or parsed_url.netloc.endswith("youtu.be")

        # Use specified categories or default ones
        if categories is None:
            categories = [
                "sponsor",
                "selfpromo",
                "interaction",
                "intro",
                "outro",
                "preview",
            ]

        # Try to fetch segments regardless of platform
        segments = fetch_sponsorblock_segments(url, categories=categories)

        if segments:
            # Display summary of found segments by category
            category_counts = {}
            total_duration = 0
            for seg in segments:
                cat = seg["category"]
                duration = seg["end"] - seg["start"]
                category_counts[cat] = category_counts.get(cat, 0) + 1
                total_duration += duration

            push_log(t("log_found_segments", count=len(segments)))

            # Display concise summary
            summary_parts = []
            for category, count in sorted(category_counts.items()):
                summary_parts.append(f"{category}: {count}")

            push_log(f"📋 Categories found: {', '.join(summary_parts)}")
            push_log(f"⏱️ Total sponsor content: {fmt_hhmmss(int(total_duration))}")

            # Display detailed info for each segment
            for seg in segments:
                start_str = fmt_hhmmss(int(seg["start"]))
                end_str = fmt_hhmmss(int(seg["end"]))
                duration = int(seg["end"] - seg["start"])
                push_log(
                    t(
                        "log_segment_info",
                        type=seg["category"],
                        start=start_str,
                        end=end_str,
                        duration=duration,
                    )
                )
        else:
            # No segments found - provide context-appropriate message
            if is_youtube:
                video_id = video_id_from_url(url)
                if video_id:
                    push_log(t("log_sponsorblock_no_data"))
                    push_log(
                        "💡 This YouTube video has no community-submitted sponsor segments"
                    )
                else:
                    push_log("⚠️ Could not extract valid YouTube video ID from URL")
            else:
                push_log("ℹ️ SponsorBlock data not available for this platform")
                push_log(f"🔗 Platform: {parsed_url.netloc}")
                push_log("💡 SponsorBlock is a YouTube-specific community database")

        return segments

    except Exception as e:
        push_log(t("log_sponsorblock_error", error=e))
        return []


def merge_sponsor_spans(sponsor_segments: list[dict]) -> list[tuple[float, float]]:
    """
    Reduce sponsor segments to the disjoint spans yt-dlp actually removes.

    SponsorBlock can return two segments that overlap each other -- a `sponsor`
    and a `selfpromo` submission covering the same read, for instance -- and
    yt-dlp removes their *union*, not the sum of their lengths. Summing the raw
    segments therefore over-counts the time removed, so every calculation below
    works on merged spans.

    Args:
        sponsor_segments: List of segments with 'start' and 'end' in seconds

    Returns:
        Disjoint (start, end) spans, sorted by start
    """
    spans: list[tuple[float, float]] = []
    for segment in sponsor_segments:
        try:
            seg_start = float(segment["start"])
            seg_end = float(segment["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if seg_end > seg_start:
            spans.append((seg_start, seg_end))

    spans.sort()

    merged: list[tuple[float, float]] = []
    for seg_start, seg_end in spans:
        if merged and seg_start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], seg_end))
        else:
            merged.append((seg_start, seg_end))

    return merged


def sponsor_time_before(
    instant: float, merged_spans: list[tuple[float, float]]
) -> float:
    """
    Total removed time strictly before an instant of the original timeline.

    This is the whole of the mapping between the two timelines: a viewer's
    timestamp `t` in the original video sits at `t - sponsor_time_before(t)` in
    the file yt-dlp produced, because everything removed ahead of it has pulled
    it earlier. An instant that falls *inside* a removed span counts only the
    part of that span before it, which places it exactly where the span's
    remainder begins -- the first surviving frame at or after `t`.

    Args:
        instant: Time in the original (pre-removal) timeline, in seconds
        merged_spans: Disjoint spans from merge_sponsor_spans()

    Returns:
        Seconds removed before `instant`
    """
    total = 0.0
    for span_start, span_end in merged_spans:
        if span_end <= instant:
            total += span_end - span_start
        elif span_start < instant:
            total += instant - span_start
            break
        else:
            break
    return total


def calculate_sponsor_overlap(
    start_sec: int, end_sec: int, sponsor_segments: list[dict]
) -> tuple[int, int, int]:
    """
    Maps a requested section onto the video yt-dlp shortened by removing sponsors.

    Both ends move. The end moves because sponsor time inside the section is
    gone; the *start* moves because sponsor time removed **before** the section
    has pulled the whole remainder of the video earlier. Adjusting only the end
    keeps the right duration and takes it from the wrong place -- a 60s sponsor
    read before the requested start used to shift the cut 60s late, in silence,
    because no segment overlapped the section and the function reported nothing
    at all.

    Args:
        start_sec: Desired section start (seconds, original timeline)
        end_sec: Desired section end (seconds, original timeline)
        sponsor_segments: Segments yt-dlp will remove (the *remove* categories)

    Returns:
        tuple: (sponsor_time_removed_inside_section, adjusted_start, adjusted_end),
            the two adjusted bounds being coordinates in the shortened video
    """
    merged_spans = merge_sponsor_spans(sponsor_segments)
    if not merged_spans:
        return 0, start_sec, end_sec

    removed_before_start = sponsor_time_before(start_sec, merged_spans)
    removed_before_end = sponsor_time_before(end_sec, merged_spans)

    # What disappears from inside the section is the difference between the two,
    # which is also what shortens the cut; the shift before the start is what
    # moves it.
    total_sponsor_time = removed_before_end - removed_before_start
    adjusted_start = start_sec - removed_before_start
    adjusted_end = end_sec - removed_before_end

    # Per-segment detail for the log. This walks the raw segments rather than the
    # merged spans so the user still sees each category by name, and it skips
    # what it cannot read for the same reason merge_sponsor_spans() does -- the
    # API's own parser is lenient, so a malformed entry must not take the
    # download down.
    overlapping_segments = []
    for segment in sponsor_segments:
        try:
            overlap_start = max(start_sec, float(segment["start"]))
            overlap_end = min(end_sec, float(segment["end"]))
        except (KeyError, TypeError, ValueError):
            continue
        if overlap_start < overlap_end:
            overlapping_segments.append(
                {
                    **segment,
                    "overlap_start": overlap_start,
                    "overlap_end": overlap_end,
                    "overlap_duration": overlap_end - overlap_start,
                }
            )

    # Report whenever either bound moved. The old condition was "a segment
    # overlaps the section", which is exactly the case the shift-only defect
    # was invisible in.
    if overlapping_segments or removed_before_start > 0:
        push_log(
            t(
                "log_sponsorblock_analysis",
                start=fmt_hhmmss(start_sec),
                end=fmt_hhmmss(end_sec),
            )
        )
        for seg in overlapping_segments:
            push_log(
                t(
                    "log_sponsorblock_segment_removed",
                    type=seg.get("category", seg.get("type", "unknown")),
                    start=fmt_hhmmss(int(seg["overlap_start"])),
                    end=fmt_hhmmss(int(seg["overlap_end"])),
                    duration=int(seg["overlap_duration"]),
                )
            )
        push_log(t("log_total_sponsor_time", time=int(total_sponsor_time)))
        if removed_before_start > 0:
            push_log(
                t(
                    "log_sponsor_shift_before_section",
                    removed=int(removed_before_start),
                    adjusted_start=fmt_hhmmss(int(adjusted_start)),
                    original_start=fmt_hhmmss(start_sec),
                )
            )
        push_log(
            t(
                "log_cut_until",
                adjusted_end=fmt_hhmmss(int(adjusted_end)),
                original_end=fmt_hhmmss(end_sec),
            )
        )
        push_log(t("log_final_duration", duration=int(adjusted_end - adjusted_start)))

    return int(total_sponsor_time), int(adjusted_start), int(adjusted_end)


def get_sponsorblock_config(sb_choice: str) -> tuple[list[str], list[str]]:
    """
    Returns the SponsorBlock configuration based on user choice or dynamic detection.
    Wrapper around core function with UI-specific dynamic sponsor detection.

    Args:
        sb_choice: User choice for SponsorBlock

    Returns:
        tuple: (remove_categories, mark_categories) - lists of categories to
            remove/mark
    """
    # Import here to avoid circular imports with Streamlit
    try:
        import streamlit as st

        # Check if we have dynamic sponsor detection results (UI-specific feature)
        if (
            "detected_sponsors" in st.session_state
            and st.session_state.detected_sponsors
            and (
                "sponsors_to_remove" in st.session_state
                or "sponsors_to_mark" in st.session_state
            )
        ):
            remove_cats = st.session_state.get("sponsors_to_remove", [])
            mark_cats = st.session_state.get("sponsors_to_mark", [])
            return remove_cats, mark_cats
    except ImportError:
        pass

    # Fallback to core preset configurations
    return core_get_sponsorblock_config(sb_choice)


def build_sponsorblock_params(sb_choice: str) -> list[str]:
    """
    Builds yt-dlp parameters for SponsorBlock based on user choice.

    Args:
        sb_choice: User choice for SponsorBlock

    Returns:
        list: yt-dlp parameters for SponsorBlock
    """
    # Use the core version for the actual logic
    result = core_build_sponsorblock_params(sb_choice)

    # Add UI logs for user feedback
    if "--sponsorblock-remove" in result:
        idx = result.index("--sponsorblock-remove")
        if idx + 1 < len(result):
            safe_push_log(f"SponsorBlock Remove: {result[idx + 1]}")

    if "--sponsorblock-mark" in result:
        idx = result.index("--sponsorblock-mark")
        if idx + 1 < len(result):
            safe_push_log(f"SponsorBlock Mark: {result[idx + 1]}")

    return result
