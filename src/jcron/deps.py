"""Dependencies between jobs, and the limits on jobs that runs create."""

from __future__ import annotations

from typing import Callable

# Upstream states that never turn into "done" on their own, so the user has to decide.
STUCK = ("cancelled", "expired", None)


def _label(upstream: str, status: str | None) -> str:
    return f"{upstream} ({status or 'missing'})"


def blockers(after: list[str], status_of: Callable[[str], str | None]) -> list[str]:
    """The jobs in `after` that are not done yet, each with its state."""
    return [_label(u, s) for u in after if (s := status_of(u)) != "done"]


def stuck(after: list[str], status_of: Callable[[str], str | None]) -> list[str]:
    """The jobs in `after` that were cancelled, expired or are gone."""
    return [_label(u, s) for u in after if (s := status_of(u)) in STUCK]


def would_loop(job_id: str, after: list[str], after_of: Callable[[str], list[str]]) -> bool:
    """True when following the `after` links from `after` leads back to job_id."""
    seen: set[str] = set()
    todo = list(after)
    while todo:
        current = todo.pop()
        if current == job_id:
            return True
        if current not in seen:
            seen.add(current)
            todo.extend(after_of(current))
    return False


def child_depth(parent_depth: int, existing_children: int, max_depth: int, max_new: int) -> int:
    """The depth of a new job made by a run, or an error when a chain limit is reached."""
    if parent_depth + 1 > max_depth:
        raise ValueError(f"chains of jobs made by runs can be at most {max_depth} deep")
    if existing_children >= max_new:
        raise ValueError(f"a run can make at most {max_new} new jobs")
    return parent_depth + 1
