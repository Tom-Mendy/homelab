# Personal T3 Code automation

The homelab deployment runs the private
[T3 PR Automation](https://forgejo.tom-mendy.com/Tom-Mendy/t3-pr-automation)
dispatcher in its own Deployment in the `agent` namespace. All T3
servers run in one StatefulSet named `t3code`. Required
hostname anti-affinity keeps servers on distinct nodes. Each has separate
NFS settings and workspace claims, environment ID, SQLite snapshots and
Git worktrees. T3 displays the current Kubernetes node name on each start.
SSH routing uses stable pod DNS even after a move.

The dispatcher uses SSH to run the T3 CLI and Git on the selected server.
GitHub polling and review publication run in the dispatcher. Each poll
counts active Sumfeet threads, reserves capacity as it sends work and
defers new turns at three per server. The count excludes other projects.
Existing PRs stay on their recorded server. If only one node remains, one
server stays Pending and its PRs wait. New PRs can use the surviving server.

## Rollout and recovery

The migration Job waits for removal of the old Service and the shutdown
window before copying the original settings and workspace to new NFS
claims. The old claims stay read-only during migration. Only `t3code-0`
waits for the completion marker. If it stays in Init, check the logs of
`job/t3code-migrate-ordinal-zero` in `agent` before retrying. Do not start
another server with the same T3 Connect identity.

The dispatcher installs the Forgejo commit in `files/automation-revision`.
On startup it translates persisted PR owners to ordinal DNS names under
the state lock. The first migration saves `state.before-statefulset.json`.
Stop the dispatcher and reconcile work completed since that backup before
rolling back. Protect the RWX pool and its backups as secrets. The seed
holds SSH keys, GitHub credentials, provider authentication and the second
T3 Connect identity.

## Scale and connect

Set `replicas[].count` for `t3code` in the app's `kustomization.yaml` to the
total number of servers. One runs `t3code-0`. Two also runs `t3code-1`.
Kustomize copies this count to the dispatcher. Each ordinal has retained
NFS settings and workspace claims and stable DNS such as
`t3code-0.t3code-pods`. Replicas beyond the eligible node count stay Pending.
Drain the highest ordinals before scaling down. Restoring the count resumes
their pinned PRs.

Ordinal zero retains the original identity. Ordinal one restores its
own provisioned link from the private seed on first boot. The account
OAuth token remains on ordinal zero. The first two pods must report a
reachable tunnel before joining the Service. Git checkout runs separately
and retries without blocking the tunnel. To connect further ordinals,
run `t3 connect link --headless` inside the new server, complete sign-in
and restart the pod after settings sync. Verify with `t3 connect status`.

## Add a project

For the interactive T3 project picker, add the Git clone URL to
`files/projects.toml`. Each instance registers its own workspace using
the same origin. This list includes homelab, t3-pr-automation, infrascope,
Portfolio and AI-tool on Forgejo. It does not enable automatic PR actions.

For GitHub PR automation, add the project to `files/automation.toml`.
These repositories also appear in T3. Keep the name stable across
rollouts to preserve PR ownership. The Git URL identifies the repository
on all servers. SSH and HTTPS URLs for the same GitHub owner and repository
are equivalent.

```toml
[[projects]]
name = "sumfeet"
git_url = "git@github.com:MrAmarok/sumfeet.git"
max_active_per_server = 3
include_drafts = true
backfill = true
submit_reviews = true
repair_conflicts = true
repair_ci = true
repair_review_findings = true

[projects.model]
provider = "antigravity"
name = "gemini-4-neon"
options.thought_level = "medium"
```

Each T3 server finds a matching Git remote under `~/Projects`, clones a
missing repository and registers the checkout with T3. The default remote
is `origin`. If a different repository occupies the destination or several
checkouts match without a preferred folder, resolve the conflict on that
server. The dispatcher has no project checkout. It resolves the Git URL
over SSH and checks the remote before assigning work to each server.

The pod polls GitHub every two minutes. Sumfeet monitors all open PRs
for conflicts and CI failures, including drafts and forks. Code review
runs only when GitHub lists an outstanding review request for the signed-in
account, the same condition as GitHub's review-request email. The dispatcher
reads this from GitHub using the active token. If `backfill = true`, it
includes existing review requests at registration. Projects can include
drafts with `include_drafts = true`.

The dispatcher fetches `refs/pull/<number>/head`, verifies its SHA against
GitHub and opens a T3 worktree on the PR branch at that exact commit.
If the local branch name already exists, T3 gets a separate
`t3/automation/pr-…` branch at the same commit, preserving the existing
branch and checkout. The first turn handles the event that triggered the
thread. For a review request, it reports actionable findings in T3.
With `submit_reviews = true`, the dispatcher submits a formal
GitHub review using the pod's identity. It checks for an existing verdict
from that account on the same head commit before submitting. It requests
changes for blocking findings and approves when it finds none.
If a matching mobile review thread already exists on the PR branch, the
dispatcher reuses it. The dispatcher deduplicates reviews by PR head while
the review request is outstanding.
New threads created by the CLI use T3's MCP creation source. The mobile app's
attached PR context is not generated by this CLI.
Subsequent conflict alerts go to the same thread while the PR remains open.

## Conflict handling

When GitHub reports a conflict, the dispatcher sends one repair request per
pair of head and base commits. This includes conflicts that appear in a PR
recorded during the initial scan. With `repair_conflicts = false`, the thread
reports the conflict. Enable `repair_conflicts = true` on a trusted project to
authorize the agent to resolve it and run relevant checks. The dispatcher
then pushes a normal update to the original PR branch. The prompt requires it
to stop on stale
commits, unrelated changes or an ambiguous resolution. On Sumfeet the local
`t3/*` worktree branch must stay local. Final merge stays subject to the
repository's existing controls.

## Requested changes on your own PRs

With `repair_review_findings = true`, the dispatcher uses the GitHub token's
login to identify your open PRs with a **Changes requested** decision. It
sends the outstanding review bodies and unresolved inline remarks with
their file and line to the PR's T3 thread. The agent verifies that each
finding still applies, makes focused fixes and runs relevant checks. The
dispatcher pushes to the PR branch when successful. Repeated polls and new commits
do not
redispatch the same findings. A new or edited finding can trigger another
pass. Conflict repair takes priority, followed by requested changes and CI.

## Failing CI

With `repair_ci = true`, failed checks on the current PR head trigger a repair
in the same worktree. The agent gets the failed check names and URLs, reads
their logs and uses review remarks when they explain a failure. It verifies
the fix before the dispatcher pushes to the PR branch. A fork needs write
access for the push. An unresolved merge conflict takes priority over CI.

## Task status

The agent returns a proposed review or repair commit. The program validates
the current GitHub PR and publishes the result. Inspect the persisted task
status after rollout:

```sh
kubectl -n agent exec deploy/t3-pr-automation -c dispatcher -- \
  /tmp/t3-pr-automation/.venv/bin/t3-pr-automation status \
  --state /pool/state.json
```

## Quota reports

Open **Usage → Limits** in T3 for the provider gauges. For pacing in machine-
readable JSON, run this command on the dispatcher for the primary server.

```sh
kubectl -n agent exec deploy/t3-pr-automation -c dispatcher -- \
  bash -c '. /tmp/servers.env && exec "$@"' -- \
  /tmp/t3-pr-automation/.venv/bin/t3-pr-automation quotas
```

The command reads cached `t3 usage limits` data directly and never starts a
model turn. Each reported window includes its usage and reset plus its
elapsed share and the difference in percentage points. A difference within
five points counts as on pace. Stale samples and windows with missing timing
report unknown pace. Historical quota threads remain available in T3.

## Verify on the pod

After the GitOps rollout, run a read-only scan:

```sh
kubectl -n agent exec deploy/t3-pr-automation -c dispatcher -- \
  bash -c '. /tmp/servers.env && exec "$@"' -- \
  /tmp/t3-pr-automation/.venv/bin/t3-pr-automation run \
  --config /opt/t3code-runtime/automation.toml \
  --state /pool/state.json --dry-run --once
```

Check placement and connectivity from the dispatcher. Confirm distinct
nodes, successful listings and provider sign-in on all servers.

```sh
kubectl -n agent get pods -l t3-server=true -o wide
kubectl -n agent exec deploy/t3-pr-automation -- bash -ec '
. /tmp/servers.env
for host in $T3_SSH_SERVERS; do
  path=$(ssh "$host" t3-project-path git@github.com:MrAmarok/sumfeet.git)
  ssh "$host" t3 thread list --project "$path" --json >/dev/null
done'
```

[T3 outside agents](https://t3.codes/docs/outside-agents) ·
[T3 usage and quota sources](https://t3.codes/docs/usage)
