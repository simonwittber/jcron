import threading
from datetime import timedelta

import pytest

from jcron import paths, runner, store
from jcron.cli import main
from jcron.model import Job
from jcron.store import JcronError
from jcron.timeparse import now

pytestmark = pytest.mark.usefixtures("fake_claude")


def add_auto(tmp_path, title="Do it", kind="reminder", **kw):
    options = dict(at=now(), folder=str(tmp_path), auto={})
    if kind == "check":
        options.update(condition="the build is " + title, every="1h")
    options.update(kw)
    return store.add(kind, title, **options)


def test_auto_job_runs_with_settings_and_finishes(tmp_path):
    job = add_auto(tmp_path, notes="tidy the folder", auto={"max_turns": 5, "allowed_tools": ["Read", "Bash(git status)"]})
    manual = store.add("reminder", "Manual", at=now(), folder=str(tmp_path))
    assert runner.run_once() == [f"{job.id}: done"]
    finished = store.find(job.id, include_done=True)
    assert finished.status == "done" and "did the work" in finished.notes
    run_file = next(paths.runs_dir().glob(f"{job.id}-*.txt"))
    command = run_file.read_text(encoding="utf-8")
    assert "--max-turns 5 --allowedTools Read,Bash(git status) --disallowedTools mcp__jcron__done," in command
    assert "mcp__jcron__approve,mcp__jcron__reject" in command
    assert "run " + job.id in paths.log_file().read_text(encoding="utf-8")
    assert store.find(manual.id).status == "waiting"
    assert runner.run_once() == []


def test_failures_are_snoozed_not_retried_every_round(tmp_path):
    failing = add_auto(tmp_path, "FAIL", notes="FAIL")
    slow = add_auto(tmp_path, "SLOW", notes="SLOW", auto={"timeout_minutes": 0.02})
    gone = add_auto(tmp_path / "missing", "Gone")
    results = dict(r.split(": ", 1) for r in runner.run_once())
    assert "exited with code 3" in results[failing.id]
    assert "timed out" in results[slow.id]
    assert "folder not found" in results[gone.id]
    for job in (failing, slow, gone):
        again = store.find(job.id)
        assert again.status == "waiting" and again.due > now() + timedelta(minutes=25)
        assert "unattended run failed" in again.notes
    assert runner.run_once() == []


def test_check_job_waits_then_runs_its_task(tmp_path):
    red = add_auto(tmp_path, "RED", kind="check", notes="ship it")
    green = add_auto(tmp_path, "GREEN", kind="check", notes="ship it")
    unsure = add_auto(tmp_path, "unclear", kind="check")
    lines = runner.run_once()
    assert f"{red.id}: condition not met yet" in lines
    assert store.find(red.id).due > now() and store.find(red.id).condition_met is None
    # A met check becomes a task, which runs in the same pass.
    assert lines.index(f"{green.id}: condition met, now due as a task") < lines.index(f"{green.id}: done")
    assert any(l.startswith(f"{unsure.id}: failed") and "no CONDITION line" in l for l in lines)
    assert store.find(green.id, include_done=True).status == "done"
    assert runner.run_once() == []


def test_only_one_runner_at_a_time(tmp_path):
    import os

    paths.lock_file().write_text(str(os.getpid()), encoding="utf-8")
    with pytest.raises(JcronError, match="another jcron run is active"):
        runner.run_once()
    paths.lock_file().write_text("99999999", encoding="utf-8")
    assert runner.run_once() == []
    assert not paths.lock_file().exists()


def test_loop_runs_until_stopped(tmp_path):
    job = add_auto(tmp_path)
    stop = threading.Event()
    rounds = []

    def report(results):
        rounds.append(results)
        stop.set()

    runner.run_loop(timedelta(hours=1), stop, report)
    assert rounds == [[f"{job.id}: done"]]
    assert not paths.lock_file().exists()


def test_loop_wait_can_be_interrupted(tmp_path):
    waits = []

    def interrupt(seconds):
        waits.append(seconds)
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        runner.run_loop(timedelta(minutes=5), threading.Event(), lambda results: None, wait=interrupt)
    assert waits == [300]
    assert not paths.lock_file().exists()


def test_auto_rules_and_editing(tmp_path, capsys):
    with pytest.raises(JcronError, match="TODO"):
        store.add("todo", "x", auto={}, folder=str(tmp_path))
    with pytest.raises(JcronError, match="unknown auto settings"):
        store.add("reminder", "x", at=now(), auto={"colour": "red"}, folder=str(tmp_path))
    manual = store.add("reminder", "Manual", at=now() + timedelta(hours=1), folder=str(tmp_path))
    assert main(["edit", manual.id, "--auto"]) == 0
    saved = store.find(manual.id)
    assert saved.auto == {} and "auto: {}" in saved.path.read_text(encoding="utf-8")
    assert Job.from_yaml("id: a\nkind: reminder\ntitle: t\nauto: true\n").auto == {}
    assert main(["run", "--dry-run"]) == 0 and "No auto jobs are due" in capsys.readouterr().out
    main(["edit", manual.id, "--at", "now"])
    capsys.readouterr()
    assert main(["run", "--dry-run"]) == 0 and manual.id in capsys.readouterr().out
    assert main(["edit", manual.id, "--no-auto"]) == 0 and store.find(manual.id).auto is None


def test_job_finished_by_claude_is_not_recorded_twice(tmp_path):
    repeat = add_auto(tmp_path, "SELFDONE", kind="repeat", cron="0 9 * * *", notes="SELFDONE")
    once = add_auto(tmp_path, "SELFDONE too", notes="SELFDONE")
    due_before = store.find(repeat.id)
    results = dict(r.split(": ", 1) for r in runner.run_once())
    assert results == {repeat.id: "already handled during the run", once.id: "already handled during the run"}
    assert store.find(once.id, include_done=True).notes.count("[") == 1
    after = store.find(repeat.id)
    assert "did the work" not in after.notes and after.notes.count("done by claude") == 1 and after.last_done is not None and after.due > due_before.due
