"""Reading, writing and moving job files."""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from . import config, deps, paths, schedule
from .audience import Audience
from .model import KINDS, Job, make_id
from .timeparse import fmt, now, parse_duration

CLAIM_TIMEOUT = timedelta(hours=4)
TODO_EXPIRY = timedelta(days=30)
TODO_WARNING = timedelta(days=3)
FINISHED = ("done", "cancelled", "expired")


class JcronError(Exception):
    pass


# Files


def _read(path: Path) -> Job:
    try:
        return Job.from_yaml(path.read_text(encoding="utf-8"), path)
    except yaml.YAMLError as e:
        raise JcronError(f"could not read {path}: {e}") from None


def _write(job: Job, path: Path) -> None:
    # Write a temporary file and swap it in, so readers never see a half-written job.
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(job.to_yaml(), encoding="utf-8")
    os.replace(tmp, path)
    job.path = path


def _save(job: Job) -> None:
    _write(job, job.path)


def _move(job: Job, folder: Path) -> None:
    if is_shared(job):
        # A shared job stays in the repo and only changes status, so the change can be committed.
        _write(job, job.path)
        return
    target = folder / f"{job.id}.yaml"
    old = job.path
    if old is None or old == target:
        _write(job, target)
        return
    # Save in place, then rename, so the job is never in two folders at once.
    _write(job, old)
    os.replace(old, target)
    job.path = target


def _load_dir(folder: Path, errors: list[str] | None = None) -> list[Job]:
    jobs = []
    for path in sorted(folder.glob("*.yaml")):
        try:
            jobs.append(_read(path))
        except Exception as e:  # A broken hand edit should not hide every other job.
            if errors is not None:
                errors.append(f"{path}: {e}")
    return jobs


def log(action: str, job: Job, detail: str = "", at: datetime | None = None) -> None:
    line = f"{fmt(at or now())} {action} {job.id} {json.dumps(job.title, ensure_ascii=False)}"
    if detail:
        line += f" {detail}"
    with paths.log_file().open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def _append_note(job: Job, label: str, text: str | None, at: datetime) -> None:
    if not text:
        return
    entry = f"[{fmt(at)} {label}] {text.strip()}"
    job.notes = f"{job.notes.rstrip()}\n\n{entry}\n" if job.notes.strip() else f"{entry}\n"


def _clear_claim(job: Job) -> None:
    job.claimed_by = None
    job.claimed_at = None
    job.status = "waiting"


# Lookup


def where(job: Job) -> str:
    """Which folder the job is in: jobs, claimed or done."""
    return job.path.parent.name if job.path else "jobs"


def is_shared(job: Job) -> bool:
    """Whether the job lives in a repo's .jcron/ folder instead of ~/.jcron/."""
    return job.path is not None and job.path.parent.name == paths.SHARED_DIRNAME


def is_finished(job: Job) -> bool:
    """Whether the job is done, cancelled or expired (a shared job keeps its file, so it is told by status)."""
    return where(job) == "done" or (is_shared(job) and job.status in FINISHED)


def shared_dir(folder: str | Path) -> Path | None:
    """The .jcron/ folder in the checkout that holds `folder`; None outside git.
    Each worktree has its own checkout, so each has its own shared jobs."""
    try:
        result = subprocess.run(
            ["git", "-C", str(folder), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    out = result.stdout.strip()
    return Path(out) / paths.SHARED_DIRNAME if result.returncode == 0 and out else None


def _load_shared(here: Here, errors: list[str] | None = None) -> list[Job]:
    """The shared jobs of this checkout that are for the current user."""
    if here.shared is None or not here.shared.is_dir():
        return []
    return [j for j in _load_dir(here.shared, errors) if here.visible(j)]


def _hidden_shared(path: Path, here: Here, include_done: bool) -> bool:
    """Whether a shared job file is not for the user, or is finished and not asked for."""
    if path.parent.name != paths.SHARED_DIRNAME:
        return False
    try:
        job = _read(path)
    except Exception:  # An unreadable file is reported when it is read for real.
        return False
    return (job.status in FINISHED and not include_done) or not here.visible(job)


def finished_shared(here: str | Here) -> list[Job]:
    """Shared jobs in this checkout that are finished, so their files can be deleted."""
    here = Here.of(here)
    return [j for j in _load_shared(here) if j.status in FINISHED]


def is_abandoned(job: Job, at: datetime) -> bool:
    return where(job) == "claimed" and (job.claimed_at is None or at - job.claimed_at >= CLAIM_TIMEOUT)


def todo_state(job: Job, at: datetime) -> str:
    """For a TODO: expired, expiring (within the warning window) or todo."""
    if job.expires is not None and job.expires <= at:
        return "expired"
    if job.expires is not None and job.expires - at <= TODO_WARNING:
        return "expiring"
    return "todo"


def find(job_id: str, include_done: bool = False) -> Job:
    """Find a job by its id or by a unique start of its id."""
    # Allow only id characters, so an id can never point at a file outside the store.
    if not re.fullmatch(r"[A-Za-z0-9_-]+", job_id):
        raise JcronError(f"not a job id: {job_id!r}")
    paths.ensure()
    folders = [paths.jobs_dir(), paths.claimed_dir()] + ([paths.done_dir()] if include_done else [])
    # Shared jobs of the repo the session is in are found too, when they are for the user; finished ones only when asked for.
    here = Here(os.getcwd())
    if here.shared is not None and here.shared.is_dir():
        folders.append(here.shared)
    for folder in folders:
        exact = folder / f"{job_id}.yaml"
        if exact.exists() and not _hidden_shared(exact, here, include_done):
            return _read(exact)
    matches = [p for folder in folders for p in folder.glob(f"{job_id}*.yaml") if not _hidden_shared(p, here, include_done)]
    if len(matches) == 1:
        return _read(matches[0])
    if not matches:
        raise JcronError(f"no job with id {job_id!r}")
    raise JcronError(f"{job_id!r} matches several jobs: {', '.join(p.stem for p in matches)}")


def list_jobs(include_done: bool = False, errors: list[str] | None = None, at: datetime | None = None) -> list[Job]:
    at = at or now()
    sweep(at)
    folders = [paths.jobs_dir(), paths.claimed_dir()] + ([paths.done_dir()] if include_done else [])
    jobs = [job for folder in folders for job in _load_dir(folder, errors)]
    jobs += [j for j in _load_shared(Here(os.getcwd()), errors) if include_done or j.status not in FINISHED]
    return sorted(jobs, key=lambda j: (j.due is None, j.due or at))


def due_jobs(at: datetime | None = None, here: str | Here | None = None) -> list[Job]:
    """Jobs whose time has come, plus claimed jobs whose session seems to have gone away.
    With `here` (a folder), only the jobs that belong to that folder's repo."""
    at = at or now()
    sweep(at)
    ready = [j for j in _load_dir(paths.jobs_dir()) if j.due is not None and j.due <= at and not blockers(j)]
    abandoned = [j for j in _load_dir(paths.claimed_dir()) if is_abandoned(j, at)]
    found = ready + abandoned
    if here is not None:
        here = Here.of(here)
        found = [j for j in found if here.has(j)]
        # Shared jobs belong to the checkout they are committed in, so they show only for a folder in it.
        found += [j for j in _load_shared(here) if j.status not in FINISHED and j.due is not None and j.due <= at]
    return sorted(found, key=lambda j: j.due or at)


def status_of(job_id: str) -> str | None:
    """The status of a job by its exact id, or None when no such job exists."""
    for folder in (paths.done_dir(), paths.jobs_dir(), paths.claimed_dir()):
        path = folder / f"{job_id}.yaml"
        if path.exists():
            return _read(path).status
    return None


def blockers(job: Job) -> list[str]:
    """The jobs this one still waits for, each with its state. Empty when it is free to run."""
    return deps.blockers(job.after, status_of) if job.after else []


def stuck_by(job: Job) -> list[str]:
    """The jobs this one waits for that were cancelled, expired or are missing."""
    return deps.stuck(job.after, status_of) if job.after else []


def stuck_jobs(here: str | Here | None = None) -> list[Job]:
    """Waiting jobs whose upstream job will never finish, so the user has to decide."""
    paths.ensure()
    found = [j for j in _load_dir(paths.jobs_dir()) if stuck_by(j)]
    if here is not None:
        here = Here.of(here)
        found = [j for j in found if here.has(j)]
    return found


def todos(here: str | Here | None = None, at: datetime | None = None) -> list[Job]:
    """Waiting TODOs for a folder's repo, plus global ones (all TODOs when no folder is given), soonest expiry first."""
    at = at or now()
    paths.ensure()
    here = Here.of(here) if here is not None else None
    found = [j for j in _load_dir(paths.jobs_dir()) if j.kind == "todo" and (here is None or here.has(j))]
    if here is not None:
        found += [j for j in _load_shared(here) if j.kind == "todo" and j.status not in FINISHED]
    return sorted(found, key=lambda j: (j.expires is None, j.expires or at))


def _same_folder(a: str, b: str) -> bool:
    return [part.lower() for part in Path(a).parts] == [part.lower() for part in Path(b).parts]


def repo_of(folder: str) -> str | None:
    """The git common folder for a folder, which is the same for a repo's main checkout and all its worktrees.
    None outside git, or when the folder is gone."""
    try:
        result = subprocess.run(
            ["git", "-C", folder, "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    out = result.stdout.strip()
    return str(Path(out).resolve()) if result.returncode == 0 and out else None


class Here:
    """Where a session runs, and which jobs belong to it.
    Inside git, a job belongs when it is for the same repo, whatever its branch, worktree or subfolder.
    Outside git, a job belongs only to its exact folder."""

    def __init__(self, folder: str):
        self.folder = str(Path(folder).resolve())
        self.repo = repo_of(self.folder)
        # The .jcron/ folder of this checkout, where its shared jobs are committed.
        self.shared = shared_dir(self.folder)
        self.audience = Audience(self.shared.parent if self.shared else None)
        # Repos worked out for older jobs that were saved without one, so each folder costs one git call.
        self._repos: dict[str, str | None] = {}

    @classmethod
    def of(cls, here: str | Here) -> Here:
        return here if isinstance(here, Here) else cls(here)

    def visible(self, job: Job) -> bool:
        """Whether a shared job is for the current user."""
        return self.audience.visible(job)

    def has(self, job: Job) -> bool:
        # A job with no folder is global, such as a global TODO.
        if job.folder is None:
            return True
        job_repo = job.repo
        if job_repo is None:
            if job.folder not in self._repos:
                self._repos[job.folder] = repo_of(job.folder)
            job_repo = self._repos[job.folder]
        if self.repo is not None:
            return job_repo is not None and _same_folder(job_repo, self.repo)
        return job_repo is None and _same_folder(job.folder, self.folder)


def sweep(at: datetime | None = None) -> None:
    """Move check jobs past their expiry into done/.
    Expired TODOs stay, because only the user can confirm their removal."""
    at = at or now()
    paths.ensure()
    candidates = _load_dir(paths.jobs_dir()) + [j for j in _load_dir(paths.claimed_dir()) if is_abandoned(j, at)]
    for job in candidates:
        if job.kind == "check" and job.condition_met is None and job.expires is not None and job.expires <= at:
            _clear_claim(job)
            job.status = "expired"
            job.finished = at
            _move(job, paths.done_dir())
            log("expire", job, at=at)


def _check_interval(every: str) -> timedelta:
    interval = parse_duration(every)
    if interval <= timedelta(0):
        raise JcronError(f"the check interval must be longer than zero: {every!r}")
    return interval


def _new_id(title: str, shared: Path | None = None) -> str:
    # Pick again if the id is taken, so a new job never overwrites an old one.
    folders = [paths.jobs_dir(), paths.claimed_dir(), paths.done_dir()] + ([shared] if shared else [])
    while True:
        job_id = make_id(title)
        if not any((folder / f"{job_id}.yaml").exists() for folder in folders):
            return job_id


# Context


def detect_folder_branch(folder: str | None = None, branch: str | None = None) -> tuple[str, str | None]:
    """Fill in the folder (current directory) and git branch when they are not given."""
    folder = str(Path(folder or os.getcwd()).resolve())
    if branch is None:
        try:
            result = subprocess.run(
                ["git", "-C", folder, "branch", "--show-current"],
                capture_output=True, text=True, timeout=5,
            )
            branch = result.stdout.strip() if result.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            branch = None
    return folder, branch or None


# Actions


def add(
    kind: str,
    title: str,
    *,
    at: datetime | None = None,
    cron: str | None = None,
    condition: str | None = None,
    every: str | None = None,
    expires: datetime | None = None,
    notes: str = "",
    folder: str | None = None,
    branch: str | None = None,
    global_todo: bool = False,
    shared: bool = False,
    for_users: list[str] | None = None,
    owner_paths: list[str] | None = None,
    auto: dict | None = None,
    after: list[str] | None = None,
    parent: str | None = None,
    base: datetime | None = None,
) -> Job:
    if kind not in KINDS:
        raise JcronError(f"kind must be one of {', '.join(KINDS)}")
    if not title.strip():
        raise JcronError("a job needs a title")
    if global_todo and kind != "todo":
        raise JcronError("only TODOs can be global")
    if shared and global_todo:
        raise JcronError("a shared job belongs to a repo, so it cannot be global")
    base = base or now()
    paths.ensure()
    shared_folder = None
    if shared:
        shared_folder = shared_dir(folder or os.getcwd())
        if shared_folder is None:
            raise JcronError("a shared job needs a git repo")
        if not for_users and not owner_paths:
            raise JcronError("a shared job needs an audience: users (their emails), paths (matched against CODEOWNERS), or both")
    elif for_users or owner_paths:
        raise JcronError("users and paths only apply to shared jobs")
    if auto is not None:
        _check_auto(kind, shared, auto)
    if after and shared:
        raise JcronError("a shared job cannot wait for other jobs")
    after_ids = _resolve_after(after)
    job = Job(id=_new_id(title, shared_folder), kind=kind, title=title.strip(), created=base, folder=folder, branch=branch, notes=notes)
    job.repo = repo_of(folder) if folder and not global_todo else None
    job.auto = auto
    job.after = after_ids
    if parent is not None:
        job.parent, job.depth = _chain_position(parent)
    if shared:
        # Folder and repo are paths on this machine, so a job shared with other people does not record them.
        job.folder = None
        job.repo = None
        job.for_users = list(for_users) if for_users else None
        job.owner_paths = list(owner_paths) if owner_paths else None
        _require_creator_in_audience(job, shared_folder.parent)
    if kind == "reminder":
        if at is None:
            raise JcronError("a reminder needs a time (at)")
        job.due = at
    elif kind == "repeat":
        if not cron:
            raise JcronError("a repeat job needs a cron rule (cron)")
        schedule.validate_cron(cron)
        job.repeat = cron
        job.due = at or schedule.next_cron(cron, base)
    elif kind == "approval":
        if not notes.strip():
            raise JcronError("an approval needs notes: the question the person has to answer")
        job.due = at or base
    elif kind == "todo":
        if at is not None:
            raise JcronError("a TODO has no due time; set when it expires instead (expires)")
        job.expires = expires or base + TODO_EXPIRY
        if global_todo:
            job.folder = None
    else:
        if not condition or not every:
            raise JcronError("a check job needs a condition and a check interval (every)")
        interval = _check_interval(every)
        job.condition = condition
        job.check_every = every
        job.due = at or base + interval
        job.expires = expires
    if job.notes and not job.notes.endswith("\n"):
        job.notes += "\n"
    if shared_folder is not None:
        shared_folder.mkdir(exist_ok=True)
    _write(job, (shared_folder or paths.jobs_dir()) / f"{job.id}.yaml")
    log("add", job, f"kind={kind} " + (f"expires={fmt(job.expires)}" if kind == "todo" else f"due={fmt(job.due)}"), at=base)
    return job


def _resolve_after(ids: list[str] | None, job_id: str | None = None) -> list[str] | None:
    """The full ids of the jobs to wait for. A job cannot wait for a shared or repeating job, or for itself through a loop."""
    if not ids:
        return None
    resolved: list[str] = []
    for given in ids:
        upstream = find(given, include_done=True)
        if is_shared(upstream):
            raise JcronError(f"{upstream.id} is a shared job, so no job can wait for it")
        if upstream.kind == "repeat":
            raise JcronError(f"{upstream.id} repeats, so it is never done and no job can wait for it")
        if upstream.id not in resolved:
            resolved.append(upstream.id)
    if job_id and deps.would_loop(job_id, resolved, lambda i: find(i, include_done=True).after or []):
        raise JcronError("those dependencies would make a loop")
    return resolved


def _chain_position(parent_id: str) -> tuple[str, int]:
    """The parent id and depth for a job created by a run, within the chain limits in the config."""
    parent = find(parent_id, include_done=True)
    settings = config.auto_settings(parent.auto)
    children = sum(1 for folder in (paths.jobs_dir(), paths.claimed_dir(), paths.done_dir()) for j in _load_dir(folder) if j.parent == parent.id)
    depth = deps.child_depth(parent.depth or 0, children, settings["max_chain_depth"], settings["max_new_jobs"])
    return parent.id, depth


def _check_auto(kind: str, shared: bool, auto: dict) -> None:
    if kind == "approval":
        raise JcronError("an approval waits for a person, so it cannot run automatically")
    if shared:
        raise JcronError("a shared job is never run automatically; the people it is for handle it")
    if kind == "todo":
        raise JcronError("a TODO is never due, so it cannot run automatically")
    unknown = set(auto) - set(config.AUTO_JOB_KEYS)
    if unknown:
        raise JcronError(f"unknown auto settings: {', '.join(sorted(unknown))}")


def _require_creator_in_audience(job: Job, checkout: Path) -> None:
    audience = Audience(checkout)
    if not audience.visible(job):
        detail = "".join(f" ({w})" for w in audience.warnings)
        raise JcronError(f"you are not in this job's audience, so you would never see it; add your own email or paths you own{detail}")


def claim(job_id: str, session: str, at: datetime | None = None) -> Job:
    at = at or now()
    job = find(job_id)
    if is_shared(job):
        # A claim would only dirty the checkout. With one or two devs, telling the user first is enough.
        return job
    if where(job) == "claimed" and job.claimed_by != session and not is_abandoned(job, at):
        raise JcronError(f"{job.id} is already claimed by {job.claimed_by} since {fmt(job.claimed_at)}")

    # Renaming is a single step, so when two sessions race for the same file only one rename succeeds.
    grab = paths.claimed_dir() / f".{job.id}.{secrets.token_hex(4)}.grab"
    try:
        os.rename(job.path, grab)
    except FileNotFoundError:
        raise JcronError(f"{job.id} was just claimed by another session") from None
    job = _read(grab)
    taken_from = job.claimed_by if where(job) == "claimed" else None
    job.status = "claimed"
    job.claimed_by = session
    job.claimed_at = at
    _write(job, grab)
    target = paths.claimed_dir() / f"{job.id}.yaml"
    os.replace(grab, target)
    job.path = target
    log("claim", job, f"session={session}" + (f" took_over={taken_from}" if taken_from and taken_from != session else ""), at=at)
    return job


def release(job_id: str, notes: str | None = None, at: datetime | None = None) -> Job:
    at = at or now()
    job = find(job_id)
    if where(job) != "claimed":
        raise JcronError(f"{job.id} is not claimed")
    _append_note(job, "released", notes, at)
    _clear_claim(job)
    _move(job, paths.jobs_dir())
    log("release", job, at=at)
    return job


def done(job_id: str, notes: str | None = None, at: datetime | None = None, output: str | None = None) -> Job:
    at = at or now()
    job = find(job_id)
    _append_note(job, "done", notes, at)
    if output is not None:
        job.output = output
    if job.kind == "repeat":
        # Finish the current occurrence, even when it is done early, then move to the one after.
        job.last_done = at
        job.due = schedule.next_cron(job.repeat, max(at, job.due or at))
        _clear_claim(job)
        _move(job, paths.jobs_dir())
        log("done", job, f"next={fmt(job.due)}", at=at)
    else:
        job.status = "done"
        job.finished = at
        _move(job, paths.done_dir())
        log("done", job, at=at)
    return job


def check(job_id: str, met: bool, notes: str | None = None, at: datetime | None = None) -> Job:
    at = at or now()
    job = find(job_id)
    if job.kind != "check":
        raise JcronError(f"{job.id} is a {job.kind} job, not a check job")
    if met:
        _append_note(job, "condition met", notes, at)
        job.condition_met = at
        job.due = at
        _save(job)
        log("check", job, "met", at=at)
    else:
        _append_note(job, "not yet", notes, at)
        job.due = at + parse_duration(job.check_every or "1h")
        if where(job) == "claimed":
            _clear_claim(job)
            _move(job, paths.jobs_dir())
        else:
            _save(job)
        log("check", job, f"not-yet next={fmt(job.due)}", at=at)
    return job


def _approval(job_id: str) -> Job:
    job = find(job_id)
    if job.kind != "approval":
        raise JcronError(f"{job.id} is a {job.kind} job, not an approval")
    return job


def approve(job_id: str, notes: str | None = None, at: datetime | None = None) -> Job:
    return done(_approval(job_id).id, notes, at)


def reject(job_id: str, notes: str | None = None, at: datetime | None = None) -> Job:
    """Cancels the approval. Jobs that wait for it stay blocked until the user decides what to do with them."""
    return cancel(_approval(job_id).id, notes, at)


def snooze(job_id: str, until: datetime, notes: str | None = None, at: datetime | None = None) -> Job:
    at = at or now()
    job = find(job_id)
    if job.kind == "todo":
        raise JcronError("a TODO has no due time to snooze; extend it with edit (expires) instead")
    _append_note(job, "snoozed", notes, at)
    job.due = until
    if where(job) == "claimed":
        _clear_claim(job)
        _move(job, paths.jobs_dir())
    else:
        _save(job)
    log("snooze", job, f"until={fmt(until)}", at=at)
    return job


def cancel(job_id: str, notes: str | None = None, at: datetime | None = None) -> Job:
    at = at or now()
    job = find(job_id)
    _append_note(job, "cancelled", notes, at)
    job.status = "cancelled"
    job.finished = at
    _move(job, paths.done_dir())
    log("cancel", job, at=at)
    return job


def edit(
    job_id: str,
    *,
    title: str | None = None,
    notes: str | None = None,
    append_notes: str | None = None,
    at: datetime | None = None,
    cron: str | None = None,
    condition: str | None = None,
    every: str | None = None,
    expires: datetime | None = None,
    folder: str | None = None,
    branch: str | None = None,
    auto: bool | None = None,
    after: list[str] | None = None,
    when: datetime | None = None,
) -> Job:
    when = when or now()
    job = find(job_id)
    changed = []
    if title is not None:
        job.title = title.strip()
        changed.append("title")
    if notes is not None:
        job.notes = notes if notes.endswith("\n") or not notes else notes + "\n"
        changed.append("notes")
    if append_notes:
        _append_note(job, "note", append_notes, when)
        changed.append("notes")
    if cron is not None:
        if job.kind != "repeat":
            raise JcronError("only repeat jobs have a cron rule")
        schedule.validate_cron(cron)
        job.repeat = cron
        if at is None:
            job.due = schedule.next_cron(cron, when)
        changed.append("cron")
    if condition is not None or every is not None:
        if job.kind != "check":
            raise JcronError("only check jobs have a condition or interval")
        if condition is not None:
            job.condition = condition
            changed.append("condition")
        if every is not None:
            _check_interval(every)
            job.check_every = every
            changed.append("every")
    if expires is not None:
        if job.kind not in ("check", "todo"):
            raise JcronError("only check jobs and TODOs have an expiry")
        job.expires = expires
        changed.append("expires")
    if at is not None:
        if job.kind == "todo":
            raise JcronError("a TODO has no due time; change when it expires instead (expires)")
        job.due = at
        changed.append("due")
    if folder is not None:
        job.folder = str(Path(folder).resolve())
        job.repo = repo_of(job.folder)
        changed.append("folder")
    if branch is not None:
        job.branch = branch or None
        changed.append("branch")
    if after is not None:
        if is_shared(job):
            raise JcronError("a shared job cannot wait for other jobs")
        job.after = _resolve_after(after, job.id)
        changed.append("after")
    if auto is not None:
        if auto:
            _check_auto(job.kind, is_shared(job), job.auto or {})
        job.auto = (job.auto or {}) if auto else None
        changed.append("auto")
    if not changed:
        raise JcronError("nothing to change")
    _save(job)
    log("edit", job, "fields=" + ",".join(dict.fromkeys(changed)), at=when)
    return job
