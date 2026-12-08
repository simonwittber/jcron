"""The user's settings, kept in ~/.jcron/config.yaml."""

from __future__ import annotations

import yaml

from . import paths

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


def github_handle(ask: bool = False) -> str | None:
    """The GitHub handle without the @. With `ask` (or when a person is at the command line), asks for it when missing."""
    handle = load().get("github_handle")
    if handle:
        return str(handle).lstrip("@")
    if ask or interactive:
        return ask_handle()
    return None


def ask_handle() -> str | None:
    answer = input("Your GitHub handle (used to match CODEOWNERS entries): ").strip().lstrip("@")
    if answer:
        save(github_handle=answer)
    return answer or None
