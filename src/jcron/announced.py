"""Keeps the hook from announcing the same job more than once a day."""

from __future__ import annotations

from datetime import datetime

import yaml

from . import paths
from .model import Job
from .timeparse import now


def _file():
    return paths.home() / "announced.yaml"


def _today(at: datetime) -> str:
    return at.date().isoformat()


def _load(today: str) -> dict[str, str]:
    try:
        data = yaml.safe_load(_file().read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    if not isinstance(data, dict):
        return {}
    # Only today's entries matter, so older ones drop out on the next save.
    return {str(k): str(v) for k, v in data.items() if str(v) == today}


def fresh(*groups: list[Job], at: datetime | None = None) -> tuple[list[Job], ...]:
    """Each list without the jobs already announced today. The rest count as announced from now on.
    Saved before the caller reports, so sessions starting together do not all announce."""
    at = at or now()
    today = _today(at)
    known = _load(today)
    result = tuple([j for j in group if j.id not in known] for group in groups)
    new_ids = {j.id for group in result for j in group}
    if new_ids:
        known.update({job_id: today for job_id in new_ids})
        paths.ensure()
        _file().write_text(yaml.safe_dump(known, sort_keys=True), encoding="utf-8")
    return result
