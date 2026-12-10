"""The app's version, and a check for a newer release on GitHub.

To release a new version: change __version__ below, commit, then create a GitHub Release with the tag
v<version> (e.g. v1.1.0). Everyone's app then shows a link to it. The app never updates itself.
"""

from __future__ import annotations

import re

__version__ = "1.0.0"
REPO = "jeffrey-n4l/iPerf-Tool"
RELEASES_URL = f"https://github.com/{REPO}/releases"
_LATEST_API = f"https://api.github.com/repos/{REPO}/releases/latest"


def _parts(v: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", v)[:3])


def is_newer(candidate: str, current: str = __version__) -> bool:
    try:
        return _parts(candidate) > _parts(current)
    except ValueError:
        return False


def latest_release(timeout: float = 5.0) -> tuple[str, str] | None:
    """(version, page URL) of the newest GitHub release if it's newer than this copy, else None.

    Any problem (offline, GitHub unreachable, no releases yet) returns None: the check is only a hint.
    """
    try:
        import requests
        r = requests.get(_LATEST_API, timeout=timeout, headers={"Accept": "application/vnd.github+json"})
        if r.status_code != 200:
            return None
        data = r.json()
        tag = str(data.get("tag_name", "")).lstrip("vV")
        if tag and is_newer(tag):
            return tag, data.get("html_url") or RELEASES_URL
    except Exception:
        pass
    return None
