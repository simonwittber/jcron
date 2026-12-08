"""Finds out whether a newer jcron release exists on GitHub."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from importlib.metadata import version

import yaml

from . import config, paths
from .timeparse import fmt, now, to_local

LATEST_URL = "https://api.github.com/repos/simonwittber/jcron/releases/latest"
INSTALL_URL = "git+https://github.com/simonwittber/jcron"
CHECK_EVERY = timedelta(days=1)


def installed() -> str:
    return version("jcron")


def parse(text: str) -> tuple[int, ...]:
    """A version like v0.10.0 as numbers, so 0.10.0 is newer than 0.9.0."""
    return tuple(int(n) for n in re.findall(r"\d+", text))


def fetch_latest() -> str | None:
    """The tag of the newest GitHub release, or None when GitHub cannot be reached."""
    request = urllib.request.Request(LATEST_URL, headers={"User-Agent": "jcron-update-check", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.load(response)["tag_name"]
    except (OSError, urllib.error.URLError, ValueError, KeyError, TypeError):
        return None


def _file():
    return paths.home() / "update-check.yaml"


def _load() -> dict:
    try:
        data = yaml.safe_load(_file().read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(data: dict) -> None:
    paths.ensure()
    _file().write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def latest(at: datetime | None = None, force: bool = False) -> str | None:
    """The newest release tag. Checked at most once a day unless forced.
    When GitHub cannot be reached, the attempt still counts, so an offline machine is not retried every session."""
    at = at or now()
    data = _load()
    try:
        checked = to_local(datetime.fromisoformat(str(data["checked"])))
    except (KeyError, ValueError):
        checked = None
    if not force and checked is not None and at - checked < CHECK_EVERY:
        return data.get("latest")
    tag = fetch_latest()
    data["checked"] = fmt(at)
    if tag is not None:
        data["latest"] = tag
    _save(data)
    return tag if force else data.get("latest")


def newer(at: datetime | None = None, force: bool = False) -> str | None:
    """The tag of a release newer than the installed version, if there is one."""
    tag = latest(at, force)
    return tag if tag and parse(tag) > parse(installed()) else None


def announce(at: datetime | None = None) -> str | None:
    """The newer release tag, once a day, for the hook to mention. None when up to date, off, or already told today."""
    at = at or now()
    if not config.check_updates():
        return None
    tag = newer(at)
    if tag is None:
        return None
    data = _load()
    today = at.date().isoformat()
    if data.get("told") == today:
        return None
    data["told"] = today
    _save(data)
    return tag
