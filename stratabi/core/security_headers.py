"""Who may put StrataBI in a frame (clickjacking protection).

Developer Edition default: no restriction. The app is served on your own machine (127.0.0.1 by
default), and editor preview panes - VS Code's Simple Browser, for one - show a local page inside
a frame, which a same-origin-only policy would block.

Set ``STRATABI_FRAME_ANCESTORS`` to a CSP source list to restrict it - ``'self'`` (only StrataBI's
own origin; do this if you serve on ``--host 0.0.0.0``), ``'self' https://portal.example.com``, or
``'none'`` to forbid framing altogether. ``*`` is the default: no header.
"""

from __future__ import annotations

import os
import re

DEFAULT = "*"
_SOURCES = re.compile(r"^[A-Za-z0-9'*:/.\-\[\] ]{1,512}$")   # a CSP source list, and nothing that could split a header


def frame_ancestors() -> str:
    """The source list for the ``frame-ancestors`` directive. An unusable setting means the default."""
    raw = " ".join((os.getenv("STRATABI_FRAME_ANCESTORS") or "").split())
    return raw if raw and _SOURCES.match(raw) else DEFAULT


def apply_frame_policy(headers) -> None:
    """Add the framing policy to a response's headers (a mapping), without replacing a policy the
    response already carries."""
    sources = frame_ancestors()
    if sources == "*":
        return
    directive = f"frame-ancestors {sources}"
    existing = headers.get("Content-Security-Policy")
    if not existing:
        headers["Content-Security-Policy"] = directive
    elif "frame-ancestors" not in existing:
        headers["Content-Security-Policy"] = f"{existing.rstrip().rstrip(';')}; {directive}"
    # For browsers that predate frame-ancestors. X-Frame-Options can only say "same origin" or
    # "nobody", so it is sent only when the policy is exactly one of those.
    legacy = {"'self'": "SAMEORIGIN", "'none'": "DENY"}.get(sources)
    if legacy and not headers.get("X-Frame-Options"):
        headers["X-Frame-Options"] = legacy
