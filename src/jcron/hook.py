"""The Claude Code hook that reports due jobs, and its installer."""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

from . import announced, paths, stale, store, updates
from .display import due_report, finished_report, stuck_report, todo_report, warning_report
from .model import Job
from .timeparse import fmt, now

HOOK_EVENTS = ("SessionStart", "UserPromptSubmit")
SEEN_MAX_AGE_SECONDS = 7 * 86400


def _seen_key(job: Job) -> str:
    # Include the due time, so the next run of a repeat job or the next check gets reported again.
    return f"{job.id}@{fmt(job.due) if job.due else '-'}"


def _prune_seen() -> None:
    cutoff = time.time() - SEEN_MAX_AGE_SECONDS
    for path in paths.seen_dir().glob("*.txt"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            pass


def _parse_event(stdin_text: str) -> dict:
    try:
        event = json.loads(stdin_text) if stdin_text.strip() else {}
    except ValueError:
        event = {}
    return event if isinstance(event, dict) else {}


def run(stdin_text: str, at: datetime | None = None) -> str:
    """Return the text to add to the session, or an empty string when nothing new is due."""
    at = at or now()
    jobs, todos, stale_found, finished, notices = _gather(_parse_event(stdin_text), at)
    return _text(jobs, todos, stale_found, finished, notices, at)


def respond(stdin_text: str, at: datetime | None = None) -> str:
    """Return the hook's JSON output: the full report for the model, plus a one-line summary shown to the user.
    Returns an empty string when nothing new is due."""
    at = at or now()
    event = _parse_event(stdin_text)
    jobs, todos, stale_found, finished, notices = _gather(event, at)
    if not jobs and not todos and not stale_found and not finished and not notices:
        return ""
    counts = []
    if jobs:
        counts.append(f"{len(jobs)} job(s) due")
    if todos:
        counts.append(f"{len(todos)} TODO(s) for this repo")
    if stale_found:
        counts.append(f"weekly cleanup, {len(stale_found)} stale job(s) to review")
    if finished:
        counts.append(f"{len(finished)} finished shared job file(s) to delete")
    if notices:
        counts.append(f"{len(notices)} notice(s)")
    return json.dumps({
        "systemMessage": f"jcron: {', '.join(counts)}.",
        "hookSpecificOutput": {
            "hookEventName": event.get("hook_event_name") or "UserPromptSubmit",
            "additionalContext": _text(jobs, todos, stale_found, finished, notices, at),
        },
    })


def _text(jobs: list[Job], todos: list[Job], stale_found: list, finished: list[Job], notices: list[str], at: datetime) -> str:
    reports = [due_report(jobs, at)] if jobs else []
    if todos:
        reports.append(todo_report(todos, at))
    if stale_found:
        reports.append(stale.report(stale_found))
    if finished:
        reports.append(finished_report(finished))
    if notices:
        reports.append("\n".join(notices))
    return "\n\n".join(reports)


def _gather(event: dict, at: datetime) -> tuple[list[Job], list[Job], list, list[Job], list[str]]:
    """The due jobs for this repo that have not been announced today and this session has not been told about yet.
    At session start only, also the TODOs to list, finished shared jobs to delete and, once a week, the stale jobs from every folder.
    The last item holds notices: warnings about shared jobs that may be hidden, and a newer jcron release (once a day)."""
    here = store.Here(event.get("cwd") or os.getcwd())
    start = event.get("hook_event_name") == "SessionStart"
    due = store.due_jobs(at, here)
    todos, finished = (store.todos(here, at), store.finished_shared(here)) if start else ([], [])
    jobs, todos, finished = announced.fresh(due, todos, finished, at=at)
    session = event.get("session_id")
    if session:
        seen_path = paths.seen_dir() / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', str(session))}.txt"
        seen = set(seen_path.read_text(encoding="utf-8").split()) if seen_path.exists() else set()
        # A session start (including resume and compaction) may have lost earlier reports, so repeat them all.
        if event.get("hook_event_name") != "SessionStart":
            jobs = [j for j in jobs if _seen_key(j) not in seen]
        new_keys = [_seen_key(j) for j in jobs if _seen_key(j) not in seen]
        if new_keys:
            with seen_path.open("a", encoding="utf-8") as f:
                f.write("".join(k + "\n" for k in new_keys))
        _prune_seen()
    # TODOs, warnings and the stale report are listed at session start only, so they do not nag on every prompt.
    if not start:
        return jobs, [], [], [], []
    notices = _notices(here.audience.warnings, updates.announce(at))
    stuck = stuck_report(store.stuck_jobs(here))
    return jobs, todos, stale.weekly(at), finished, notices + [stuck] if stuck else notices


def _notices(warnings: list[str], new_release: str | None) -> list[str]:
    notices = [warning_report([w]) for w in warnings]
    if new_release:
        notices.append(
            f"jcron: version {new_release} is available (installed {updates.installed()}). "
            "Tell the user, and suggest they run `jcron update` in a terminal. Do not run it yourself, because it stops this session's jcron tools."
        )
    return notices


def install(settings_path: Path, command: str, confirm) -> str:
    """Add the hook to a Claude Code settings file, after showing the change and asking."""
    settings = json.loads(settings_path.read_text(encoding="utf-8")) if settings_path.exists() else {}
    hooks = settings.setdefault("hooks", {})
    added = []
    for event in HOOK_EVENTS:
        groups = hooks.setdefault(event, [])
        present = any(h.get("command") == command for g in groups for h in g.get("hooks", []))
        if not present:
            groups.append({"hooks": [{"type": "command", "command": command}]})
            added.append(event)
    if not added:
        return f"The hook is already installed in {settings_path}."
    preview = json.dumps({e: hooks[e] for e in added}, indent=2)
    if not confirm(f"Add to {settings_path} under \"hooks\":\n{preview}\n"):
        return "Nothing changed."
    if settings_path.exists():
        backup = settings_path.with_suffix(settings_path.suffix + ".bak")
        backup.write_text(settings_path.read_text(encoding="utf-8"), encoding="utf-8")
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    return f"Installed the hook for {', '.join(added)} in {settings_path}."
