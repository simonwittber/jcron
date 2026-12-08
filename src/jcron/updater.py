"""The `jcron update` command: stop the MCP servers and reinstall from GitHub."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

import psutil

from . import paths, procs, updates
from .store import JcronError


def reinstall_command(tag: str) -> list[str]:
    uv = shutil.which("uv")
    if uv is None:
        raise JcronError("uv is not installed, so jcron cannot reinstall itself")
    return [uv, "tool", "install", "--reinstall", "--force", f"{updates.INSTALL_URL}@{tag}"]


def _own_launchers() -> list[int]:
    """The ids of this process and, when jcron.exe started it, that launcher.
    Windows locks both files, so the reinstall has to wait until they are gone."""
    ids = [os.getpid()]
    try:
        parent = psutil.Process(os.getppid())
        if parent.name().lower().startswith("jcron"):
            ids.append(parent.pid)
    except psutil.Error:
        pass
    return ids


def reinstall(tag: str) -> str:
    """Run the reinstall. Returns a line telling the user what happened."""
    command = reinstall_command(tag)
    if sys.platform != "win32":
        subprocess.run(command, check=True)
        return f"Reinstalled jcron {tag}."
    # Windows cannot replace jcron.exe while this command runs, so a helper waits for it to exit first.
    # Claude Code restarts MCP servers on its own, so the helper stops any that came back just before it installs.
    log = paths.home() / "update.log"
    wait = ",".join(str(i) for i in _own_launchers())
    quoted = " ".join("'" + part.replace("'", "''") + "'" for part in command)
    stop_servers = (
        r"Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'jcron\S*\s+mcp\W*$' } "
        "| ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    script = f"Wait-Process -Id {wait} -ErrorAction SilentlyContinue; {stop_servers}; & {quoted} *>&1 | Out-File -Encoding utf8 '{log}'"
    # DETACHED_PROCESS is left out on purpose: PowerShell does not start with it.
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    subprocess.Popen(["powershell", "-NoProfile", "-Command", script], creationflags=flags, close_fds=True)
    return f"Reinstalling jcron {tag} in the background. Its output goes to {log}."


def run(confirm) -> str:
    """Update to the newest release. `confirm` is asked once, before anything is stopped."""
    tag = updates.latest(force=True)
    if tag is None:
        raise JcronError("could not reach GitHub to look for a new release")
    if updates.parse(tag) <= updates.parse(updates.installed()):
        return f"jcron {updates.installed()} is up to date."
    servers = procs.mcp_servers()
    question = (
        f"Update jcron {updates.installed()} to {tag}?\n"
        f"This stops {len(servers)} running jcron MCP server(s), in every Claude Code session.\n"
        "Those sessions lose their jcron tools until Claude Code is restarted.\n"
    )
    if not confirm(question):
        return "Nothing changed."
    procs.stop(servers)
    return f"{reinstall(tag)}\nRestart Claude Code to use the new version."
