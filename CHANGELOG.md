# Changelog

All notable changes to jcron are listed here.
Each release on GitHub also has notes generated from its commits.

## 0.7.0 (2026-12-17)

### Added
- Jobs can wait for other jobs with `after`. A blocked job is not due until they are all done.
- A finished job keeps an `output`, which is passed to the jobs that waited for it.
- The `approval` job kind, with `jcron approve` and `jcron reject` and matching MCP tools.
- `jcron run --parallel N` runs several jobs at once.
- The MCP `add` tool takes `auto` and `after`. Jobs made during a run record their `parent` and `depth`, within `max_chain_depth` and `max_new_jobs`.
- `due` and the session-start hook report jobs that wait for a cancelled, expired or missing job.

### Changed
- `jcron run` looks for due jobs again after each round, so a met check and the jobs waiting on it run in the same pass.
- Unattended runs are denied the jcron tools `done`, `check`, `claim`, `release`, `snooze`, `approve` and `reject`.

## 0.6.0 (2026-12-17)

### Added
- `jcron run` does due jobs marked `--auto` without a session, using a headless `claude -p`. `--loop` keeps running, and `--dry-run` lists what would run.
- `auto` settings in `config.yaml` (allowed tools, turn limit, timeout, retry delay, model), which a job can override.
- Run output is saved in `~/.jcron/runs/`, with one line per run in `log.txt`.

## 0.5.2 (2026-12-17)

### Changed
- The due-jobs report tells the model to mention each job once and not list it again later in the session.

## 0.5.1 (2026-12-08)

### Changed
- GitHub handles and teams are looked up per host, taken from the repo's `origin` remote, so GitHub Enterprise hosts work. `gh` is called with `--hostname`.
- `jcron setup` offers the current repo's host or asks for one (default `github.com`), and takes `--host`. Handles are saved by host in `config.yaml` (`github_handles`). The 0.5.0 `github_handle` still counts as the github.com handle.
- The teams cache is kept per host. An old cache file is refetched.
- Warnings name the host, and a repo with no `origin` remote warns that handles and teams cannot be matched.

## 0.5.0 (2026-12-08)

### Added
- Once a day, session start checks GitHub for a newer release and tells the user to run `jcron update`. `check_updates: false` in `config.yaml` turns it off.
- `jcron update` stops the running jcron MCP servers and reinstalls the newest release from GitHub. On Windows the reinstall runs in the background and logs to `~/.jcron/update.log`.
- New dependency: `psutil`.

## 0.4.0 (2026-12-08)

### Added
- Shared jobs have an audience: `--for` (emails) and `--paths` (matched against CODEOWNERS, with team support through `gh`). New shared jobs must have one, and the creator must be in it. Jobs for other people are hidden.
- `jcron setup` saves your GitHub handle. `~/.jcron/config.yaml` also has `ignore_teams`.
- The hook announces each job at most once a day.
- New dependency: `pathspec`.

## 0.3.0 (2026-11-23)

### Added
- Shared jobs: `jcron add --shared` (and `shared=true` on the MCP `add` tool) saves a job in the repo's `.jcron/` folder, to be committed with the branch so another dev can pick it up.
- A finished shared job keeps its file. Session start lists it as ready to delete, once the user has committed the done state.

## 0.2.0 (2026-11-16)

### Changed
- Jobs belong to a git repo: its main checkout, worktrees, branches and subfolders. Outside git, a job belongs to its exact folder.
- The hook and `due` list only the current repo's jobs and TODOs. Sessions in other repos are no longer told about them.
- Jobs record the repo they were added in (`repo`). Older jobs without it are matched through their folder.

### Added
- A weekly cleanup report at session start lists stale jobs from every repo: folder gone, branch gone, more than 14 days overdue, or an expired TODO. The user decides what to do with each one.
- `jcron due --all`, and `all_folders` on the MCP `due` tool, list due jobs from every repo and folder.

### Fixed
- A broken job file now gives a one-line error naming the file, instead of a traceback.
- Job ids may only contain letters, digits, `_` and `-`, so an id can no longer point at a file outside `~/.jcron/`.
- A check job's interval (`every`) must be longer than zero.

## 0.1.0 (2026-10-06)

### Added
- Reminders, repeating tasks and condition checks that LLM sessions pick up later.
- Jobs stored as YAML files in `~/.jcron/`, with a CLI, an MCP server and a session-start hook.
- Sessions ask the user before claiming a due job.
- TODOs: a job kind with no due time, tied to a folder (or global) and its git branch, expiring after 30 days by default.
- Session start lists TODOs for the current folder and warns about ones expiring soon or already expired.
- `todos` MCP tool, `jcron todos` command, and `jcron add todo --global`.
- A message starting with "todo:" asks the session to add a TODO.
- Release workflow: pushing a `v*` tag builds the package and creates a GitHub release.
