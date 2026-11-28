"""HA-free helpers for the sniffed NIO status request.

The server's ``sign`` covers the *entire* status query string — the field list
(set **and** order), ``app_ver``, ``device_id``, ``timestamp`` and so on. Every
one of those drifts as the NIO app updates (6.6.0 added ``field=key`` and
reordered fields; ``app_ver`` differs per user). So the only robust approach is
to capture one real status request and **replay its query byte-for-byte** — no
reconstruction from individual fields. This module parses a pasted capture into
``(vehicle_id, query, base)`` and rebuilds the legacy v1 query for migration.
``base`` (the request's ``scheme://host/path``) is what lets one code path serve
every region: the client targets whatever host the user actually captured
(CN ``icar.nio.com``, EU ``tsp.eu.nio.com``, …) instead of a hardcoded one.

Kept import-light (only ``const``) so the config flow, the ``__init__``
migration and the HA-free tests can all share it.
"""

from __future__ import annotations

import re

try:  # package context (inside Home Assistant)
    from . import const
except ImportError:  # pragma: no cover - HA-free test imports it top-level
    import const  # type: ignore[no-redefine]

# vehicle_id sits in the path, across regions:
#   CN  /api/2/rvs/vehicle/<id>/status
#   EU  /api/1/vehicle/<id>/status
_VEHICLE_ID_RE = re.compile(r"/vehicle/([^/?#]+)/status")
# The request's base: scheme://host/.../status (no query). Captures the host so
# the client hits the user's own region, not a hardcoded one.
_BASE_RE = re.compile(r"https?://[^\s?#]*/vehicle/[^/?#]+/status")
_APP_VER_RE = re.compile(r"(?:^|&)app_ver=([^&]+)")
_FIELD_RE = re.compile(r"(?:^|&)field=([^&]+)")


def parse_capture(raw: str) -> tuple[str, str, str | None]:
    """Split a pasted status request into ``(vehicle_id, query, base)``.

    Accepts a full URL or just the ``/api/.../status?...`` path+query. ``base``
    is the request's ``scheme://host/path`` (no query) when a full URL was
    pasted, else ``None`` — the caller then falls back to the CN default host.
    Pasting the whole URL is what makes a non-CN (EU/US) backend work, so the
    config flow asks for it. The query is returned verbatim — do not re-encode
    it, or the sign breaks.

    Raises ``ValueError`` if it doesn't look like a status request (no
    vehicle_id, no query, or missing the sign/timestamp the request needs).
    """
    text = (raw or "").strip().strip("\"'")
    if not text:
        raise ValueError("empty capture")

    vid_match = _VEHICLE_ID_RE.search(text)
    if not vid_match:
        raise ValueError("no /vehicle/<id>/status segment found")
    vehicle_id = vid_match.group(1)

    # Host+path if the capture is a full URL (tolerates a leading "GET " and a
    # trailing " HTTP/2" from a pasted request line). None for a path-only paste.
    base_match = _BASE_RE.search(text)
    base = base_match.group(0) if base_match else None

    if "?" not in text:
        raise ValueError("no query string (nothing after '?')")
    query = text.split("?", 1)[1]
    # A URL query never contains raw whitespace or a fragment, so cut at the
    # first of those. This tolerates pasting a whole proxy "request line"
    # (e.g. "GET https://…/status?…&sign=x HTTP/2") or a URL followed by header
    # lines — keep just the query and drop the trailing junk.
    query = re.split(r"[\s#]", query, maxsplit=1)[0].strip()

    if not query:
        raise ValueError("empty query string")
    if "sign=" not in query or "timestamp=" not in query:
        raise ValueError("query missing sign/timestamp — not a signed status request")

    return vehicle_id, query, base


def app_ver_from_query(query: str) -> str | None:
    """Pull ``app_ver`` out of a query string (for the matching User-Agent)."""
    match = _APP_VER_RE.search(query or "")
    return match.group(1) if match else None


def query_fields(query: str) -> set[str]:
    """The set of ``field=…`` sections a status query requests."""
    return set(_FIELD_RE.findall(query or ""))


def missing_critical_fields(query: str) -> list[str]:
    """Critical sections (``const.CRITICAL_FIELDS``) the capture doesn't request.

    The usual cause of sensors stuck at "unknown": the server only returns the
    sections the (sign-locked) query asks for, so a capture from a lightweight
    request can never populate door/window/hvac/fota/… Returned in
    ``CRITICAL_FIELDS`` order. A query that selects *no* ``field=`` at all is
    left alone — the server then returns its default (full) set, so flagging it
    would be a false alarm.
    """
    present = query_fields(query)
    if not present:
        return []
    return [f for f in const.CRITICAL_FIELDS if f not in present]


def reconstruct_query_v1(data: dict) -> str:
    """Rebuild the exact query string the v1 client sent, for v1→v2 migration.

    The old ``api.py`` passed an ordered param list to aiohttp:
    ``field=…`` (one per ``API_FIELDS``, in order), then app_ver, region,
    app_id, device_id, lang=zh-CN, timestamp, sign. All values are URL-safe
    (hex ids / digits / field names) so aiohttp emitted them unencoded — this
    join reproduces that byte-for-byte, and the user's still-valid sign keeps
    matching it. Do not change the order.
    """
    app_ver = data.get(const.CONF_APP_VER, const.DEFAULT_APP_VER)
    region = data.get(const.CONF_REGION, const.DEFAULT_REGION)
    parts = [f"field={f}" for f in const.API_FIELDS]
    parts += [
        f"app_ver={app_ver}",
        f"region={region}",
        f"app_id={const.API_APP_ID}",
        f"device_id={data[const.CONF_DEVICE_ID]}",
        "lang=zh-CN",
        f"timestamp={data[const.CONF_TIMESTAMP]}",
        f"sign={data[const.CONF_SIGN]}",
    ]
    return "&".join(parts)
