import json
from datetime import datetime, timedelta

import pytest

from jcron import config, hook, procs, updater, updates
from jcron.store import JcronError
from jcron.timeparse import to_local

T0 = to_local(datetime(2026, 12, 8, 9, 0, 0))
START = json.dumps({"session_id": "s", "hook_event_name": "SessionStart"})


@pytest.fixture
def release(monkeypatch):
    """Pretend 0.5.0 is installed and GitHub's newest release is whatever the test sets."""
    state = {"tag": "v0.6.0", "calls": 0}

    def fetch():
        state["calls"] += 1
        return state["tag"]

    monkeypatch.setattr(updates, "fetch_latest", fetch)
    monkeypatch.setattr(updates, "installed", lambda: "0.5.0")
    return state


def test_versions_compare_as_numbers():
    assert updates.parse("v0.10.0") > updates.parse("0.9.0")
    assert updates.parse("v1.0.0") > updates.parse("0.99.9")


def test_latest_is_checked_once_a_day_and_failures_count_as_a_check(release):
    assert updates.newer(T0) == "v0.6.0" and updates.newer(T0 + timedelta(hours=1)) == "v0.6.0"
    assert release["calls"] == 1
    release["tag"] = None
    # An offline day keeps the last known release and is not retried until tomorrow.
    assert updates.newer(T0 + timedelta(days=1)) == "v0.6.0" and updates.newer(T0 + timedelta(days=1, hours=1)) == "v0.6.0"
    assert release["calls"] == 2
    release["tag"] = "v0.5.0"
    assert updates.newer(T0 + timedelta(days=2)) is None


def test_hook_mentions_a_new_release_once_a_day_and_can_be_turned_off(release):
    first = hook.run(START, T0)
    assert "v0.6.0 is available" in first and "jcron update" in first
    assert hook.run(START, T0 + timedelta(hours=1)) == ""
    assert "v0.6.0" in hook.run(START, T0 + timedelta(days=1))
    config.save(check_updates=False)
    assert hook.run(START, T0 + timedelta(days=2)) == ""


def test_update_stops_servers_and_reinstalls_only_after_confirmation(release, monkeypatch):
    servers = ["a", "b"]
    steps = []
    monkeypatch.setattr(procs, "mcp_servers", lambda: servers)
    monkeypatch.setattr(procs, "stop", lambda found: steps.append(("stop", found)))
    monkeypatch.setattr(updater, "reinstall", lambda tag: steps.append(("reinstall", tag)) or "Reinstalled.")
    asked = []
    assert updater.run(lambda q: asked.append(q) or False) == "Nothing changed."
    assert steps == [] and "0.5.0 to v0.6.0" in asked[0] and "stops 2 running" in asked[0]
    assert "Reinstalled." in updater.run(lambda q: True)
    assert steps == [("stop", servers), ("reinstall", "v0.6.0")]


def test_update_reports_up_to_date_and_unreachable_github(release, monkeypatch):
    monkeypatch.setattr(procs, "mcp_servers", lambda: pytest.fail("nothing should be stopped"))
    release["tag"] = "v0.5.0"
    assert "up to date" in updater.run(lambda q: True)
    release["tag"] = None
    with pytest.raises(JcronError, match="could not reach GitHub"):
        updater.run(lambda q: True)


def test_reinstall_command_installs_the_tag_from_github():
    command = updater.reinstall_command("v0.6.0")
    assert command[1:5] == ["tool", "install", "--reinstall", "--force"]
    assert command[-1] == "git+https://github.com/simonwittber/jcron@v0.6.0"


def test_mcp_servers_are_found_by_their_command_line(monkeypatch):
    class Fake:
        def __init__(self, cmdline):
            self.info = {"cmdline": cmdline}

    commands = [
        ["C:/Users/x/.local/bin/jcron.exe", "mcp"],
        ["python.exe", "C:/Users/x/.local/bin/jcron.exe", "mcp"],
        ["C:/WINDOWS/system32/cmd.exe", "/d", "/s", "/c", '"jcron^ mcp"'],
        ["jcron", "update"],
        ["jcron", "due", "--hook"],
        ["python.exe", "other.py"],
        None,
    ]
    monkeypatch.setattr(procs.psutil, "process_iter", lambda attrs: [Fake(c) for c in commands])
    assert [p.info["cmdline"] for p in procs.mcp_servers()] == commands[:3]
