"""Regression: activate_sources must not block its caller.

The player called it synchronously from its main loop while the server was
reading player.playback_state, so the two processes waited on each other
until the D-Bus timeout (server unresponsive, GUI never opened).
"""

import threading
import time

from apricus import stream_session


def test_activate_sources_returns_while_the_server_call_is_blocked(monkeypatch):
    entered, release, seen = threading.Event(), threading.Event(), []

    def slow_cache_request(request):
        seen.append(request)
        entered.set()
        release.wait(5)

    monkeypatch.setattr(stream_session, "cache_request", slow_cache_request)
    started = time.monotonic()
    stream_session.activate_sources(iter(["a", "b"]))
    assert time.monotonic() - started < 1, "caller must not wait for the server"
    assert entered.wait(2), "the notification is still delivered"
    release.set()
    assert seen == [{"op": "active", "sources": ["a", "b"]}]


def test_activate_sources_swallows_server_errors(monkeypatch):
    done = threading.Event()

    def failing(_request):
        done.set()
        raise RuntimeError("Apricus cache service unavailable")

    monkeypatch.setattr(stream_session, "cache_request", failing)
    stream_session.activate_sources([])
    assert done.wait(2)
