"""Minimal sd_notify client (systemd's liveness/watchdog protocol) - no
external dependency, just the documented AF_UNIX datagram protocol systemd
listens on at $NOTIFY_SOCKET. A no-op everywhere else (local dev, Windows,
tests, any environment without systemd), so this is always safe to call.

Exists to close a real gap found on 2026-08-12: a background asyncio task
hung (root cause never fully pinned down) and froze the entire event loop -
every strategy loop, market data refresh, and HTTP request - for ~11 hours
covering the full trading session, while systemd still saw the process as
"active" (it never crashed, so Restart=always never triggered). A systemd
watchdog (WatchdogSec= in the unit + Type=notify) closes exactly this gap:
watchdog_ping_loop() is just another task on the same event loop, so if the
loop freezes, the pings stop, and systemd force-restarts the service on its
own within WatchdogSec instead of it silently sitting dead all day.
"""
import asyncio
import logging
import os
import socket

logger = logging.getLogger(__name__)

WATCHDOG_PING_INTERVAL_SECONDS = 60  # must stay well under half the unit's WatchdogSec


def _send(message: bytes) -> None:
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return  # not running under systemd (local dev, tests, etc.) - no-op
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(message, addr)
    except (OSError, AttributeError):
        # AttributeError: platforms without AF_UNIX (e.g. older Windows) -
        # NOTIFY_SOCKET wouldn't be set there anyway, but stay defensive.
        logger.exception("sd_notify: failed to send %r", message)


def ready() -> None:
    _send(b"READY=1")


async def watchdog_ping_loop() -> None:
    while True:
        _send(b"WATCHDOG=1")
        await asyncio.sleep(WATCHDOG_PING_INTERVAL_SECONDS)
