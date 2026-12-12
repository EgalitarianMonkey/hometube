"""Guards on how many times ``build_url_info()`` fetches the same URL, and on
which fetch's result it keeps.

Same family as the translation fallback, the Makefile's catch-all and the
documentation's dead fragments: *a thing that silently does the wrong thing
instead of failing.* Here the wrong thing was a duplicate request.

``build_url_info()`` grew a client-fallback loop in #57, grafted on top of the
single-shot fetch that was already there. The loop tries each YouTube client,
parses the first output that parses, and breaks — but the original fetch was
left *outside* the ``if`` that was supposed to guard it, so it ran on every
call. Two consequences, neither of which ever raised:

* **Every URL analysis hit YouTube twice** — one of them for nothing, on the
  critical path of every single download, for a product whose most reported
  failure is being taken for a bot.
* **A successful analysis could be thrown away.** The duplicate's ``result``
  overwrote the loop's, and the error handling below it read that one, so a
  transient block on the second request returned the bot-detection help page
  for an analysis that had already succeeded. The log said
  ``✅ URL analysis succeeded with default client`` three lines above the error.

The predicate the fix turns on is ``info is None``, not ``result.returncode``:
the loop sets ``info`` only for a client whose output *parsed*, which is the
only thing that makes a second fetch unnecessary. A client that exits 0 and
returns garbage must still fall through, and
``test_a_client_whose_output_does_not_parse_still_falls_through`` is what keeps
the two apart.

The tests below count invocations rather than inspecting the code, so they also
hold for a future rewrite of the function. Counting is what the existing suite
could not do: ``test_url_info_saves_successful_client`` mocks ``subprocess.run``
with a constant and never looks at the call count, and
``test_url_info_tries_multiple_clients`` asserts ``>= 2`` — which the duplicate
satisfied on its own.
"""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from app.config import YOUTUBE_CLIENT_FALLBACKS
from app.url_utils import build_url_info

PREMIUM_VIDEO = {
    "_type": "video",
    "id": "test123",
    "title": "Premium",
    "duration": 120,
    "formats": [{"vcodec": "av01.0.05M.08", "format_id": "401"}],
}

H264_ONLY_VIDEO = {
    "_type": "video",
    "id": "test123",
    "title": "h264 only",
    "duration": 120,
    "formats": [{"vcodec": "avc1.640028", "format_id": "137"}],
}

URL = "https://youtube.com/watch?v=test123"


def ok(payload):
    result = MagicMock()
    result.returncode = 0
    result.stdout = json.dumps(payload)
    result.stderr = ""
    return result


def failed(stderr):
    result = MagicMock()
    result.returncode = 1
    result.stdout = ""
    result.stderr = stderr
    return result


def recorder(responses):
    """Return (calls, side_effect) where `responses` maps call index → result.

    `responses` may be a callable taking (index, cmd), or a list consumed in
    order with its last entry repeated for any further call.
    """
    calls = []

    def side_effect(*args, **kwargs):
        cmd = list(args[0])
        calls.append(cmd)
        if callable(responses):
            return responses(len(calls), cmd)
        index = min(len(calls), len(responses)) - 1
        return responses[index]

    return calls, side_effect


def analyse(tmp_path, side_effect, clients=YOUTUBE_CLIENT_FALLBACKS):
    with patch("subprocess.run", side_effect=side_effect):
        return build_url_info(
            clean_url=URL,
            json_output_path=Path(tmp_path) / "url_info.json",
            cookies_params=[],
            youtube_clients=clients,
        )


def test_a_client_that_succeeds_is_not_fetched_again(tmp_path):
    """One analysis, one request. The duplicate was free of charge to nobody:
    it doubled this product's exposure to YouTube's bot detection."""
    calls, side_effect = recorder([ok(PREMIUM_VIDEO)])

    info = analyse(tmp_path, side_effect)

    assert len(calls) == 1, (
        "the first client succeeded and yt-dlp was still invoked "
        f"{len(calls)} times:\n" + "\n".join(" ".join(call) for call in calls)
    )
    assert info["title"] == "Premium"
    assert info["_hometube_successful_client"] == "default"


def test_an_analysis_that_succeeded_survives_a_block_on_a_later_request(tmp_path):
    """The user-visible half of the defect: the analysis worked, and the reader
    was shown the bot-detection help page anyway."""

    def responses(index, cmd):
        return (
            ok(PREMIUM_VIDEO)
            if index == 1
            else failed("ERROR: Sign in to confirm you're not a bot")
        )

    calls, side_effect = recorder(responses)

    info = analyse(tmp_path, side_effect)

    assert "error" not in info, (
        "an analysis that succeeded on the first request was reported as an "
        f"error after {len(calls)} requests: {str(info.get('error'))[:120]}"
    )
    assert info["title"] == "Premium"


def test_the_fallback_fetch_still_runs_when_every_client_fails(tmp_path):
    """The branch the fix narrows must still fire for the case it was written
    for — otherwise the fix trades one silent failure for another."""
    calls, side_effect = recorder([failed("Connection error")])

    info = analyse(tmp_path, side_effect)

    assert len(calls) > len(YOUTUBE_CLIENT_FALLBACKS), (
        "every client failed and no fallback fetch followed: "
        f"{len(calls)} calls for {len(YOUTUBE_CLIENT_FALLBACKS)} clients"
    )
    # The fallback carries no client args — that is how it is told apart from
    # the loop's attempts.
    fallback = calls[len(YOUTUBE_CLIENT_FALLBACKS)]
    assert not any("player_client" in arg for arg in fallback), fallback
    assert "error" in info


def test_a_client_whose_output_does_not_parse_still_falls_through(tmp_path):
    """`returncode == 0` is not success here: the loop keeps a client only if
    its JSON parsed. A fix keyed on the exit code would stop fetching after a
    client that answered garbage."""
    garbage = MagicMock()
    garbage.returncode = 0
    garbage.stdout = "not json at all"
    garbage.stderr = ""

    calls, side_effect = recorder([garbage])

    analyse(tmp_path, side_effect)

    assert len(calls) > len(YOUTUBE_CLIENT_FALLBACKS), (
        "a client exited 0 with unparseable output and was treated as a "
        f"success: {len(calls)} calls"
    )


def test_a_client_whose_output_does_not_parse_is_not_recorded_as_the_one_that_worked(
    tmp_path,
):
    """The other half of the same promise. `successful_client` is assigned
    *after* the parse for a reason: a client that answered garbage must not be
    the one the download then prefers.

    The expected value is the function's own initial sentinel, and here it says
    what it means rather than by accident — `default` is the client that carries
    no `--extractor-args` at all, which is exactly what the fallback fetch runs.
    """
    garbage = MagicMock()
    garbage.returncode = 0
    garbage.stdout = "not json at all"
    garbage.stderr = ""

    def responses(index, cmd):
        return ok(PREMIUM_VIDEO) if index > len(YOUTUBE_CLIENT_FALLBACKS) else garbage

    _, side_effect = recorder(responses)

    info = analyse(tmp_path, side_effect)

    assert info["_hometube_successful_client"] == "default", (
        "the client recorded for the download is one whose output never "
        f"parsed: {info['_hometube_successful_client']}"
    )


def test_an_empty_client_list_still_fetches_once(tmp_path):
    """Nothing in the loop runs, so `info` is None and the fallback is the only
    fetch. This is also the shape that would raise `UnboundLocalError` if the
    fallback's command were built outside the branch that runs it."""
    calls, side_effect = recorder([ok(PREMIUM_VIDEO)])

    info = analyse(tmp_path, side_effect, clients=[])

    assert len(calls) == 1, calls
    assert info["title"] == "Premium"


def test_the_kept_result_is_the_one_whose_client_is_recorded(tmp_path):
    """`_hometube_successful_client` is read back later to pick the client for
    the download itself, so it has to name the client whose payload was kept —
    not whichever request happened to answer last."""

    def responses(index, cmd):
        if any("player_client=ios" in str(arg) for arg in cmd):
            return ok({**PREMIUM_VIDEO, "title": "from ios"})
        return failed("Connection error")

    calls, side_effect = recorder(responses)

    info = analyse(tmp_path, side_effect)

    assert info["_hometube_successful_client"] == "ios"
    assert info["title"] == "from ios"
    assert len(calls) == 2, (
        "default failed and ios succeeded, so there should be exactly two "
        "requests:\n" + "\n".join(" ".join(call) for call in calls)
    )


def test_the_premium_format_retry_still_fires_after_a_successful_client(tmp_path):
    """The one legitimate reason to fetch the same URL more than once is the
    integrity retry: a client that answers with h264 only is retried for AV1 or
    VP9. Narrowing the fallback must not have disabled it."""
    calls, side_effect = recorder([ok(H264_ONLY_VIDEO)])

    info = analyse(tmp_path, side_effect)

    assert len(calls) == 3, (
        "a h264-only answer should be followed by the two integrity retries, "
        f"got {len(calls)} requests in total"
    )
    assert info["title"] == "h264 only"
    # The retries are the enhanced form, not a bare repeat of the client call.
    assert "--no-cache-dir" in calls[1]
