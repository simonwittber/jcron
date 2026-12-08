import json
import subprocess
from datetime import datetime

import pytest
import yaml

from jcron import announced, audience, config, display, hook, store
from jcron.model import Job
from jcron.store import JcronError
from jcron.timeparse import to_local

from test_shared import T0, add_shared, git, ids, repo  # noqa: F401

CODEOWNERS = """\
# physics code
/Runtime/Physics/  @alice @org/physics
/docs/             bob@x.com
"""


@pytest.fixture
def owned(repo):  # noqa: F811
    main = repo / "proj"
    (main / ".github").mkdir()
    (main / ".github" / "CODEOWNERS").write_text(CODEOWNERS, encoding="utf-8")
    (main / "Runtime" / "Physics").mkdir(parents=True)
    (main / "Runtime" / "Physics" / "Body.cs").write_text("x", encoding="utf-8")
    (main / "docs").mkdir()
    (main / "docs" / "a.md").write_text("x", encoding="utf-8")
    return repo


def write_job(repo, name, **fields):
    """A shared job written the way another dev's checkout would bring it."""
    folder = repo / "proj" / ".jcron"
    folder.mkdir(exist_ok=True)
    data = {"id": name, "kind": "reminder", "title": name, "due": T0.isoformat(), **fields}
    (folder / f"{name}.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")


def due_ids(repo):
    return sorted(ids(store.due_jobs(T0, str(repo / "proj"))))


def test_audience_fields_round_trip_through_yaml(repo):  # noqa: F811
    job = add_shared(repo, for_users=["me@x.com"], owner_paths=["a/**"])
    text = job.path.read_text(encoding="utf-8")
    assert "for:" in text and "paths:" in text and "for_users" not in text
    loaded = Job.from_yaml(text)
    assert loaded.for_users == ["me@x.com"] and loaded.owner_paths == ["a/**"]


def test_add_needs_an_audience_that_includes_the_creator(repo):  # noqa: F811
    with pytest.raises(JcronError, match="needs an audience"):
        add_shared(repo, for_users=None)
    with pytest.raises(JcronError, match="only apply to shared"):
        store.add("reminder", "x", at=T0, base=T0, folder=str(repo / "proj"), for_users=["me@x.com"])
    with pytest.raises(JcronError, match="not in this job's audience"):
        add_shared(repo, for_users=["other@x.com"])
    assert not (repo / "proj" / ".jcron").exists()


def test_named_users_are_matched_by_git_email_and_others_are_hidden(repo):  # noqa: F811
    write_job(repo, "mine", **{"for": ["ME@x.com", "z@x.com"]})
    write_job(repo, "theirs", **{"for": ["z@x.com"]})
    write_job(repo, "everyone")
    assert due_ids(repo) == ["everyone", "mine"]
    # The same filter hides the job from list, show and the todo list.
    assert sorted(ids(store.list_jobs(at=T0))) == ["everyone", "mine"]
    with pytest.raises(JcronError, match="no job"):
        store.find("theirs")
    assert store.find("mine").id == "mine"


def test_codeowners_paths_match_handle_email_and_teams(owned, monkeypatch):
    monkeypatch.setattr(audience, "_gh_teams", lambda: {"org/physics"})
    config.save(github_handle="nobody")
    write_job(owned, "physics", paths=["Runtime/**"])
    write_job(owned, "docs", paths=["docs/**"])
    write_job(owned, "unowned", paths=["elsewhere/**"])
    # Team membership covers physics; docs belongs to bob; nothing owns elsewhere.
    assert due_ids(owned) == ["physics"]
    git(owned / "proj", "config", "user.email", "bob@x.com")
    config.save(ignore_teams=True)
    assert due_ids(owned) == ["docs"]


def test_codeowners_handle_match_and_ignore_teams(owned, monkeypatch):
    calls = []
    monkeypatch.setattr(audience, "_gh_teams", lambda: calls.append(1) or {"org/physics"})
    write_job(owned, "physics", paths=["Runtime/**"])
    config.save(github_handle="@Alice", ignore_teams=True)
    assert due_ids(owned) == ["physics"] and calls == []
    config.save(github_handle="zed", ignore_teams=True)
    assert due_ids(owned) == [] and calls == []


def test_missing_handle_and_failing_gh_warn_and_hide(owned, monkeypatch):
    monkeypatch.setattr(audience, "_gh_teams", lambda: None)
    write_job(owned, "physics", paths=["Runtime/**"])
    here = store.Here(str(owned / "proj"))
    assert store.due_jobs(T0, here) == []
    text = display.warning_report(here.audience.warnings)
    assert "GitHub handle is not set" in text and "could not read your GitHub teams" in text


def test_teams_are_cached_for_a_day(owned, monkeypatch):
    calls = []
    monkeypatch.setattr(audience, "_gh_teams", lambda: calls.append(1) or {"org/physics"})
    write_job(owned, "physics", paths=["Runtime/**"])
    assert due_ids(owned) == ["physics"] and due_ids(owned) == ["physics"]
    assert len(calls) == 1
    monkeypatch.setattr(audience, "_gh_teams", lambda: None)
    cache = store.paths.home() / "teams-cache.yaml"
    data = yaml.safe_load(cache.read_text(encoding="utf-8"))
    data["fetched"] = "2000-01-01T00:00:00+00:00"
    cache.write_text(yaml.safe_dump(data), encoding="utf-8")
    # Stale cache is still used when gh fails.
    assert due_ids(owned) == ["physics"]


def test_jobs_are_announced_once_a_day(repo):  # noqa: F811
    job = add_shared(repo)
    event = json.dumps({"session_id": "s", "hook_event_name": "SessionStart", "cwd": str(repo / "proj")})
    assert job.id in hook.run(event, T0)
    again = json.dumps({"session_id": "t", "hook_event_name": "SessionStart", "cwd": str(repo / "proj")})
    assert hook.run(again, T0) == ""
    # `due` on request still lists it, and the next day it is announced again.
    assert ids(store.due_jobs(T0, str(repo / "proj"))) == [job.id]
    third = json.dumps({"session_id": "u", "hook_event_name": "SessionStart", "cwd": str(repo / "proj")})
    assert job.id in hook.run(third, to_local(datetime(2026, 10, 7, 9, 0)))
    assert list(yaml.safe_load((store.paths.home() / "announced.yaml").read_text(encoding="utf-8")).values()) == ["2026-10-07"]


def test_codeowners_rule_order_last_match_wins():
    rules = audience.parse_codeowners("* @a\n/src/ @b # note\n/src/gen/\n")
    assert audience.owners_of(rules, "README.md") == ["@a"]
    assert audience.owners_of(rules, "src/x.cs") == ["@b"]
    assert audience.owners_of(rules, "src/gen/y.cs") == []
