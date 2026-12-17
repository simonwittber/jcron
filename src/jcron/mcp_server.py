"""The jcron MCP server: the command line actions as tools, plus instructions for the LLM."""

from __future__ import annotations

import functools
import os
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import display, stale, store
from .store import JcronError
from .timeparse import now, parse_when

INSTRUCTIONS = """\
jcron stores reminders, repeating tasks, condition checks and TODOs that carry work from one session to a later one.
Jobs are YAML files in ~/.jcron/.

Where jobs belong:
- Each job belongs to a git repo: its main checkout, all its worktrees, every branch and every subfolder.
- Outside git, a job belongs to its exact folder only.
- A job also records the folder and branch it was added from. These are for information only.
- `due` and the hook list only the jobs for the repo you are in, so every job they list belongs to the current work.
- Do not mention or act on jobs from other repos, except in the weekly cleanup below.

When to look:
- At the start of a session, call `due`, passing your current working directory as `folder`.
- Skip that call when a message starting with "jcron:" has already listed what is due: that message holds what `due` would return.
- Act on each "jcron:" message directly, and use `show` to read a job's notes. Call `due` only when the user asks for the full list again.

Working on a due job:
- Never claim a job on your own. Tell the user what is due (use `show` to read the notes) and ask whether to take it on now.
- Only when the user says yes, call `claim`, so no other session takes the same job.
- A job claimed by a session named "auto-..." is being done unattended by `jcron run`. Leave it alone.
- If the user says not now, offer to `snooze` it. Otherwise leave it for another session.
- When finished, call `done` with a short note on the outcome. For a repeat job this schedules the next run.
- If you cannot finish, call `release` (or `snooze` to a later time) with a note on what you learned.

Check jobs:
- A check job has a plain-text condition, such as "PR 42 on jcron is merged".
- When one is due, test the condition with your own tools (gh, a Jira MCP, a web page, and so on).
- Then call `check` with met=true or met=false. met=false schedules the next check.
- Testing a condition needs no claim and no confirmation.
- met=true turns the job into a due task. Ask the user before claiming it and doing what its notes say, then call `done`.
- If you have no way to test the condition, tell the user rather than guessing.

TODOs:
- A message starting with "todo:" asks you to add a TODO: call `add` with kind="todo".
- Write the title and notes from the conversation, so a fresh session can act on it: what to do, why, the files and links involved.
- A TODO belongs to the current folder. Set global_todo=true only when the user's wording says it is not tied to this project.
- A TODO expires after 30 days, unless the user gives another time in `expires`.
- At session start, `due` and the hook list the TODOs for the current repo plus global ones. Pass them on to the user briefly.
- When there are more than 3, only a count is shown. Ask the user whether to show them, then call `todos`.
- Warn the user about TODOs that expire within 3 days, and offer to extend them with `edit` (expires).
- Never remove an expired TODO on your own. Ask the user, then `cancel` it with a note, or extend it with `edit`.
- Working on a TODO follows the same rules as a due job: ask before `claim`, then call `done`.

Shared jobs:
- A shared job is a YAML file in the repo's .jcron/ folder, committed with the branch, so a dev who checks out the branch gets it.
- Add one only when the user asks for a job to travel with the branch or be handled by another dev: call `add` with shared=true.
- A shared job needs an audience: `users` (emails), `paths` (patterns matched against CODEOWNERS), or both. Ask the user who it is for.
- Jobs for other people are hidden from `due`, `list` and `show`. The creator must be in the audience, or `add` fails.
- Pass on any "jcron warning" lines to the user. They mean shared jobs may be hidden (no GitHub handle set, or `gh` failed). `jcron setup` saves the handle.
- It works like any job. There is no claim for it: tell the user, then work on it once they agree.
- `done` marks the file as done and keeps it. The user commits that change, then the file is deleted in a later commit.
- Never commit anything. When `due` lists finished shared jobs, tell the user, and delete a file only after they say it is committed.

Approvals:
- An approval job holds a question for the user in its notes. It never runs on its own.
- When one is due, show the user the question (use `show`) and ask for a yes or no.
- Only after the user answers, call `approve` or `reject` with their words as the note. Never decide it yourself.
- Jobs that wait for an approval stay blocked until it is approved. A rejection leaves them blocked for the user to decide.

Jobs that wait for other jobs:
- `after` on `add` or `edit` lists ids of jobs that must be done first. A job with unfinished `after` jobs is blocked and not due.
- `done` takes an optional `output`: what the job produced. It is passed to the jobs that waited for it.
- When `due` says jobs wait for a cancelled, expired or missing job, tell the user and ask whether to cancel them or change what they wait for (`edit` after).

Unattended jobs:
- `auto` on `add` lets `jcron run` do the job without a session. Set it only when the user asks for it.
- A run may add follow-up jobs with `after` and `auto`. The jobs it makes are limited in number and depth.

Weekly cleanup:
- Once a week, the first session start (or `due` call) lists stale jobs from every repo and folder.
- A job is stale when its folder or branch is gone, it is more than 14 days overdue, or it is an expired TODO.
- Show the list to the user and ask about each job: `cancel` it, `edit` it, or keep it.
- Change nothing without the user's answer, and do not start work on these jobs here.

Scheduling new jobs:
- Add a job when the user asks to be reminded, wants something done later or on a schedule, or work has to wait for something outside the session (a review, a ticket, a build).
- Write notes that a fresh session with no memory of this conversation can act on: what to do, why, the files, links and commands involved.
- Pass `folder` as your current working directory.
- Times accept relative phrases ("in 2h", "tomorrow 9am") or ISO times, and are stored in local time.
"""

mcp = MCPServer("jcron", instructions=INSTRUCTIONS)

# Each Claude Code session starts its own MCP server process, so the process id identifies the session.
SESSION = f"mcp-{os.getpid()}"


def tool(name: str | None = None):
    """Register a tool, passing expected errors (bad id, bad time) back to the LLM as readable messages."""

    def register(func):
        @functools.wraps(func)
        def run(*args, **kwargs):
            try:
                return func(*args, **kwargs)
            except (JcronError, ValueError, OSError) as e:
                raise ToolError(str(e)) from e

        return mcp.tool(name=name)(run)

    return register


def _when(text: str | None):
    return parse_when(text) if text else None


@tool()
def add(
    kind: Literal["reminder", "repeat", "check", "todo", "approval"],
    title: str,
    notes: str = "",
    at: str | None = None,
    cron: str | None = None,
    condition: str | None = None,
    every: str | None = None,
    expires: str | None = None,
    folder: str | None = None,
    branch: str | None = None,
    global_todo: bool = False,
    shared: bool = False,
    users: list[str] | None = None,
    paths: list[str] | None = None,
    auto: bool = False,
    after: list[str] | None = None,
) -> str:
    """Schedule a job for a later session.

    kind: "reminder" (due once at `at`), "repeat" (due on the `cron` rule, e.g. "0 9 * * 1-5"),
    "check" (test the plain-text `condition` every `every`, e.g. "30m"; optional `expires`),
    "todo" (no due time; listed at session start; `expires` defaults to 30 days),
    or "approval" (notes hold a question; waits for the user to approve or reject it; never runs on its own).
    after: ids of jobs that must be done first. This job stays blocked until they are, and gets their output.
    auto: true to let `jcron run` do this job unattended. Only when the user asks for it. Not for approvals, TODOs or shared jobs.
    notes: everything a fresh session needs to act; for check jobs, what to do once the condition is met.
    at: "in 2h", "tomorrow 9am" or an ISO time. For check jobs it sets the first check (default: now + every).
    folder: your current working directory. branch: defaults to the folder's current git branch.
    global_todo: true for a TODO that is not tied to one project; it then shows in every folder.
    shared: true to save the job in the repo's .jcron/ folder, so it travels with the branch and another dev can pick it up.
    Only when the user asks for a job to be shared with the branch or other devs. The user commits the file.
    users, paths: required with shared. users are the emails of the people the job is for. paths are patterns such as "Runtime/Physics/**";
    the job is for whoever CODEOWNERS lists as owner of the matching files. Either one matching a person is enough. The creator must be in the audience.
    """
    folder, branch = store.detect_folder_branch(folder, branch)
    job = store.add(
        kind, title, at=_when(at), cron=cron, condition=condition, every=every,
        expires=_when(expires), notes=notes, folder=folder, branch=branch, global_todo=global_todo, shared=shared,
        for_users=users, owner_paths=paths, auto={} if auto else None, after=after, parent=os.environ.get("JCRON_JOB_ID"),
    )
    return f"Added: {display.line(job, now())}" + (f"\nSaved in {job.path}. The user commits it with the branch." if shared else "")


@tool(name="list")
def list_jobs(include_done: bool = False, folder: str | None = None) -> str:
    """List jobs with their state and due time. include_done adds finished, cancelled and expired jobs."""
    at = now()
    jobs = store.list_jobs(include_done=include_done, at=at)
    if folder:
        wanted = str(Path(folder).resolve()).lower()
        jobs = [j for j in jobs if (j.folder or "").lower() == wanted]
    return display.table(jobs, at)


@tool()
def show(id: str) -> str:
    """Show one job in full, including its notes."""
    return display.full(store.find(id, include_done=True), now())


@tool()
def due(folder: str | None = None, all_folders: bool = False) -> str:
    """List jobs for the repo of `folder` (your current working directory) that need attention now:
    due reminders and repeats, check jobs ready to test, and abandoned claims.
    Also lists the repo's TODOs plus global ones, and once a week the stale jobs from every folder.
    all_folders lists due jobs and TODOs from every repo and folder instead."""
    at = now()
    here = None if all_folders else store.Here(folder or os.getcwd())
    finished = display.finished_report(store.finished_shared(here)) if here is not None else ""
    stuck = display.stuck_report(store.stuck_jobs(here))
    reports = [display.due_report(store.due_jobs(at, here), at), stuck, display.todo_report(store.todos(here, at), at), finished, stale.report(stale.weekly(at))]
    if here is not None:
        reports.append(display.warning_report(here.audience.warnings))
    return "\n\n".join(r for r in reports if r)


@tool()
def todos(folder: str | None = None, all_folders: bool = False) -> str:
    """List TODOs for the repo of `folder` (your current working directory) plus global ones, soonest expiry first.
    all_folders lists every TODO instead."""
    at = now()
    found = store.todos(None if all_folders else folder or os.getcwd(), at)
    return display.table(found, at) if found else "No TODOs."


@tool()
def claim(id: str) -> str:
    """Claim a job so no other session takes it. Only call this after the user has agreed to work on the job now. Returns the full job."""
    job = store.claim(id, SESSION)
    return f"Claimed by {SESSION}.\n" + display.full(job, now())


@tool()
def release(id: str, notes: str | None = None) -> str:
    """Give a claimed job back without finishing it. Use notes to record what you learned."""
    job = store.release(id, notes)
    return f"Released: {display.line(job, now())}"


@tool()
def done(id: str, notes: str | None = None, output: str | None = None) -> str:
    """Finish a job, with a short note on the outcome. A repeat job moves to its next run instead.
    output: what the job produced, passed to the jobs that wait for it (their `after`)."""
    job = store.done(id, notes, output=output)
    if job.kind == "repeat":
        return f"Done. Next run: {display.line(job, now())}"
    return f"Done: {job.id}"


@tool()
def check(id: str, met: bool, notes: str | None = None) -> str:
    """Report the result of testing a check job's condition.

    met=false schedules the next check after the job's interval.
    met=true makes the job a due task: do what its notes say, then call `done`.
    """
    job = store.check(id, met, notes)
    if met:
        return f"Condition met. {job.id} is now due as a task; do what its notes say, then call done."
    return f"Not yet. Next check: {display.line(job, now())}"


@tool()
def approve(id: str, notes: str | None = None) -> str:
    """Approve an approval job. Only after the user has said yes. Jobs that wait for it can then run."""
    return f"Approved: {store.approve(id, notes).id}"


@tool()
def reject(id: str, notes: str | None = None) -> str:
    """Reject an approval job. Only after the user has said no. Jobs that wait for it stay blocked until the user decides."""
    return f"Rejected: {store.reject(id, notes).id}"


@tool()
def snooze(id: str, until: str, notes: str | None = None) -> str:
    """Move a job's due time later. until: "in 1h", "tomorrow 9am" or an ISO time."""
    job = store.snooze(id, parse_when(until), notes)
    return f"Snoozed: {display.line(job, now())}"


@tool()
def cancel(id: str, notes: str | None = None) -> str:
    """Cancel a job that is no longer needed."""
    job = store.cancel(id, notes)
    return f"Cancelled: {job.id}"


@tool()
def edit(
    id: str,
    title: str | None = None,
    notes: str | None = None,
    append_notes: str | None = None,
    at: str | None = None,
    cron: str | None = None,
    condition: str | None = None,
    every: str | None = None,
    expires: str | None = None,
    folder: str | None = None,
    branch: str | None = None,
    after: list[str] | None = None,
    auto: bool | None = None,
) -> str:
    """Change fields on a job. notes replaces the notes; append_notes adds a dated line. at sets a new due time.
    after replaces the jobs this one waits for (an empty list clears them). auto turns unattended runs on or off; only when the user asks."""
    job = store.edit(
        id, title=title, notes=notes, append_notes=append_notes, at=_when(at), cron=cron,
        condition=condition, every=every, expires=_when(expires), folder=folder, branch=branch, after=after, auto=auto,
    )
    return f"Updated: {display.line(job, now())}"


def serve() -> None:
    mcp.run()
