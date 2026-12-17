"""Runs due jobs that opted in with `auto`, using a headless Claude."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

import psutil

from . import config, paths, store
from .model import Job
from .store import JcronError
from .timeparse import fmt, now

SUMMARY_LIMIT = 600
# A job may run twice in one pass: the check, then the task once the condition is met.
MAX_ATTEMPTS = 2
# Runs finish their jobs through jcron, so they may not record results or decide approvals themselves.
DENIED_TOOLS = [f"mcp__jcron__{name}" for name in ("done", "check", "claim", "release", "snooze", "approve", "reject")]
VERDICT = re.compile(r"^\s*CONDITION:\s*(NOT MET|MET)\s*$", re.IGNORECASE | re.MULTILINE)
UNATTENDED = (
    "You are running unattended from jcron. Nobody can answer questions, so do not ask any. "
    "jcron records the result from your reply, so do not call the jcron tools done, check, claim, release, snooze, approve or reject. "
    "Put anything meant for the done note in your reply."
)


def due_auto_jobs(at: datetime | None = None) -> list[Job]:
    """Due jobs marked auto. Shared jobs are never listed, because they are only loaded for a folder."""
    return [j for j in store.due_jobs(at or now()) if j.auto is not None]


def run_once(parallel: int = 1) -> list[str]:
    with _lock():
        return _run_due(parallel)


def run_loop(
    every: timedelta,
    stop: threading.Event,
    report: Callable[[list[str]], None],
    wait: Callable[[float], object] = time.sleep,
    parallel: int = 1,
) -> None:
    """Run due jobs, wait, and repeat until `stop` is set.
    The default wait is time.sleep, because Ctrl+C interrupts it on Windows and Event.wait it does not."""
    with _lock():
        while not stop.is_set():
            report(_run_due(parallel))
            if not stop.is_set():
                wait(every.total_seconds())


def _run_due(parallel: int = 1) -> list[str]:
    """Run the due jobs, then look again, so jobs that were waiting for them run in the same pass."""
    session = f"auto-{os.getpid()}"
    attempts: Counter[str] = Counter()
    results: list[str] = []
    while True:
        jobs = [j for j in due_auto_jobs() if attempts[j.id] < MAX_ATTEMPTS]
        if not jobs:
            return results
        attempts.update(j.id for j in jobs)
        results += _map(parallel, lambda job: _attempt(job, session), jobs)


def _map(parallel: int, func: Callable[[Job], str], jobs: list[Job]) -> list[str]:
    # One at a time runs in the main thread, where Ctrl+C reaches the running job.
    if parallel <= 1:
        return [func(job) for job in jobs]
    with ThreadPoolExecutor(max_workers=parallel) as pool:
        return list(pool.map(func, jobs))


def _attempt(job: Job, session: str) -> str:
    try:
        return f"{job.id}: {_run_job(job, session)}"
    except JcronError as e:
        return f"{job.id}: skipped ({e})"


def _run_job(job: Job, session: str) -> str:
    settings = config.auto_settings(job.auto)
    job = store.claim(job.id, session)
    folder = job.folder
    if not folder or not Path(folder).is_dir():
        return _retry(job, settings, session, f"folder not found: {folder}")
    started = now()
    try:
        command = _command(settings)
        done = subprocess.run(
            command, input=_prompt(job), capture_output=True, text=True, encoding="utf-8", errors="replace",
            cwd=folder, timeout=settings["timeout_minutes"] * 60, env={**os.environ, "JCRON_JOB_ID": job.id},
        )
    except KeyboardInterrupt:
        store.release(job.id, "unattended run interrupted")
        raise
    except subprocess.TimeoutExpired:
        return _retry(job, settings, session, f"timed out after {settings['timeout_minutes']} minutes")
    except (OSError, JcronError) as e:
        return _retry(job, settings, session, f"could not start claude: {e}")
    output = done.stdout.strip()
    run_file = _write_run(job, started, done.returncode, output, done.stderr)
    store.log("run", job, f"exit={done.returncode} seconds={(now() - started).seconds} output={run_file.name}")
    if done.returncode != 0:
        return _retry(job, settings, session, f"claude exited with code {done.returncode}, see {run_file}")
    return _finish(job, settings, session, output, run_file)


def _finish(job: Job, settings: dict, session: str, output: str, run_file: Path) -> str:
    if not _is_ours(job.id, session):
        return "already handled during the run"
    summary = _summary(output, run_file)
    if job.kind == "check" and job.condition_met is None:
        verdicts = VERDICT.findall(output)
        if not verdicts:
            return _retry(job, settings, session, f"no CONDITION line in the reply, see {run_file}")
        if verdicts[-1].upper() == "MET":
            # Releasing makes the job a due task, which the next run picks up.
            store.check(job.id, True, summary)
            store.release(job.id)
            return "condition met, now due as a task"
        store.check(job.id, False, summary)
        return "condition not met yet"
    store.done(job.id, summary, output=_trim(output, settings["output_limit"]))
    return "done"


def _is_ours(job_id: str, session: str) -> bool:
    """False when the job was finished, released or taken while Claude ran, so the runner must not record a result again."""
    try:
        current = store.find(job_id, include_done=True)
    except JcronError:
        return False
    return store.where(current) == "claimed" and current.claimed_by == session


def _retry(job: Job, settings: dict, session: str, reason: str) -> str:
    """Put the job back for later, so a failing job is not run again on every round."""
    if not _is_ours(job.id, session):
        return f"already handled during the run, but it also failed ({reason})"
    until = now() + timedelta(minutes=settings["retry_minutes"])
    store.snooze(job.id, until, f"unattended run failed: {reason}")
    return f"failed ({reason}); retry at {fmt(until)}"


def _earlier_results(job: Job) -> str:
    """The output of the jobs this one waited for."""
    found = []
    for upstream_id in job.after or []:
        upstream = store.find(upstream_id, include_done=True)
        if upstream.output:
            found.append(f"Result of {upstream.id} ({upstream.title}):\n{upstream.output.strip()}")
    return "\n\n".join(found)


def _prompt(job: Job) -> str:
    body = f"{job.title}\n\n{job.notes.strip()}".strip()
    earlier = _earlier_results(job)
    if earlier:
        body += f"\n\nResults from earlier jobs:\n{earlier}"
    if job.kind == "check" and job.condition_met is None:
        return (
            f"{UNATTENDED}\nTest this condition and change nothing: {job.condition}\n\nJob: {body}\n\n"
            "End your reply with one line that is exactly `CONDITION: MET` or `CONDITION: NOT MET`."
        )
    return f"{UNATTENDED}\nDo this job, then reply with a short summary of what you did.\n\nJob: {body}"


def _command(settings: dict) -> list[str]:
    base = settings["claude_command"]
    if isinstance(base, str):
        found = shutil.which(base)
        if found is None:
            raise JcronError(f"cannot find {base!r} on the PATH")
        base = [found]
    command = [
        *map(str, base), "-p", "--max-turns", str(settings["max_turns"]),
        "--allowedTools", ",".join(settings["allowed_tools"]), "--disallowedTools", ",".join(DENIED_TOOLS),
    ]
    if settings["model"]:
        command += ["--model", settings["model"]]
    return command


def _trim(text: str, limit: int) -> str:
    return text if len(text) <= limit else "..." + text[-limit:]


def _summary(output: str, run_file: Path) -> str:
    return f"{_trim(output, SUMMARY_LIMIT)}\n(full output: {run_file})"


def _write_run(job: Job, started: datetime, code: int, output: str, errors: str) -> Path:
    paths.ensure()
    path = paths.runs_dir() / f"{job.id}-{started:%Y%m%d-%H%M%S}.txt"
    path.write_text(f"exit code: {code}\n\n{output}\n\n--- stderr ---\n{errors}", encoding="utf-8")
    return path


@contextmanager
def _lock():
    """Only one runner at a time. A lock left by a dead process is taken over."""
    path = paths.lock_file()
    paths.ensure()
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            owner = _lock_owner(path)
            if owner is not None:
                raise JcronError(f"another jcron run is active (process {owner})") from None
            path.unlink(missing_ok=True)
            continue
        with os.fdopen(fd, "w") as f:
            f.write(str(os.getpid()))
        break
    else:
        raise JcronError(f"could not take the run lock {path}")
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def _lock_owner(path: Path) -> int | None:
    """The process id holding the lock, or None when the lock is stale."""
    try:
        pid = int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    return pid if psutil.pid_exists(pid) else None
