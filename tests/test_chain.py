from datetime import timedelta

import pytest

from jcron import display, paths, runner, store
from jcron.cli import main
from jcron.store import JcronError
from jcron.timeparse import now

pytestmark = pytest.mark.usefixtures("fake_claude")


def add(tmp_path, title, kind="reminder", **kw):
    options = dict(at=now(), folder=str(tmp_path))
    options.update(kw)
    return store.add(kind, title, **options)


def due_ids():
    return [j.id for j in store.due_jobs(now())]


def test_job_waits_for_the_jobs_it_depends_on(tmp_path):
    first = add(tmp_path, "First")
    second = add(tmp_path, "Second", after=[first.id[:8]])
    assert second.after == [first.id]
    assert due_ids() == [first.id]
    line = display.line(store.find(second.id), now())
    assert "[blocked]" in line and f"waiting for: {first.id} (waiting)" in line
    store.done(first.id)
    assert due_ids() == [second.id]
    assert "waiting for" not in display.line(store.find(second.id), now())


def test_dependency_rules(tmp_path):
    first = add(tmp_path, "First")
    second = add(tmp_path, "Second", after=[first.id])
    repeating = add(tmp_path, "Repeats", kind="repeat", cron="0 9 * * *")
    with pytest.raises(JcronError, match="repeats"):
        add(tmp_path, "Third", after=[repeating.id])
    with pytest.raises(JcronError, match="no job with id"):
        add(tmp_path, "Third", after=["nothing-here"])
    with pytest.raises(JcronError, match="loop"):
        store.edit(first.id, after=[second.id])
    store.edit(second.id, after=[])
    assert store.find(second.id).after is None and second.id in due_ids()


def test_cancelled_upstream_leaves_the_job_waiting_for_the_user(tmp_path):
    first = add(tmp_path, "First")
    second = add(tmp_path, "Second", after=[first.id])
    store.cancel(first.id)
    assert due_ids() == []
    stuck = store.stuck_jobs(str(tmp_path))
    assert [j.id for j in stuck] == [second.id]
    report = display.stuck_report(stuck)
    assert f"waiting for {first.id} (cancelled)" in report
    store.edit(second.id, after=[])
    assert store.stuck_jobs() == [] and due_ids() == [second.id]


def test_output_is_passed_to_the_job_that_waits(tmp_path):
    first = add(tmp_path, "Produce", auto={}, notes="make a list")
    second = add(tmp_path, "Consume ECHO", auto={}, after=[first.id])
    assert runner.run_once() == [f"{first.id}: done", f"{second.id}: done"]
    assert "did the work" in store.find(first.id, include_done=True).output
    echoed = next(paths.runs_dir().glob(f"{second.id}-*.txt")).read_text(encoding="utf-8")
    assert f"Results from earlier jobs:\nResult of {first.id} (Produce):\nargs: " in echoed


def test_output_set_by_done_and_trimmed(tmp_path):
    job = add(tmp_path, "Manual")
    store.done(job.id, "ok", output="by hand")
    assert store.find(job.id, include_done=True).output == "by hand"
    assert runner._trim("x" * 20, 5) == "..." + "x" * 5


def test_approval_waits_for_a_person(tmp_path, capsys):
    with pytest.raises(JcronError, match="needs notes"):
        add(tmp_path, "Ship?", kind="approval")
    with pytest.raises(JcronError, match="cannot run automatically"):
        add(tmp_path, "Ship?", kind="approval", notes="ok?", auto={})
    ask = add(tmp_path, "Ship it?", kind="approval", notes="Shall we ship build 42?")
    after = add(tmp_path, "Ship", auto={}, after=[ask.id])
    other = add(tmp_path, "Other approval", kind="approval", notes="Second question")
    follow = add(tmp_path, "Follow", auto={}, after=[other.id])
    assert "needs the user's approval" in display.due_report(store.due_jobs(now()), now())
    assert runner.run_once() == []
    assert store.approve(ask.id[:6], "yes").status == "done"
    assert runner.run_once() == [f"{after.id}: done"]
    assert store.reject(other.id, "no").status == "cancelled"
    assert runner.run_once() == []
    assert [j.id for j in store.stuck_jobs()] == [follow.id]
    plain = add(tmp_path, "Plain")
    with pytest.raises(JcronError, match="not an approval"):
        store.approve(plain.id)
    assert main(["approve", ask.id]) == 1


def test_runs_make_follow_up_jobs_within_limits(tmp_path, monkeypatch):
    root = add(tmp_path, "Root", auto={})
    monkeypatch.setenv("JCRON_JOB_ID", root.id)
    from jcron import mcp_server as m

    for n in range(5):
        m.add("reminder", f"Child {n}", at="now", folder=str(tmp_path), auto=True, after=[root.id])
    child = next(j for j in store.list_jobs() if j.title == "Child 0")
    assert (child.parent, child.depth, child.auto, child.after) == (root.id, 1, {}, [root.id])
    with pytest.raises(Exception, match="at most 5 new jobs"):
        m.add("reminder", "Child 5", at="now", folder=str(tmp_path))
    monkeypatch.setenv("JCRON_JOB_ID", child.id)
    grandchild = store.add("reminder", "Grandchild", at=now(), parent=child.id)
    deep = store.add("reminder", "Deep", at=now(), parent=grandchild.id)
    assert (grandchild.depth, deep.depth) == (2, 3)
    with pytest.raises(ValueError, match="at most 3 deep"):
        store.add("reminder", "Too deep", at=now(), parent=deep.id)


def test_parallel_runs_overlap(tmp_path):
    jobs = [add(tmp_path, f"Job {n} BARRIER", auto={}) for n in range(2)]
    assert sorted(runner.run_once(parallel=2)) == sorted(f"{j.id}: done" for j in jobs)
    for job in jobs:
        assert "barrier ok" in store.find(job.id, include_done=True).output
    assert main(["run", "--parallel", "0"]) == 1
