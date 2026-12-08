"""The user's settings, kept in ~/.jcron/config.yaml."""

from __future__ import annotations

import yaml

from . import paths

DEFAULT_HOST = "github.com"

# Set by the command line when a person can answer a question.
interactive = False


def _file():
    return paths.home() / "config.yaml"


def load() -> dict:
    try:
        data = yaml.safe_load(_file().read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def save(**values) -> None:
    data = load()
    data.update(values)
    paths.ensure()
    _file().write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def ignore_teams() -> bool:
    return load().get("ignore_teams") is True


def check_updates() -> bool:
    return load().get("check_updates") is not False


def handles() -> dict[str, str]:
    """The saved GitHub handles by host. The single `github_handle` of 0.5.0 counts as the github.com handle."""
    data = load()
    found = {}
    if data.get("github_handle"):
        found[DEFAULT_HOST] = str(data["github_handle"]).lstrip("@")
    saved = data.get("github_handles")
    if isinstance(saved, dict):
        found.update({str(host).lower(): str(h).lstrip("@") for host, h in saved.items() if h})
    return found


def saved_handle(host: str) -> str | None:
    return handles().get(host.lower())


def github_handle(host: str, ask: bool = False) -> str | None:
    """The GitHub handle on a host, without the @. When missing and a person is at the command line (or `ask`), asks for it."""
    handle = saved_handle(host)
    if handle or not (ask or interactive):
        return handle
    return ask_handle(host)


def ask_handle(host: str) -> str | None:
    answer = input(f"Your GitHub handle on {host} (used to match CODEOWNERS entries): ").strip().lstrip("@")
    if answer:
        save(github_handles={**load().get("github_handles", {}), host.lower(): answer})
    return answer or None
