"""Text shown to people and LLMs."""

from __future__ import annotations

from datetime import datetime

from .model import Job
from .store import blockers, is_abandoned, is_finished, is_shared, stuck_by, todo_state, where
from .timeparse import human


def state(job: Job, at: datetime) -> str:
    folder = where(job)
    if is_finished(job):
        return job.status
    if folder == "claimed":
        return "abandoned" if is_abandoned(job, at) else "claimed"
    if job.kind == "todo":
        return todo_state(job, at)
    if blockers(job):
        return "blocked"
    if job.due is not None and job.due <= at:
        return "check due" if job.kind == "check" and job.condition_met is None else "due"
    return "waiting"


def reason(job: Job, at: datetime) -> str:
    """One phrase saying what a due job needs."""
    if where(job) == "claimed":
        return f"claimed by {job.claimed_by}, which looks abandoned"
    if job.kind == "approval":
        return "needs the user's approval: ask them, then call approve or reject"
    if job.kind == "check" and job.condition_met is None:
        return f"test the condition: {job.condition}"
    if job.kind == "check":
        return "condition met, do the action in the notes"
    return f"due {human(job.due, at)}" if job.due else "due"


def place(job: Job) -> str:
    if is_shared(job):
        text = "shared in this repo"
    else:
        text = f"folder: {job.folder}" if job.folder else "global"
    return f"{text}, branch: {job.branch}" if job.branch else text


def _when(job: Job, at: datetime) -> str:
    if is_finished(job) and job.finished:
        return human(job.finished, at)
    if job.kind == "todo" and job.expires:
        return f"expires {human(job.expires, at)}"
    return human(job.due, at) if job.due else "-"


def line(job: Job, at: datetime) -> str:
    when = _when(job, at)
    text = f"{job.id}  [{state(job, at)}] {job.kind}  {when}  {job.title}"
    waiting = [] if is_finished(job) else blockers(job)
    return f"{text}  (waiting for: {', '.join(waiting)})" if waiting else text


def table(jobs: list[Job], at: datetime) -> str:
    return "\n".join(line(j, at) for j in jobs) if jobs else "No jobs."


def full(job: Job, at: datetime) -> str:
    return f"# {job.id} [{state(job, at)}] {job.path}\n{job.to_yaml()}"


def due_report(jobs: list[Job], at: datetime) -> str:
    if not jobs:
        return "No jobs need attention."
    lines = [f"jcron: {len(jobs)} job(s) need attention. Tell the user what is due and ask before claiming any job. Mention each job once; do not list them again later in the session."]
    for job in jobs:
        lines.append(f"- {job.id} [{job.kind}] {job.title} ({place(job)}): {reason(job, at)}")
    return "\n".join(lines)


def stuck_report(jobs: list[Job]) -> str:
    """Jobs waiting for a job that was cancelled, expired or is missing."""
    if not jobs:
        return ""
    lines = [
        f"jcron: {len(jobs)} job(s) wait for a job that will never finish. "
        "Tell the user, and ask whether to cancel them or change what they wait for (edit after)."
    ]
    lines += [f"- {job.id} {job.title}: waiting for {', '.join(stuck_by(job))}" for job in jobs]
    return "\n".join(lines)


def finished_report(jobs: list[Job]) -> str:
    """Shared jobs that are finished: their files stay in the repo until the user deletes them."""
    if not jobs:
        return ""
    lines = [
        f"jcron: {len(jobs)} finished shared job file(s) in this repo's .jcron/ folder. "
        "Tell the user. Once they have committed the finished state and say so, delete the file. Never commit anything yourself."
    ]
    lines += [f"- {job.id} [{job.status}] {job.title}: {job.path}" for job in jobs]
    return "\n".join(lines)


def warning_report(warnings: list[str]) -> str:
    """Things jcron could not find out, which may hide shared jobs from the user."""
    return "\n".join(f"jcron warning: {w}." for w in warnings)


TODO_LIST_LIMIT = 3


def todo_report(todos: list[Job], at: datetime) -> str:
    """The TODOs shown at session start: all of them when there are few, otherwise only the ones near or past expiry."""
    if not todos:
        return ""
    lines = [f"jcron: {len(todos)} TODO(s) for this repo or global. Tell the user about them, and ask before claiming any."]
    rest = []
    for job in todos:
        state = todo_state(job, at)
        if state == "expired":
            lines.append(f"- {job.id} {job.title} ({place(job)}): expired {human(job.expires, at)}. Ask the user whether to remove it (cancel) or extend it (edit expires).")
        elif state == "expiring":
            lines.append(f"- {job.id} {job.title} ({place(job)}): expires {human(job.expires, at)}. Warn the user, and offer to extend it.")
        else:
            rest.append(job)
    if len(todos) <= TODO_LIST_LIMIT:
        # A hand-edited TODO may have lost its expiry, so it never expires.
        lines += [f"- {job.id} {job.title} ({place(job)}): " + (f"expires {human(job.expires, at)}" if job.expires else "never expires") for job in rest]
    elif rest:
        lines.append(f"- {len(rest)} more TODO(s). Ask the user whether to show them, then call `todos`.")
    return "\n".join(lines)
