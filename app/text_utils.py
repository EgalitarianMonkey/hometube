"""
Text utilities for HomeTube.

This module provides text manipulation functions for creating
consistent, filesystem-safe filenames from video titles.
"""

import re
import unicodedata
from pathlib import PurePath

# Windows reserved filenames (case-insensitive)
_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

# Invalid on Windows + generally annoying across platforms
_INVALID_CHARS_RE = re.compile(r'[\\/:*?"<>|]+')
_WHITESPACE_RE = re.compile(r"\s+")
_TRAILING_DOTS_SPACES_RE = re.compile(r"[\. ]+$")


def _sanitize_common(text: str) -> str:
    """Normalize, remove control chars, sanitize invalid filename chars, collapse whitespace."""
    if text is None:
        return ""
    # Normalize unicode
    s = unicodedata.normalize("NFKC", str(text))

    # Remove control characters (incl. newlines/tabs)
    s = "".join(ch for ch in s if unicodedata.category(ch)[0] != "C" or ch in (" ",))

    # Replace invalid filename chars
    s = _INVALID_CHARS_RE.sub("-", s)

    # Collapse whitespace
    s = _WHITESPACE_RE.sub(" ", s).strip()

    # Avoid trailing dots/spaces (Windows)
    s = _TRAILING_DOTS_SPACES_RE.sub("", s).strip()

    return s


def _avoid_reserved_windows_name(s: str) -> str:
    """If the whole filename (without extension) is reserved, prefix underscore."""
    if s.upper() in _RESERVED:
        return f"_{s}"
    return s


# Both separator families: a Linux container writes to SMB shares, and local
# runs can be on Windows, where `\` splits a path as surely as `/` does.
_PATH_SEPARATORS_RE = re.compile(r"[\\/]")


def _sanitize_placeholder(text: str | None, fallback: str) -> str:
    """Make a raw placeholder value safe to put inside a single filename.

    `{title}`, `{channel}` and `{id}` come from the remote side, `{ext}` from
    the downloaded file. Unlike pretty() and slug(), a raw placeholder keeps
    the value as written, except for what could move the file: path
    separators become "-", control characters (NUL, newlines...) are
    dropped, and a value made only of dots and spaces names nothing, so it
    falls back like an empty one.
    """
    if text is None:
        return fallback
    s = "".join(ch for ch in str(text) if unicodedata.category(ch) != "Cc")
    s = _PATH_SEPARATORS_RE.sub("-", s)
    if not s.strip(". "):
        return fallback
    return s


def is_contained_relative_path(name: str) -> bool:
    """True when `name`, joined onto a folder, cannot leave that folder.

    Refuses an empty name, a NUL byte, a rooted or drive-qualified path, a
    name that is the folder itself ("." or "./"), and any ".." component,
    whichever separator family spells it. A name with its own separators
    that stays inside the folder ("Channel/Title.mkv") is accepted.
    """
    if not name or not name.strip() or "\x00" in name:
        return False
    if name[0] in "/\\":
        return False
    if ".." in _PATH_SEPARATORS_RE.split(name):
        return False
    path = PurePath(name)
    if path.is_absolute() or path.anchor:
        return False
    return bool(path.parts)


def slug(text: str, max_length: int = 120) -> str:
    """
    Slugify into lowercase-kebab-case, safe for filenames.
    Keeps ASCII letters/digits; strips diacritics; replaces separators with '-'.

    Args:
        text: Input text to slugify
        max_length: Maximum length of the resulting slug (default: 120)

    Returns:
        str: Slugified text, safe for filenames and URLs

    Examples:
        >>> slug("Hello World!")
        'hello-world'
        >>> slug("Vidéo en français 🎬")
        'video-en-francais'
        >>> slug("  --Test-- ")
        'test'
        >>> slug("")
        'untitled'
    """
    s = _sanitize_common(text)

    # Strip accents/diacritics -> ASCII-ish
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))

    # Lowercase
    s = s.lower()

    # Replace anything not alnum with '-'
    s = re.sub(r"[^a-z0-9]+", "-", s)
    s = s.strip("-")

    if not s:
        s = "untitled"

    # Enforce max length
    s = s[:max_length].rstrip("-")

    s = _avoid_reserved_windows_name(s)
    return s


def pretty(text: str, max_length: int = 120) -> str:
    """
    Pretty filename: Title Case with spaces, but sanitized for filesystem.
    Keeps accents (more human), removes invalid filename chars.

    Args:
        text: Input text to prettify
        max_length: Maximum length of the resulting text (default: 120)

    Returns:
        str: Prettified text in Title Case, safe for filenames

    Examples:
        >>> pretty("je regarde vos vidéos youtube")
        'Je Regarde Vos Vidéos Youtube'
        >>> pretty("hello world!")
        'Hello World'
        >>> pretty("")
        'Untitled'
    """
    s = _sanitize_common(text)
    if not s:
        s = "Untitled"

    # Title Case (simple heuristic)
    # NOTE: This will lowercase acronyms; if you care, we can preserve all-caps tokens.
    s = s.title()

    # Enforce max length
    if len(s) > max_length:
        s = s[:max_length].rstrip()

    s = _avoid_reserved_windows_name(s)
    return s


def idx(i: int, total: int, min_width: int = 2, max_width: int = 3) -> str:
    """
    Produce a zero-padded index width based on playlist size.

    The width is automatically determined based on the total number of videos:
    - For playlists with < 100 videos: 2 digits (01, 02, ...)
    - For playlists with 100-999 videos: 3 digits (001, 002, ...)
    - Capped at max_width to avoid excessive padding

    Args:
        i: Current index (1-based)
        total: Total number of videos in playlist
        min_width: Minimum padding width (default: 2)
        max_width: Maximum padding width (default: 3)

    Returns:
        str: Zero-padded index string

    Examples:
        >>> idx(1, 10)
        '01'
        >>> idx(5, 87)
        '05'
        >>> idx(42, 420)
        '042'
        >>> idx(1, 5)
        '01'
    """
    width = max(min_width, len(str(max(total, 1))))
    width = min(width, max_width)
    return str(i).zfill(width)


def render_title(
    pattern: str,
    *,
    i: int,
    title: str,
    video_id: str,
    ext: str,
    total: int | None = None,
    channel: str | None = None,
) -> str:
    """
    Render a video title from a pattern with placeholders.

    Supported placeholders:
    - {i} or {i:04d}: Video index (1-based), supports Python format spec
    - {idx}: Smart zero-padded index based on total (auto-width: 2-3 digits)
    - {title}: Raw video title
    - {slug(title)}: Slugified video title (lowercase-kebab-case)
    - {pretty(title)}: Prettified video title (Title Case with spaces)
    - {id}: Video ID
    - {ext}: File extension (without dot)
    - {channel}: Channel/uploader name
    - {pretty(channel)}: Prettified channel name
    - {slug(channel)}: Slugified channel name

    The raw placeholders ({title}, {id}, {ext}, {channel}) are inserted as
    received, except that "/" and "\\" become "-" and control characters are
    dropped: a remote value can never add a directory to the name. A pattern
    whose result would leave the playlist folder gets the fallback name.

    Args:
        pattern: Pattern string with placeholders
        i: Video index (1-based recommended)
        title: Raw video title
        video_id: Video ID (required, used for safe fallback)
        ext: File extension without dot (e.g., "mkv", "mp4")
        total: Total number of videos in playlist (for {idx} placeholder, optional)
        channel: Channel/uploader name (optional)

    Returns:
        str: Rendered filename

    Examples:
        >>> render_title("{idx} - {pretty(title)}.{ext}", i=1, title="je regarde vos vidéos", video_id="abc123", ext="mkv", total=10)
        '01 - Je Regarde Vos Vidéos.mkv'
        >>> render_title("{i:04d} - {slug(title)} [{id}].{ext}", i=1, title="Hello World!", video_id="abc123", ext="mkv")
        '0001 - hello-world [abc123].mkv'
        >>> render_title("{pretty(title)} - {channel}.{ext}", i=1, title="Test", video_id="abc", ext="mkv", channel="My Channel")
        'Test - My Channel.mkv'
    """
    # pretty() and slug() clean their own input, so they get the value as it
    # was received. Handing them a pre-cleaned one would rename files already
    # on disk: they collapse a run such as "/:" into one dash only when they
    # see it whole.
    raw_title = title if title else "Untitled"
    raw_channel = channel if channel else ""

    # The raw placeholders go in as written, minus what could move the file.
    safe_title = _sanitize_placeholder(raw_title, "Untitled")
    safe_id = _sanitize_placeholder(video_id, "unknown")
    safe_ext = _sanitize_placeholder(ext, "mkv")
    safe_channel = _sanitize_placeholder(raw_channel, "")
    safe_i = i if i >= 0 else 0
    safe_total = total if total and total > 0 else max(safe_i, 1)

    # The name every pattern falls back to. Digits, pretty() output and a
    # cleaned extension: it cannot leave the folder.
    fallback = f"{idx(safe_i, safe_total)} - {pretty(raw_title)}.{safe_ext}"

    try:
        # Step 1: Replace custom placeholders that need special processing
        # These must happen before format() since they're custom placeholders
        processed_pattern = pattern

        # Replace {slug(title)}
        if "{slug(title)}" in processed_pattern:
            slugified_title = slug(raw_title)
            processed_pattern = processed_pattern.replace(
                "{slug(title)}", slugified_title
            )

        # Replace {pretty(title)}
        if "{pretty(title)}" in processed_pattern:
            prettified_title = pretty(raw_title)
            processed_pattern = processed_pattern.replace(
                "{pretty(title)}", prettified_title
            )

        # Replace {slug(channel)}
        if "{slug(channel)}" in processed_pattern:
            slugified_channel = slug(raw_channel) if raw_channel else ""
            processed_pattern = processed_pattern.replace(
                "{slug(channel)}", slugified_channel
            )

        # Replace {pretty(channel)}
        if "{pretty(channel)}" in processed_pattern:
            prettified_channel = pretty(raw_channel) if raw_channel else ""
            processed_pattern = processed_pattern.replace(
                "{pretty(channel)}", prettified_channel
            )

        # Replace {idx} with smart zero-padded index
        if "{idx}" in processed_pattern:
            idx_str = idx(safe_i, safe_total)
            processed_pattern = processed_pattern.replace("{idx}", idx_str)

        # Step 2: Apply Python's format with the remaining placeholders
        result = processed_pattern.format(
            i=safe_i,
            title=safe_title,
            id=safe_id,
            ext=safe_ext,
            channel=safe_channel,
        )

    except (KeyError, ValueError, IndexError):
        # Pattern is malformed, use safe fallback
        # Fallback pattern: "{idx} - {pretty(title)}.{ext}"
        return fallback

    # The pattern itself is typed by the operator, or by anyone who can reach
    # the page, which has no login of its own: whatever it produced has to stay
    # inside the playlist folder.
    if not is_contained_relative_path(result):
        return fallback

    return result


# Default pattern for playlist video titles
DEFAULT_PLAYLIST_TITLE_PATTERN = "{idx} - {pretty(title)}.{ext}"
