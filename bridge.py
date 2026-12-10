"""Python side of components/briefly_bridge: session cookie + floating sticky note.

One hidden component instance is rendered on every page run (see app.main). Its return value carries
events from the browser: sticky-note saves / close, and (on old Streamlit versions) the cookie value.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import streamlit as st
import streamlit.components.v1 as components

COOKIE_NAME = "briefly_session"
_component = components.declare_component(
    "briefly_bridge", path=str(Path(__file__).parent / "components" / "briefly_bridge")
)


def read_session_cookie() -> Optional[str]:
    """Token from the 'stay signed in' cookie, read from the request headers (Streamlit >= 1.42)."""
    try:
        val = st.context.cookies.get(COOKIE_NAME)  # type: ignore[attr-defined]
    except Exception:
        return None
    return val or None


def cookie_supported_server_side() -> bool:
    try:
        st.context.cookies  # type: ignore[attr-defined]  # noqa: B018
        return True
    except Exception:
        return False


def cookie_set(token: str, expires_at: datetime) -> dict:
    exp = expires_at.astimezone(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
    return {"op": "set", "name": COOKIE_NAME, "value": token, "expires": exp}


def cookie_clear() -> dict:
    return {"op": "clear", "name": COOKIE_NAME}


def cookie_read() -> dict:
    return {"op": "read", "name": COOKIE_NAME}


def render(*, cookie: Optional[dict] = None, sticky: Optional[dict] = None) -> Any:
    """Render the hidden bridge (inside a zero-height container) and return the latest browser event."""
    with st.container(key="bridge_host"):
        return _component(cookie=cookie, sticky=sticky, key="briefly_bridge", default=None)
