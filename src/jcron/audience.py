"""Who a shared job is for: named emails, and paths matched against CODEOWNERS."""

from __future__ import annotations

import re
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import pathspec
import yaml

from . import config, paths
from .model import Job
from .timeparse import fmt, now, to_local

TEAMS_CACHE_FOR = timedelta(days=1)
CODEOWNERS_PLACES = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")


def _git(root: Path, *args: str) -> str | None:
    try:
        result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def host_of(url: str) -> str | None:
    """The host in a git remote URL: https://host/o/r, ssh://git@host:22/o/r or git@host:o/r. None when it has none."""
    url = url.strip()
    match = re.match(r"[a-z][a-z0-9+.-]*://(?:[^@/]*@)?([^/:]+)", url, re.IGNORECASE)
    if match is None:
        match = re.match(r"(?:[^@/\\]+@)?([^/:\\]{2,}):", url)
    return match.group(1).lower() if match else None


def repo_host(root: Path) -> str | None:
    """The GitHub host of a checkout, from its origin remote."""
    out = _git(root, "remote", "get-url", "origin")
    return host_of(out) if out else None


def parse_codeowners(text: str) -> list[tuple[pathspec.PathSpec, list[str]]]:
    """The rules of a CODEOWNERS file, in file order: a path pattern and its owners."""
    rules = []
    for line in text.splitlines():
        parts = line.split("#", 1)[0].split()
        if parts:
            rules.append((pathspec.PathSpec.from_lines("gitignore", [parts[0]]), parts[1:]))
    return rules


def owners_of(rules: list[tuple[pathspec.PathSpec, list[str]]], file: str) -> list[str]:
    """The owners of a file. The last matching rule wins."""
    for spec, owners in reversed(rules):
        if spec.match_file(file):
            return owners
    return []


class Audience:
    """Decides which shared jobs of one checkout are for the current user.
    Things it could not find out (a missing handle, `gh` failing) are collected in `warnings`."""

    def __init__(self, root: Path | None):
        self.root = root
        self.warnings: list[str] = []
        self._email: str | None = None
        self._email_known = False
        self._host: str | None = None
        self._host_known = False
        self._handle: str | None = None
        self._handle_known = False
        self._teams_known: set[str] | None = None
        self._rules: list | None = None
        self._files: list[str] | None = None

    def visible(self, job: Job) -> bool:
        """Whether the job is for this user. A job with no audience is for everyone."""
        if not job.for_users and not job.owner_paths:
            return True
        return self._is_named(job.for_users or []) or self._owns(job.owner_paths or [])

    def _warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)

    # Named users

    def email(self) -> str | None:
        if not self._email_known:
            out = _git(self.root, "config", "user.email") if self.root else None
            self._email = out.strip().lower() if out and out.strip() else None
            self._email_known = True
        return self._email

    def _is_named(self, users: list[str]) -> bool:
        email = self.email()
        if email is None:
            self._warn("git user.email is not set, so jobs for named users cannot be matched to you")
            return False
        return email in {u.strip().lower() for u in users}

    # CODEOWNERS

    def _load_rules(self) -> list:
        if self._rules is None:
            self._rules = []
            for place in CODEOWNERS_PLACES:
                path = self.root / place if self.root else None
                if path is not None and path.is_file():
                    self._rules = parse_codeowners(path.read_text(encoding="utf-8", errors="replace"))
                    break
        return self._rules

    def _all_files(self) -> list[str]:
        if self._files is None:
            out = _git(self.root, "ls-files", "--cached", "--others", "--exclude-standard") if self.root else None
            self._files = out.splitlines() if out else []
        return self._files

    def _owns(self, patterns: list[str]) -> bool:
        rules = self._load_rules()
        if not patterns or not rules:
            return False
        spec = pathspec.PathSpec.from_lines("gitignore", patterns)
        return any(spec.match_file(f) and self._is_mine(owners_of(rules, f)) for f in self._all_files())

    def _is_mine(self, owners: list[str]) -> bool:
        for owner in owners:
            name = owner.lower()
            if name == self.email():
                return True
            if not name.startswith("@"):
                continue
            if "/" in name:
                if name[1:] in self._teams():
                    return True
            elif self._github_handle() is not None and name[1:] == self._github_handle().lower():
                return True
        return False

    def host(self) -> str | None:
        """The GitHub host from the origin remote. Handles and teams are looked up per host."""
        if not self._host_known:
            self._host = repo_host(self.root) if self.root else None
            self._host_known = True
            if self._host is None:
                self._warn("this repo has no origin remote with a host, so GitHub handles and teams cannot be matched")
        return self._host

    def _github_handle(self) -> str | None:
        if not self._handle_known:
            host = self.host()
            self._handle = config.github_handle(host) if host else None
            self._handle_known = True
            if self._handle is None and host:
                self._warn(f"your GitHub handle on {host} is not set, so CODEOWNERS entries for you cannot be matched; run `jcron setup`")
        return self._handle

    # Teams

    def _teams(self) -> set[str]:
        if self._teams_known is None:
            host = None if config.ignore_teams() else self.host()
            self._teams_known = self._load_teams(host) if host else set()
        return self._teams_known

    def _load_teams(self, host: str) -> set[str]:
        cache = paths.home() / "teams-cache.yaml"
        saved = _read_cache(cache, host)
        if saved is not None and now() - saved[0] < TEAMS_CACHE_FOR:
            return saved[1]
        found = _gh_teams(host)
        if found is not None:
            _write_cache(cache, host, found)
            return found
        if saved is not None:
            return saved[1]
        self._warn(
            f"could not read your teams on {host} (is `gh` installed? try `gh auth login --hostname {host}`, which needs read:org), "
            "so jobs owned by teams are hidden"
        )
        return set()


def _read_cache(path: Path, host: str) -> tuple[datetime, set[str]] | None:
    try:
        entry = yaml.safe_load(path.read_text(encoding="utf-8"))[host]
        return to_local(datetime.fromisoformat(str(entry["fetched"]))), {str(t).lower() for t in entry["teams"]}
    except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError):
        return None


def _write_cache(path: Path, host: str, teams: set[str]) -> None:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        data = None
    data = data if isinstance(data, dict) else {}
    data[host] = {"fetched": fmt(now()), "teams": sorted(teams)}
    paths.ensure()
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def _gh_teams(host: str) -> set[str] | None:
    """The teams of the logged-in GitHub user on a host as org/team, or None when `gh` cannot say."""
    try:
        result = subprocess.run(
            ["gh", "api", "--hostname", host, "user/teams", "--paginate", "--jq", '.[] | .organization.login + "/" + .slug'],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return {line.strip().lower() for line in result.stdout.splitlines() if line.strip()}
