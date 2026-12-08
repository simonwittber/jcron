"""Finds and stops the running jcron MCP servers."""

from __future__ import annotations

import re

import psutil

# `jcron mcp`, also as `jcron.exe mcp` or inside a cmd wrapper such as: cmd /c "jcron^ mcp".
_MCP_COMMAND = re.compile(r'jcron(\.exe)?["^]*\s+mcp["]*\s*$', re.IGNORECASE)


def mcp_servers() -> list[psutil.Process]:
    """Every running jcron MCP server process, from all Claude Code sessions."""
    found = []
    for process in psutil.process_iter(["cmdline"]):
        command = " ".join(process.info["cmdline"] or [])
        if _MCP_COMMAND.search(command):
            found.append(process)
    return found


def stop(processes: list[psutil.Process]) -> None:
    """Stop the processes, and force-stop any that do not end within a few seconds."""
    for process in processes:
        try:
            process.terminate()
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs(processes, timeout=5)
    for process in alive:
        try:
            process.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(alive, timeout=5)
