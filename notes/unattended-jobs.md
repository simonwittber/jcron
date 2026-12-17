# Unattended jobs and job chains: key notes

Status: implemented in 0.6.0 and 0.7.0.

## The need

- A session only notices a job when someone opens one.
- Some jobs, such as checking a CI run, should happen without a person at the keyboard.
- Follow-up work often depends on earlier work, or on a person's yes or no.

## Decisions

- **Opt in per job:** only jobs marked `auto` run unattended. Everything else still waits for a session and a yes.
- **How a run works:** `jcron run` claims the job as `auto-<pid>` and runs `claude -p` in the job's folder. The prompt goes in on stdin.
- **No daemon needed:** `jcron run` does one pass. A scheduler can call it, or `--loop` repeats it.
- **One runner at a time:** a lock file holds the runner's process id. A lock left by a dead process is taken over.
- **Settings:** one global block in `config.yaml`. A job may override every key except `claude_command`.
- **Tools:** the default is read-only (`Read`, `Glob`, `Grep`). The user adds more. A run may never use the jcron tools `done`, `check`, `claim`, `release`, `snooze`, `approve` or `reject`.
  Only jcron records results, and only a person decides approvals.
- **Failures:** a failed or timed-out job is snoozed (default 60 minutes), not released. A released job would run again on every round.
- **Check jobs:** the reply must end with `CONDITION: MET` or `CONDITION: NOT MET`. A missing line counts as a failure.
- **Same pass:** after each round the runner looks again, so a met check and the jobs that were waiting run together.
  A job gets at most 2 attempts per pass (the check, then the task), so nothing can loop.
- **Parallel:** `--parallel N` uses a thread pool. One at a time runs in the main thread, so Ctrl+C reaches the running job.
- **Never automatic:** shared jobs (other people own them), TODOs (never due) and approvals (a person must answer).

## Chains

- **Dependencies:** `after` lists job ids. A job is blocked, and not due, until all of them are done.
- **No repeat or shared upstream:** a repeat job is never done, and a shared job lives in another checkout.
- **A cancelled, expired or missing upstream:** the dependent stays blocked and `due` tells the user. The user decides.
- **Output:** a finished run saves its reply in `output`, trimmed to `output_limit`. Dependents get it in their prompt.
- **Approvals:** a job kind with a question in its notes. `approve` marks it done. `reject` cancels it, so dependents stay blocked.
- **Jobs made by runs:** `JCRON_JOB_ID` is set for each run. The `add` tool reads it to record `parent` and `depth`.
  Limits: depth 3, and 5 new jobs per run. Both are in the config.

## Risks to keep in mind

- An unattended run can do anything its allowed tools can do. Review the allow list before adding write tools.
- A job's notes are the prompt. Notes that say "never merge" are only a request to the model, not a rule jcron enforces.
- A run that ends its own job through the jcron tools would record the result twice. The tools are denied, and the runner also checks the job is still its own before recording.
