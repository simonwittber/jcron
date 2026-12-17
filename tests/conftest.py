import sys

import pytest

from jcron import config, updates


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    # Tests never ask GitHub for the newest release.
    monkeypatch.setattr(updates, "fetch_latest", lambda: None)


@pytest.fixture(autouse=True)
def jcron_home(tmp_path, monkeypatch):
    home = tmp_path / "jcron"
    monkeypatch.setenv("JCRON_HOME", str(home))
    # Mark the weekly stale report as just done, far in the future, so it stays out of tests that are not about it.
    home.mkdir(parents=True)
    (home / "last-stale-report.txt").write_text("2100-01-01T00:00:00+00:00\n", encoding="utf-8")
    return home


FAKE_CLAUDE = '''
import os, pathlib, subprocess, sys, time
prompt = sys.stdin.read()
print("args: " + " ".join(sys.argv[1:]))
if "SELFDONE" in prompt:
    subprocess.run([sys.executable, "-m", "jcron", "done", os.environ["JCRON_JOB_ID"], "--notes", "done by claude"], check=True)
if "FAIL" in prompt:
    sys.exit(3)
if "ECHO" in prompt:
    print(prompt)
if "BARRIER" in prompt:
    folder = pathlib.Path(os.environ["JCRON_HOME"]) / "barrier"
    folder.mkdir(exist_ok=True)
    (folder / os.environ["JCRON_JOB_ID"]).write_text("here")
    for _ in range(100):
        if len(list(folder.iterdir())) >= 2:
            print("barrier ok")
            break
        time.sleep(0.05)
    else:
        print("barrier broken")
if "SLOW" in prompt:
    time.sleep(10)
if "Test this condition" in prompt:
    print("CONDITION: MET" if "GREEN" in prompt else "CONDITION: NOT MET" if "RED" in prompt else "unsure")
else:
    print("did the work")
'''




@pytest.fixture
def fake_claude(tmp_path):
    script = tmp_path / "fake_claude.py"
    script.write_text(FAKE_CLAUDE, encoding="utf-8")
    config.save(auto={"claude_command": [sys.executable, str(script)], "retry_minutes": 30})
