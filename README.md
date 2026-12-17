# jcron

Scheduling for agent sessions: work that waits for your next session, in whichever tool you open.

jcron lets an LLM schedule reminders, repeating tasks, condition checks, approvals and TODOs, then pick them up in a later session.
Jobs are plain YAML files in `~/.jcron/`, so people can read and edit them too.
Jobs you mark `--auto` can also run on their own: `jcron run` starts a headless Claude when they fall due, and jobs can wait for each other and pass results along.

## Why

Most coding work now happens inside an agent tool such as Claude Code or opencode.
Sessions are short, several run side by side, and each one starts with no memory of the others.
Follow-up work gets lost between them: "check CI tomorrow", "delete the branch once PR 42 merges", "write the standup notes every weekday".

Other schedulers belong to one place.
A calendar or phone reminder tells you, not the agent.
Chat app tasks stay in that app.
Cloud routines start a fresh, unattended agent run.
Scheduled prompts inside a session end when the session closes.

jcron jobs live outside every session and every tool:

- **Across sessions:** a job added today shows up in whichever session you open when it falls due.
- **Across tools:** any tool that supports MCP can read and act on the same jobs.
- **With the right tools at hand:** the session that picks up "check whether PR 42 is merged" can run `gh` itself, then do the follow-up work.
- **Scoped to your work:** each job belongs to a git repo, so a session only hears about jobs for the repo it is in. Other sessions stay undisturbed.
- **You stay in charge:** a session tells you what is due and asks before taking a job on. Only jobs you mark `--auto` run without asking, and `approval` jobs stop a chain until you answer.

By default there is no background process.
A Claude Code hook reports due jobs before each prompt, and an MCP server gives the LLM tools to act on them.
If you want jobs to run without a session, start `jcron run` yourself (see [Unattended jobs](#unattended-jobs)).

What jcron does not do:

- Nothing runs while no session is open and `jcron run` is not running. A job waits until you next start a session.
- It does not run jobs on other machines. Jobs live on one machine, in `~/.jcron/`.
- It does not decide for you. Unattended runs use only the tools you list in the config, and a person answers every approval.

## Where jobs belong

- A job belongs to the git repo it was added in: the main checkout, all its worktrees, every branch and every subfolder.
- Outside git, a job belongs to its exact folder only.
- The folder and branch a job was added from are recorded and shown, for information only.
- The hook and `due` list only the jobs for the repo the session is in. Jobs for other repos stay silent.
- Global TODOs show in every session.
- `jcron list` and `jcron due --all` still show everything.

## Shared jobs

Some jobs belong to a branch, not to one person, and another dev may pick them up later.
Add one with `--shared` (or `shared=true` on the MCP `add` tool) and it is saved in the repo's `.jcron/` folder instead of `~/.jcron/`.

- You commit the file with the branch. Anyone who checks out the branch sees the job when it is due.
- A shared job is listed only for the checkout that holds the file. Each worktree has its own.
- It does not record the folder or repo, since those are paths on one machine.
- There is no claim for a shared job. The session tells you what is due and asks before working on it.
- `done` marks the file as done and keeps it. You commit that change, so the other dev sees it is finished.
- At session start, finished shared jobs are listed as ready to delete. Once the done state is committed, delete the file and commit that.
- jcron and the LLM never commit. You do.
- Shared check jobs do not expire on their own. Cancel one that is no longer needed.

### Who sees a shared job

A shared job must say who it is for, with `--for` (emails), `--paths` (path patterns), or both:

```
jcron add reminder "Review the solver" --at "in 3 days" --shared --for alice@corp.com bob@corp.com
jcron add todo "Retune the broadphase" --shared --paths "Runtime/Physics/**"
```

- A person sees the job when either field matches them. A job with no audience (from 0.3.0) shows to everyone.
- `--for` is matched against `git config user.email`.
- `--paths` is matched against the repo's CODEOWNERS file (`.github/`, the root or `docs/`). The job is for the owners of the files the patterns match. The last matching CODEOWNERS rule wins.
- CODEOWNERS entries can be a GitHub handle, an email or a team (`@org/team`). Handles and teams are looked up per GitHub host, taken from the repo's `origin` remote, so GitHub Enterprise hosts work.
Your handle comes from `jcron setup`, which `install-hook` also runs. It offers the current repo's host, or asks for one (default `github.com`). `jcron setup --host <host>` sets one directly.
A command line session asks for a missing handle.
- Teams are read with `gh api --hostname <host> user/teams` and cached for a day per host in `~/.jcron/teams-cache.yaml`. `gh` must be logged in to that host with `read:org` (`gh auth login --hostname <host>`).
- If `gh` fails and there is no cache, team-only jobs stay hidden and a warning names the host. A repo with no `origin` remote cannot match handles or teams.
- Set `ignore_teams: true` in `~/.jcron/config.yaml` to skip team lookups.
- Jobs for other people are hidden from `due`, `list`, `show`, `todos` and the hook.
- `add` fails if you are not in the audience, since you would never see the job.

## Once a day

The hook announces each job at most once a day, for every kind of job, TODOs and finished shared jobs included.
A job that is still due the next day is announced again.
`jcron due` and the MCP `due` tool always show the full list.

## Updates

Once a day, the first session start checks GitHub for a newer jcron release (one call to the public releases API, no login).
If there is one, the LLM tells you and suggests `jcron update`. It never runs the update itself.

`jcron update` shows the version change, stops every running jcron MCP server (in all Claude Code sessions), and reinstalls the release from GitHub with `uv tool install`.
Restart Claude Code afterwards. On Windows the reinstall runs in the background after the command exits, and its output goes to `~/.jcron/update.log`.
Set `check_updates: false` in `~/.jcron/config.yaml` to stop the daily check.

## Weekly cleanup

Jobs that only show in their own repo can be forgotten, so once a week jcron lists the stale ones from every repo and folder.
The first session start more than 7 days after the last report shows the list, wherever that session is.
A job is stale when:

- its folder is gone,
- its branch is gone, both locally and as a remote-tracking branch (no network is used),
- it is more than 14 days overdue, or was claimed more than 14 days ago and never finished,
- or it is an expired TODO.

The LLM shows you the list and asks about each job: cancel it, edit it, or keep it.
Nothing changes without your answer. A report you ignore still counts, so the next one comes a week later.

## How a due job is handled

1. The hook (or a `due` call) lists this repo's jobs whose time has come.
2. The LLM tells you about each one, reading its notes with `show`, and asks whether to take it on now.
3. Only if you say yes does it `claim` the job. The claim stops other open sessions from taking the same job.
4. When the work is finished, it calls `done`. A repeat job moves to its next run.
5. If you say not now, it can `snooze` the job, or leave it for another session.

Check jobs are the exception for step 2: the LLM tests the condition without asking, since testing changes nothing.
Once the condition is met, the job becomes a normal task and the LLM asks before acting on it.

Three more cases:

- **Blocked jobs** (they wait for other jobs with `after`) are not due, so they are not listed until the jobs they wait for are done.
- **Approval jobs** are listed as due. The LLM shows you the question and calls `approve` or `reject` only after you answer.
- **Auto jobs** are normally done by `jcron run` before any session sees them. Sessions leave a job claimed by `auto-<pid>` alone.

## Install

jcron needs Python 3.11 or newer.

```
uv tool install git+https://github.com/simonwittber/jcron
```

This puts the `jcron` command on your PATH.
From a clone of this repo, `uv tool install .` or `pip install .` works too.
To work on jcron, use an editable install: `uv tool install --editable .`. Code changes then apply to the next command you start.
On Windows, stop running `jcron.exe` processes (MCP servers and `jcron run`) before reinstalling, or `uv` cannot replace the file.

## Set up Claude Code

Register the MCP server for all projects:

```
claude mcp add --scope user jcron jcron mcp
```

Check it with `claude mcp get jcron`: the command should be `jcron` with the argument `mcp`.
On Windows PowerShell, avoid writing `claude mcp add ... -- jcron mcp`. PowerShell can drop the `--` and the arguments after it, which registers the server with no arguments.

Add the hook that reports due jobs (it shows the change and asks before writing `~/.claude/settings.json`):

```
jcron install-hook
```

The hook runs `jcron due --hook` on `SessionStart` and `UserPromptSubmit`.
It reads local files and asks git which repo the session is in. It runs in a fraction of a second, and prints nothing when no new jobs are due for this repo.
Each due job is reported once per session, and again after a session start, resume or compaction.
When something is due, you see a one-line summary in the terminal straight away, and the LLM gets the full list.

## Set up opencode

Add the MCP server to `~/.config/opencode/opencode.json` (or `opencode.json` in a project):

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "jcron": {
      "type": "local",
      "command": ["jcron", "mcp"],
      "enabled": true
    }
  }
}
```

There is no hook for opencode yet.
The server instructions tell the model to call `due` at the start of a session, but nothing reminds it later in the session.
Ask "anything due in jcron?" to check by hand.

## Job kinds

- **reminder:** due once, at a set time.
- **repeat:** due on a cron rule, such as `0 9 * * 1-5` (9am on weekdays). Finishing one run schedules the next.
- **check:** a plain-text condition, such as "PR 42 is merged", checked on an interval. The LLM tests the condition with its own tools and reports back. Once the condition is met, the job becomes a normal due task.
- **todo:** something to do some time, with no due time. It belongs to a folder, or is global. It expires after 30 days unless you give another time.
- **approval:** a question for you, in its notes, such as "Ship build 42 to staging?". It never runs Claude. You answer with `jcron approve` or `jcron reject`, and jobs that wait for it follow your answer.

Any job except an approval, a TODO or a shared job can be `--auto`.
Any job except a shared job can wait for other jobs with `--after`.

## TODOs

Start a message with `todo:` and the LLM adds a TODO, for example:

```
todo: the hook test is flaky on Windows, look into it
todo: global, renew the code signing cert
```

- The LLM writes the title and notes from the conversation, so a later session knows what to do and why.
- A TODO belongs to the current repo, like any job (see [Where jobs belong](#where-jobs-belong)). It is global only when your wording says so, and then it shows in every folder.
- The git branch is always recorded, for context.
- At session start, the hook (or a `due` call) lists TODOs for the current repo, and global ones. With more than 3, it shows a count and the LLM asks whether to list them.
- TODOs that expire within 3 days are always listed, with a warning. The LLM offers to extend them.
- An expired TODO is never removed on its own. It is listed every session until you confirm, then the LLM cancels it (or extends it).
- Working on a TODO follows the same steps as any job: the LLM asks before claiming it.

## Commands

```
jcron add reminder "Look at CI" --at "tomorrow 9am" --notes "..."
jcron add repeat "Standup notes" --cron "0 9 * * 1-5"
jcron add check "Delete branch" --condition "PR 42 is merged" --every 30m --expires "in 2 weeks" --notes "..."
jcron add todo "Fix the flaky hook test" [--expires "in 2 weeks"] [--global] --notes "..."
jcron add approval "Ship build 42?" --notes "Shall we ship build 42 to staging?"
jcron add reminder "Promote the build" --at "in 2 weeks" --shared --for me@corp.com --notes "..."
jcron add reminder "Tidy the logs" --at "tomorrow 9am" --auto --notes "..."
jcron add reminder "Ship" --at now --auto --after <id> [<id> ...]

jcron list [--all] [--folder X]
jcron todos [--folder X] [--all]
jcron show <id>
jcron due [--all]

jcron claim <id>
jcron release <id> [--notes ...]
jcron done <id> [--notes ...] [--output "what the job produced"]
jcron check <id> --met | --not-yet
jcron approve <id> [--notes ...]
jcron reject <id> [--notes ...]
jcron snooze <id> --until "in 1h"
jcron cancel <id>
jcron edit <id> [--title ...] [--append ...] [--at ...] [--auto | --no-auto] [--after [<id> ...]] ...

jcron run [--loop [--every 5m]] [--parallel N] [--dry-run]
jcron setup [--host github.example.com]
jcron update [--yes]
jcron install-hook
```

- An id can be shortened to any unique start, for example `jcron show look-at`.
- Times accept `in 2h`, `+30m`, `tomorrow 9am`, `friday 14:00` or ISO times, and are stored in local time with the UTC offset.
- `--notes-file path` (or `-` for stdin) reads long notes from a file.
- `add` records the current folder, git branch and repo. `--folder` and `--branch` override the folder and branch.
- `due` lists jobs for the current repo (or folder, outside git). `--all` lists them for every repo and folder. It also reports jobs that wait for a cancelled, expired or missing job.
- `edit --after` replaces the jobs a job waits for. Give no ids to clear them.

The MCP server exposes the same actions as tools: `add`, `list`, `show`, `due`, `claim`, `release`, `done`, `check`, `snooze`, `cancel`, `edit`, `todos`, `approve` and `reject`.
Its instructions tell the LLM when to check for due jobs and how to work through them.

## Unattended jobs

A job added with `--auto` can be done without a session.
`jcron run` finds the due auto jobs, claims each one as `auto-<pid>`, and runs `claude -p` in the job's folder with the title and notes as the prompt.
When Claude finishes, jcron calls `done` with a short summary and saves the reply as the job's `output`.
If it fails or times out, the job is snoozed (default: 60 minutes) with a note, so it is not retried on every round.

`claude` must be on your PATH and logged in. Start with a safe test:

```
jcron add reminder "Say hello" --at now --auto --notes "Reply with the word hello"
jcron run --dry-run     # lists what would run
jcron run               # runs it
```

By default a run may only use `Read`, `Glob` and `Grep`.
Give it more in the config (see below), such as `mcp__yamato` or `Bash(gh:*)`. Anything you allow, an unattended run can do.

- **Check jobs:** Claude tests the condition and ends its reply with `CONDITION: MET` or `CONDITION: NOT MET`. When met, the job becomes a due task, and the next run does it.
- **Never automatic:** shared jobs and TODOs.
- **Trigger:** run `jcron run` from a scheduler, or leave `jcron run --loop --every 5m` running and press Ctrl+C to stop it. A running job is released when you stop. On Windows, `schtasks /create /sc minute /mo 5 /tn jcron-run /tr "jcron run"` runs it every 5 minutes. Only one runner works at a time (`~/.jcron/run.lock`).
- **Output:** one line per run in `~/.jcron/log.txt`, and the full output in `~/.jcron/runs/`.
- **Dry run:** `jcron run --dry-run` lists what would run.
- **Parallel:** `--parallel N` runs up to N jobs at once (default 1). Claims are atomic, so a job never runs twice. With more than 1, Ctrl+C may wait for the running jobs to end.
- **Same pass:** after a round, the runner looks again, so a met check or a job that was waiting runs without waiting for the next round.
- **Tools a run may not use:** `done`, `check`, `claim`, `release`, `snooze`, `approve` and `reject` are always denied, so only jcron records results and only a person decides approvals.

## Chains of jobs

- **Dependencies:** `--after <id> ...` (or `after` on the MCP `add` and `edit`) keeps a job blocked until every listed job is done. `jcron list` shows `[blocked]` with what it waits for. Repeat and shared jobs cannot be waited for, and loops are refused.
- **Output:** when a run finishes, its reply is saved in the job's `output:` field (trimmed to `output_limit`). The jobs that waited for it get it in their prompt under "Results from earlier jobs". `jcron done --output` sets it by hand.
- **Stuck jobs:** if a job it waits for is cancelled, expired or missing, the job stays blocked. `due` and the session-start hook tell the user, who then cancels it or changes `after` with `jcron edit <id> --after ...`.
- **Approvals:** a job of kind `approval` holds a question in its notes and never runs Claude. It shows up as due, and the user answers with `jcron approve` or `jcron reject`. Approving makes it done, so jobs that wait for it can run. Rejecting cancels it, and those jobs stay blocked for the user to decide.
- **Follow-up jobs from runs:** with the jcron tools allowed, a run can add jobs with `auto` and `after`. Each records its `parent` and `depth`. The limits `max_chain_depth` (3) and `max_new_jobs` (5 per run) stop a chain from growing without end.

Example: ask for approval, then ship, then report. Each `add` prints the id of the new job.

```
jcron add approval "Approve build 42" --notes "Build 42 passed CI. Ship to staging?"
#   Added approve-build-42-1a2b
jcron add reminder "Ship build 42" --at now --auto --after approve-build-42-1a2b
#   Added ship-build-42-3c4d
jcron add reminder "Report on shipping" --at now --auto --after ship-build-42-3c4d
jcron approve approve-build-42-1a2b
```

Approving makes the shipping job due, and the next `jcron run` does it.
The report job then gets the shipping job's output in its prompt.
If you reject the approval instead, both jobs stay blocked and `jcron due` asks what to do with them.

Settings live in `~/.jcron/config.yaml`. A job can override all but `claude_command` with an `auto:` mapping in its file.

```yaml
auto:
  claude_command: claude
  allowed_tools: [Read, Glob, Grep, "Bash(git status)"]  # default: Read, Glob, Grep
  max_turns: 20
  timeout_minutes: 30
  retry_minutes: 60
  model: null
  max_chain_depth: 3
  max_new_jobs: 5
  output_limit: 4000
```

## Storage

```
~/.jcron/
  jobs/<id>.yaml      active jobs
  claimed/<id>.yaml   jobs a session is working on
  done/<id>.yaml      finished, cancelled or expired jobs
  seen/<session>.txt  jobs the hook already reported to a session
  announced.yaml      the day each job was last announced by the hook
  runs/<id>-<time>.txt  the full output of each unattended run
  run.lock            the process id of the running `jcron run`
  config.yaml         github_handles (by host), ignore_teams, check_updates and the auto settings
  update-check.yaml   the newest release seen, and when
  teams-cache.yaml    your GitHub teams per host, refreshed daily
  log.txt             one line per action
```

Set `JCRON_HOME` to use a different folder.

- A session claims a job (after you agree) by renaming its file, so two sessions cannot take the same job.
- A claim older than 4 hours counts as abandoned, and the job shows up as due again.
- Check jobs past their expiry move to `done/` with status `expired`.
- Expired TODOs stay in `jobs/` until you confirm their removal.
- Unknown keys added by hand are kept when jcron saves a job.
- Fields for unattended jobs: `auto` (settings overrides, `{}` for none), `after` (ids to wait for), `output` (what the job produced), and `parent` and `depth` (for jobs made by a run).

Example job file:

```yaml
id: delete-branch-once-pr-42-merges-484d
kind: check
title: Delete branch once PR 42 merges
status: waiting
created: 2026-10-06T12:32:07+08:00
folder: /home/me/code/myproject
branch: feature/hooks
due: 2026-10-06T13:02:07+08:00
condition: PR 42 on jcron is merged
check_every: 30m
expires: 2026-10-20T12:32:07+08:00
notes: |
  Run git push origin --delete feature/hooks.
  Then update the changelog.
```

## Development

```
uv sync
uv run pytest
```

The tests use a fake `claude` script, so they never call the real one.
Design notes are in [notes/](notes/).

## License

MIT. See [LICENSE](LICENSE).
