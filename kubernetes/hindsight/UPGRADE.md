# Hindsight 1.3.1 upgrade preparation

The overlays in `maintenance/` are inactive. The live HelmRelease sets
`maintenance.enabled: false`. Production runs API 0.10.2 and control plane
0.10.3.

## Evidence and remaining gates

Restricted evidence: `/opt/data/maintenance-snapshots/resume-stateful/`.
A consistent `pg_dump -Fc` of embedded PG 18.1 succeeded. Its archive was actually
restored with `pg_restore --exit-on-error` into an isolated PG18/vector 0.8.1 Pod
on a new `nfs-k8s` PVC: 25 application tables, all four extensions present.
No active PostgreSQL directory was copied. Scratch restore omitted roles/ACLs;
this is database recovery evidence, NOT an Alembic or application recovery test.
The dump is on the same NAS failure domain and is not an independent backup.

On December 5 a fresh logical dump was streamed into an isolated PostgreSQL 18
and pgvector container. Hindsight API 1.1.0 advanced Alembic from
`e5b1c7d3a902` to `c7e2f9a4d1b8`. The database still contained one bank and
1,276 memory units after migration. The API health check, control-plane health
check, and recall against the restored bank succeeded. A synthetic memory
also passed retain and recall with the LLM disabled. The rehearsal used an
external PostgreSQL container on an internal network.

On December 10, both official 1.3.1 images scanned with zero critical
findings. API 1.3.1 migrated a fresh restored copy from `e5b1c7d3a902` to
`d4f8b2e6a1c9`. All 1,276 memory units remained and both health endpoints
returned HTTP 200 on the isolated network. Recall returned four results
from the restored bank. A separate logical restore into a fresh embedded
pg0 instance also migrated to `d4f8b2e6a1c9` and served HTTP 200 with all
1,276 units. A third rehearsal booted 1.3.1 against a physical
`pg_basebackup` copy with the original pg0 installation and instance
metadata. It migrated to the same revision, preserved 1,276 units, and
returned HTTP 200. LLM-backed retain and reflect still require Ollama.
The Ollama pod is pending because its selected node has no schedulable
NVIDIA GPU. Recovery escrow is also pending.

Complete these gates before production cutover.

1. Rehearse the target API's pg0/Alembic startup against a second restored copy,
   isolated from production integrations. Check schema revision, bank/memory
   counts and representative recall; test retain/reflect only on scratch data.
   The physical-copy rehearsal verified startup with the existing pg0
   installation and bootstrap state. Repeat the checks with the configured
   LLM once Ollama is available.
2. Preserve configuration, database ownership/roles and pg0 bootstrap credential
   recovery in an approved encrypted escrow. Logical scratch restore alone does
   not prove the original pg0 identity/configuration can be reconstructed.
3. Prepare both an old-version resume commit and the target resume commit before
   quiescing. Merge `01-quiesce.values.yaml` into active values via GitOps;
   wait for BOTH Deployments to have zero Pods, including terminating Pods.
4. Take a fresh consistent logical dump and, only after clean PostgreSQL shutdown,
   an optional complete offline PVC archive/snapshot. Preserve original storage;
   validate the final backup and copy it to an independent protected location.
5. Merge `02-upgrade.values.yaml` into active values and reconcile just Hindsight.
   API already uses Recreate. Do not advance another stateful service until
   `/health`, control-plane `/api/health`, bank/memory counts, recall/retain/reflect
   and the authenticated UI have been verified. Parent owns public-route checks.
6. Before target migration, an old-image resume is possible. After migration,
   rollback is restore-based: stop both components; restore into a NEW NFS PVC,
   reconstruct roles/configuration and switch the claim in reviewed GitOps source
   before starting old images. Never overwrite the original PVC or downgrade
   against a migrated data directory. Account for writes since the backup.

## Upstream

- <https://github.com/vectorize-io/hindsight/releases/tag/v0.10.3>
- <https://github.com/vectorize-io/hindsight/releases/tag/v1.0.0>
- <https://github.com/vectorize-io/hindsight/releases/tag/v1.1.0>
- <https://github.com/hindsightai/hindsight/releases/tag/v1.3.1>
- <https://github.com/vectorize-io/hindsight/blob/v1.1.0/hindsight-api-slim/hindsight_api/migrations.py>

The API and control plane must be upgraded together. The 1.0 tag-scoped caller
restrictions require integration verification; reverting an image does not undo
Alembic migrations. The target API digest was rechecked in the official registry.
