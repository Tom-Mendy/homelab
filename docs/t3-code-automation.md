# Personal T3 Code automation

The homelab deployment runs a dispatcher alongside T3 on `t3code-pod` in the
`agent` namespace. Its configuration lives in
`kubernetes/gitops/apps/t3code/files/automation.toml`, and its state survives
pod replacement on the existing NFS-backed workspace claim.

## Add a project

Register the checkout in T3 Code on the pod, then append a project entry to
the dispatcher config:

```toml
[[projects]]
name = "sumfeet"
review_requested = true
include_drafts = true
backfill = true
repair_conflicts = false

[projects.model]
provider = "codex"
name = "gpt-6.2-sol"
options.reasoningEffort = "low"
```

By default, the name resolves to `/home/coder/Projects/<name>`. Set `path` to
the registered checkout's absolute path if its folder has a different name.
The dispatcher discovers the GitHub repository from `origin`; set `remote`
when the project uses a different Git remote. To use Gemini Neon Medium,
set `provider = "antigravity"`, `name = "gemini-4-neon"` and
`options.thought_level = "medium"` in the model block.

The pod polls GitHub every two minutes. Set `review_requested = true` to
match GitHub's **Review requests** view for the account identified by the
pod's active GitHub token. Omit it to track all open PRs. The Sumfeet
configuration includes drafts and current review requests.
For other projects, drafts are skipped unless `include_drafts = true`, and
existing PRs are recorded without opening threads unless `backfill = true`.
Fork PRs are skipped.

The dispatcher fetches `refs/pull/<number>/head`, verifies its SHA against
GitHub and opens a T3 worktree on the PR branch at that exact commit.
If the local branch name already exists, T3 gets a separate
`t3/automation/pr-…` branch at the same commit, preserving the existing
branch and checkout. The first turn asks the agent to link the PR.
Subsequent conflict alerts go to the same thread while the review is requested.

## Conflict handling

When GitHub reports a conflict, the dispatcher sends one repair request per
pair of head and base commits. This includes conflicts that appear in a PR
recorded during the initial scan. With `repair_conflicts = false`, the thread
reports the conflict. Enable `repair_conflicts = true` on a trusted project to
authorize the thread to resolve it, run relevant checks and push a normal
update to the original PR branch. The prompt requires it to stop on stale
commits, unrelated changes or an ambiguous resolution. On Sumfeet the local
`t3/*` worktree branch must stay local. Final merge stays subject to the
repository's existing controls. Draft PRs only receive conflict reports.

## Quota reports

The `[quota]` section selects the T3 project where quota threads appear and
the model that generates the report. The dispatcher reads T3's cached
`t3 usage limits` output. It posts weekly and monthly windows when available
and updates the thread when the pace category or reset time changes.

The report compares the share used with the share of the window elapsed.
A difference within five percentage points counts as on pace. Stale samples
and windows with missing timing report unknown pace. Report turns use the
configured reporting model's quota. Remove the `[quota]` and `[quota.model]`
blocks to disable reporting.

## Verify on the pod

After the GitOps rollout, run a read-only scan:

```sh
kubectl -n agent exec deploy/t3code -c t3code -- \\
  env PATH=/home/coder/.local/bin:/usr/bin:/bin \\
  python3 /opt/t3code-runtime/automation.py \\
  --config /opt/t3code-runtime/automation.toml \\
  --state /automation-state/state.json --dry-run
```

The Sumfeet checkout and GitHub login were verified on the live pod.
The quota scan returned weekly windows for Codex and Antigravity.

[T3 outside agents](https://t3.codes/docs/outside-agents) ·
[T3 usage and quota sources](https://t3.codes/docs/usage)
