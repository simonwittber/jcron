"""The jcron command line."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import threading

from . import audience, config, display, runner, store
from .model import KINDS
from .store import JcronError
from .timeparse import now, parse_duration, parse_when


def _session(args) -> str:
    return args.session or os.environ.get("JCRON_SESSION") or f"cli-{os.getppid()}"


def _notes(args) -> str | None:
    if getattr(args, "notes_file", None):
        if args.notes_file == "-":
            return sys.stdin.read()
        return Path(args.notes_file).read_text(encoding="utf-8")
    return args.notes


def _when(text: str | None):
    return parse_when(text) if text else None


def cmd_add(args) -> None:
    folder, branch = store.detect_folder_branch(args.folder, args.branch)
    job = store.add(
        args.kind,
        args.title,
        at=_when(args.at),
        cron=args.cron,
        condition=args.condition,
        every=args.every,
        expires=_when(args.expires),
        notes=_notes(args) or "",
        folder=folder,
        branch=branch,
        global_todo=args.global_todo,
        shared=args.shared,
        for_users=args.for_users,
        owner_paths=args.owner_paths,
        auto={} if args.auto else None,
        after=args.after,
        parent=os.environ.get("JCRON_JOB_ID"),
    )
    print(f"Added {display.line(job, now())}")
    if args.shared:
        print(f"Saved in {job.path}. Commit it with the branch so others get it.")


def cmd_list(args) -> None:
    errors: list[str] = []
    at = now()
    jobs = store.list_jobs(include_done=args.all, errors=errors, at=at)
    if args.folder:
        wanted = str(Path(args.folder).resolve()).lower()
        jobs = [j for j in jobs if (j.folder or "").lower() == wanted]
    print(display.table(jobs, at))
    for error in errors:
        print(f"warning: could not read {error}", file=sys.stderr)


def cmd_show(args) -> None:
    print(display.full(store.find(args.id, include_done=True), now()), end="")


def cmd_due(args) -> None:
    if args.hook:
        from . import hook

        stdin_text = "" if sys.stdin is None or sys.stdin.isatty() else sys.stdin.buffer.read().decode("utf-8", "replace")
        output = hook.respond(stdin_text)
        if output:
            print(output)
        return
    at = now()
    here = None if args.all else store.Here(os.getcwd())
    print(display.due_report(store.due_jobs(at, here), at))
    stuck_text = display.stuck_report(store.stuck_jobs(here))
    if stuck_text:
        print(f"\n{stuck_text}")
    todo_text = display.todo_report(store.todos(here, at), at)
    if todo_text:
        print(f"\n{todo_text}")
    if here is not None:
        finished_text = display.finished_report(store.finished_shared(here))
        _print_warnings(here)
        if finished_text:
            print(f"\n{finished_text}")


def _print_warnings(here) -> None:
    for warning in here.audience.warnings:
        print(f"warning: {warning}", file=sys.stderr)


def cmd_todos(args) -> None:
    at = now()
    found = store.todos(None if args.all else args.folder or os.getcwd(), at)
    print(display.table(found, at) if found else "No TODOs.")


def cmd_claim(args) -> None:
    job = store.claim(args.id, _session(args))
    print(f"Claimed {job.id} as {job.claimed_by}.\n" if job.claimed_by else f"{job.id} is a shared job, so there is no claim to make.\n")
    print(display.full(job, now()), end="")


def cmd_release(args) -> None:
    job = store.release(args.id, _notes(args))
    print(f"Released {display.line(job, now())}")


def cmd_approve(args) -> None:
    print(f"Approved: {store.approve(args.id, _notes(args)).id}")


def cmd_reject(args) -> None:
    print(f"Rejected: {store.reject(args.id, _notes(args)).id}")


def cmd_done(args) -> None:
    job = store.done(args.id, _notes(args), output=args.output)
    if job.kind == "repeat":
        print(f"Done. Next run: {display.line(job, now())}")
    else:
        print(f"Done: {job.id}")


def cmd_check(args) -> None:
    job = store.check(args.id, args.met, _notes(args))
    at = now()
    if args.met:
        print(f"Condition met. {job.id} is now due as a task; do what its notes say, then run `jcron done {job.id}`.")
    else:
        print(f"Not yet. Next check: {display.line(job, at)}")


def cmd_snooze(args) -> None:
    job = store.snooze(args.id, parse_when(args.until), _notes(args))
    print(f"Snoozed {display.line(job, now())}")


def cmd_cancel(args) -> None:
    job = store.cancel(args.id, _notes(args))
    print(f"Cancelled {job.id}")


def cmd_edit(args) -> None:
    job = store.edit(
        args.id,
        title=args.title,
        notes=_notes(args),
        append_notes=args.append,
        at=_when(args.at),
        cron=args.cron,
        condition=args.condition,
        every=args.every,
        expires=_when(args.expires),
        folder=args.folder,
        branch=args.branch,
        auto=args.auto,
        after=args.after,
    )
    print(f"Updated {display.line(job, now())}")


def cmd_run(args) -> None:
    if args.parallel < 1:
        raise ValueError("--parallel must be at least 1")
    if args.dry_run:
        at = now()
        jobs = runner.due_auto_jobs(at)
        print("\n".join(display.line(j, at) for j in jobs) if jobs else "No auto jobs are due.")
        return
    if not args.loop:
        results = runner.run_once(args.parallel)
        print("\n".join(results) if results else "No auto jobs are due.")
        return
    every = parse_duration(args.every)
    stop = threading.Event()
    print(f"Running due auto jobs every {args.every}. Press Ctrl+C to stop.")
    try:
        runner.run_loop(every, stop, lambda results: print("\n".join(results), flush=True) if results else None, parallel=args.parallel)
    except KeyboardInterrupt:
        stop.set()
        print("Stopped.")


def cmd_mcp(args) -> None:
    from .mcp_server import serve

    serve()


def cmd_install_hook(args) -> None:
    from . import hook

    def confirm(prompt: str) -> bool:
        print(prompt)
        return args.yes or input("Write this change? [y/N] ").strip().lower() in ("y", "yes")

    print(hook.install(Path(args.settings).expanduser(), args.command, confirm))
    host = _repo_host()
    if (host is not None and config.saved_handle(host) is None) or (host is None and not config.handles()):
        cmd_setup(args)


def cmd_update(args) -> None:
    from . import updater

    def confirm(question: str) -> bool:
        print(question)
        return args.yes or input("Continue? [y/N] ").strip().lower() in ("y", "yes")

    print(updater.run(confirm))


def _repo_host() -> str | None:
    """The GitHub host of the repo the command runs in, if it has one."""
    shared = store.shared_dir(os.getcwd())
    return audience.repo_host(shared.parent) if shared else None


def _choose_host(args) -> str:
    """The host to save a handle for: --host, else this repo's host if the user agrees, else a typed host."""
    if getattr(args, "host", None):
        return args.host.lower()
    repo = _repo_host()
    if repo and input(f"Use {repo}, the host of this repo? [Y/n] ").strip().lower() in ("", "y", "yes"):
        return repo
    return input(f"GitHub host [{config.DEFAULT_HOST}]: ").strip().lower() or config.DEFAULT_HOST


def cmd_setup(args) -> None:
    host = _choose_host(args)
    current = config.saved_handle(host)
    if current:
        print(f"GitHub handle on {host}: {current}. Edit {config._file()} to change it.")
        return
    if config.ask_handle(host) is None:
        print("No handle saved. Run `jcron setup` again to set it.")


def _add_notes_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--notes", help="free text notes")
    group.add_argument("--notes-file", help="read notes from a file, or - for stdin")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jcron", description="Reminders, repeating tasks and condition checks for LLM sessions.")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("add", help="add a job")
    p.add_argument("kind", choices=KINDS)
    p.add_argument("title")
    p.add_argument("--at", help="when it is due: 'in 2h', 'tomorrow 9am' or an ISO time (check jobs: first check)")
    p.add_argument("--cron", help="repeat jobs: cron rule, for example '0 9 * * 1-5'")
    p.add_argument("--condition", help="check jobs: what has to be true, in plain words")
    p.add_argument("--every", help="check jobs: how often to check, for example 30m or 2h")
    p.add_argument("--expires", help="check jobs: when to give up; TODOs: when to expire (default: in 30 days)")
    p.add_argument("--folder", help="project folder (default: current directory)")
    p.add_argument("--branch", help="git branch (default: current branch, if any)")
    p.add_argument("--global", dest="global_todo", action="store_true", help="TODOs: show in every folder")
    p.add_argument("--shared", action="store_true", help="save in the repo's .jcron/ folder, to be committed with the branch")
    p.add_argument("--for", dest="for_users", nargs="+", metavar="EMAIL", help="shared jobs: emails of the people the job is for")
    p.add_argument("--paths", dest="owner_paths", nargs="+", metavar="PATTERN", help="shared jobs: path patterns; the job is for their CODEOWNERS owners")
    p.add_argument("--auto", action="store_true", help="let `jcron run` do this job unattended with a headless Claude")
    p.add_argument("--after", nargs="+", metavar="ID", help="ids of jobs that must be done first; their output is passed to this job")
    _add_notes_options(p)
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("list", help="list jobs")
    p.add_argument("--all", action="store_true", help="include finished, cancelled and expired jobs")
    p.add_argument("--folder", help="only jobs for this folder")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("show", help="print one job in full")
    p.add_argument("id")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("due", help="list jobs that need attention in this repo (or this folder, outside git)")
    p.add_argument("--hook", action="store_true", help="Claude Code hook mode: read the event from stdin, print only new due jobs")
    p.add_argument("--all", action="store_true", help="list due jobs and TODOs from every repo and folder")
    p.set_defaults(func=cmd_due)

    p = sub.add_parser("todos", help="list TODOs for this repo plus global ones")
    p.add_argument("--folder", help="list TODOs for this folder's repo (default: current directory)")
    p.add_argument("--all", action="store_true", help="list every TODO")
    p.set_defaults(func=cmd_todos)

    for name, func, text in (
        ("claim", cmd_claim, "claim a job so no other session takes it"),
        ("release", cmd_release, "give a claimed job back without finishing it"),
        ("done", cmd_done, "finish a job (repeat jobs move to their next run)"),
        ("cancel", cmd_cancel, "cancel a job"),
        ("approve", cmd_approve, "approve an approval job; jobs that wait for it can then run"),
        ("reject", cmd_reject, "reject an approval job; jobs that wait for it stay blocked until you decide"),
    ):
        p = sub.add_parser(name, help=text)
        p.add_argument("id")
        if name == "claim":
            p.add_argument("--session", help="who is claiming (default: $JCRON_SESSION or the parent process id)")
        else:
            _add_notes_options(p)
        if name == "done":
            p.add_argument("--output", help="what the job produced, passed to the jobs that wait for it")
        p.set_defaults(func=func)

    p = sub.add_parser("check", help="report the result of a check job")
    p.add_argument("id")
    result = p.add_mutually_exclusive_group(required=True)
    result.add_argument("--met", dest="met", action="store_true", help="the condition is true")
    result.add_argument("--not-yet", dest="met", action="store_false", help="not yet; check again after the interval")
    _add_notes_options(p)
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("snooze", help="move a job's due time later")
    p.add_argument("id")
    p.add_argument("--until", required=True, help="'in 1h', 'tomorrow 9am' or an ISO time")
    _add_notes_options(p)
    p.set_defaults(func=cmd_snooze)

    p = sub.add_parser("edit", help="change fields on a job")
    p.add_argument("id")
    p.add_argument("--title")
    p.add_argument("--append", help="add a dated line to the notes")
    p.add_argument("--at", help="new due time")
    p.add_argument("--cron")
    p.add_argument("--condition")
    p.add_argument("--every")
    p.add_argument("--expires")
    p.add_argument("--folder")
    p.add_argument("--branch", help="new branch, or '' to clear it")
    p.add_argument("--auto", action=argparse.BooleanOptionalAction, default=None, help="allow or stop unattended runs of this job")
    p.add_argument("--after", nargs="*", metavar="ID", help="replace the jobs this one waits for; give no ids to clear them")
    _add_notes_options(p)
    p.set_defaults(func=cmd_edit)

    p = sub.add_parser("run", help="do due auto jobs with a headless Claude, without a session")
    p.add_argument("--loop", action="store_true", help="keep running, checking for due jobs every --every")
    p.add_argument("--every", default="5m", help="loop mode: how often to look for due jobs (default: 5m)")
    p.add_argument("--dry-run", action="store_true", help="list the auto jobs that are due and run nothing")
    p.add_argument("--parallel", type=int, default=1, metavar="N", help="run up to N jobs at the same time (default: 1)")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("mcp", help="run the MCP server over stdio")
    p.set_defaults(func=cmd_mcp)

    p = sub.add_parser("setup", help="save your GitHub handle for a host, used to match CODEOWNERS entries for shared jobs")
    p.add_argument("--host", help="GitHub host, for example github.com (default: ask, offering this repo's host)")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("update", help="stop the jcron MCP servers and reinstall the newest release from GitHub")
    p.add_argument("--yes", action="store_true", help="do not ask before stopping the servers")
    p.set_defaults(func=cmd_update)

    p = sub.add_parser("install-hook", help="add the due-jobs hook to Claude Code settings")
    p.add_argument("--settings", default="~/.claude/settings.json")
    p.add_argument("--command", default="jcron due --hook", help="command the hook runs")
    p.add_argument("--yes", action="store_true", help="do not ask before writing")
    p.set_defaults(func=cmd_install_hook)

    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    config.interactive = sys.stdin is not None and sys.stdin.isatty() and not getattr(args, "hook", False)
    try:
        args.func(args)
    except (JcronError, ValueError, OSError) as e:
        print(f"jcron: {e}", file=sys.stderr)
        # The hook must never block a prompt, so it always exits cleanly.
        return 0 if getattr(args, "hook", False) else 1
    return 0
