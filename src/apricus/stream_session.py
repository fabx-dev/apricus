# SPDX-License-Identifier: GPL-3.0-or-later
"""Prepare one stable stream before making it visible; never upscale/reselect mid-play."""

import json
import logging
import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from apricus.commons import DBUS_NAME_SERVER
from apricus.stream_cache import video_id
from apricus.yt_utils import get_best_audio, get_formats, select_stream_video

logger = logging.getLogger(__name__)


def cache_request(request):
    from apricus.server import get_instance

    server = None
    for _attempt in range(20):
        server = get_instance(DBUS_NAME_SERVER)
        if server is not None:
            break
        time.sleep(0.05)
    if server is None:
        raise RuntimeError("Apricus cache service unavailable")
    reply = server.stream_cache(json.dumps(request))
    if not isinstance(reply, str) or len(reply) > 16384:
        raise ValueError("Invalid cache response")
    value = json.loads(reply)
    if not isinstance(value, dict):
        raise ValueError("Invalid cache response")
    return value


def cached_stream(source, target, quality, *, rpc=None):
    if video_id(source) is None:
        return None
    rpc = rpc or cache_request
    value = rpc({"op": "lookup", "source": source, "target": target, "quality": quality})
    return value if value.get("uri") else None


def wait_local(uri, timeout):
    parts = urlsplit(uri)
    if parts.scheme == "file":
        if parts.netloc or not Path(unquote(parts.path)).is_file():
            raise ValueError("Invalid cached media")
        return
    if parts.scheme != "http" or parts.hostname != "127.0.0.1" or parts.username or parts.password:
        raise ValueError("Invalid local stream")
    # Never pass a loopback media request to an inherited HTTP proxy.
    opener = build_opener(ProxyHandler({}))
    with opener.open(Request(uri, method="HEAD"), timeout=timeout) as response:
        if response.status != 200:
            raise RuntimeError("Media buffer unavailable")


def describe_failure(error):
    """Exception class chain only: messages can carry signed media URLs."""
    names = []
    while error is not None and len(names) < 4:
        names.append(type(error).__name__)
        error = error.__cause__ or error.__context__
    return " <- ".join(names)


def _is_hls(fmt):
    return str(fmt.get("protocol") or "").startswith("m3u8")


def resolve_stream(source, target, quality="auto", *, rpc=None, use_session=True):
    """Cache-first startup; one upstream transfer feeds both player and disk."""
    rpc = rpc or cache_request
    deadline = time.monotonic() + 12
    youtube = video_id(source) is not None
    last_error = None
    if youtube:
        # A prepared session or cache entry can be stale (its local job finished,
        # expired or failed and now answers 403/404/503): never let that abort
        # startup, resolve the stream again instead.
        try:
            if use_session:
                prepared = rpc({"op": "session", "source": source}).get("result")
                if isinstance(prepared, list) and len(prepared) == 5:
                    if prepared[4] not in {"live", "streaming"}:
                        wait_local(prepared[0], 5)
                    return tuple(prepared)
            cached = cached_stream(source, target, quality, rpc=rpc)
            if cached:
                wait_local(cached["uri"], 1)
                return cached["uri"], cached["width"], cached["height"], cached["uri"], "cached"
        except Exception as error:
            last_error = error
            logger.info(
                "[Stream] Stale prepared stream (%s); resolving again", describe_failure(error)
            )
    wanted = None if quality == "best" else int(quality) if quality in ("720", "1080") else target
    formats = get_formats(source, target_height=wanted)
    remaining_formats = list(formats)
    direct = None
    for _attempt in range(2):
        if not remaining_formats:
            break
        video, width, height = select_stream_video(remaining_formats, target, quality)
        selected = next((f for f in remaining_formats if f.get("url") == video), {})
        if selected.get("acodec") not in (None, "none"):
            audio = video
        else:
            try:
                audio = get_best_audio(remaining_formats)
            except ValueError:
                audio = video
        live = selected.get("_apricus_live", False)
        if not youtube or live:
            return video, width, height, audio, "live" if live else "streaming"
        if not width or not height:
            raise ValueError("Video resolution is not available")
        audio_format = next((f for f in remaining_formats if f.get("url") == audio), {})
        if direct is None:
            direct = (video, width, height, audio)
        try:
            prepared = rpc(
                {
                    "op": "prepare",
                    "source": source,
                    "video": video,
                    "audio": audio,
                    "width": width,
                    "height": height,
                    "quality": quality,
                    "retry": _attempt > 0,
                    "hls": _is_hls(selected) or _is_hls(audio_format),
                    "video_headers": selected.get("http_headers", {}),
                    "audio_headers": audio_format.get("http_headers", {}),
                }
            )
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not prepared.get("uri"):
                raise RuntimeError("Video preparation timed out")
            wait_local(prepared["uri"], min(5, remaining))
            uri = prepared["uri"]
            return uri, width, height, uri, "cached" if prepared.get("cached") else "saving"
        except Exception as error:
            last_error = error
            failed = {video}
            if _is_hls(selected):
                # A failed HLS copy (e.g. ffmpeg 6.1 cannot remux it) will fail for
                # every HLS rendition: move on to a different delivery method.
                failed |= {f.get("url") for f in remaining_formats if _is_hls(f)}
            remaining_formats = [f for f in remaining_formats if f.get("url") not in failed]
            if time.monotonic() >= deadline or not remaining_formats:
                break
    if direct is not None:
        # Nothing could be verified or cached: play the upstream stream directly
        # instead of leaving the previous wallpaper on screen.
        logger.warning("[Stream] Cache preparation failed; playing the upstream stream directly")
        return direct[0], direct[1], direct[2], direct[3], "streaming"
    raise RuntimeError("No verified video input was available before startup") from last_error


def activate_sources(sources):
    """Tell the server which sources are in use, without ever blocking the caller.

    The player calls this from its main loop while the server may be calling
    the player synchronously (for example reading playback_state). A blocking
    D-Bus round trip here would make both sides wait on each other until the
    bus timeout, freezing the server. The notification is informational only,
    so it is sent from a short-lived daemon thread.
    """
    request = {"op": "active", "sources": list(sources)}

    def send():
        try:
            cache_request(request)
        except Exception:
            pass

    threading.Thread(target=send, daemon=True, name="stream-activate").start()
