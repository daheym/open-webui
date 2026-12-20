# Data retention in Open WebUI 0.14

Administrators can open **Settings → Admin → Database → Data retention policy** at
`/settings/admin/database`. The policy covers the entire installation. The initial
daily run at 03:00 Europe/Berlin is a simulation. The results describe one
bounded execution. A preview never authorizes or reserves a deletion.

For the DGX Spark use the [isolated ARM64 runbook](retention-arm64.md).
Its image and Compose project enforce dry-run mode. Production deployment and
destructive activation each require separate approval.

## Keep a chat and its files

In the sidebar, open **…** on a saved chat you own and choose **Protect** beside
**Pin**. The same lock is available in the open chat's **…** menu. A closed
padlock beside the title confirms that you set a lock. In German, the actions
are **Schützen** and **Schutz aufheben**.

The lock keeps the chat, its messages and its attached files, including their
indexed content, out of retention cleanup. It also covers later attachments
while they remain linked. It works for archived chats and stays in place if
you pin, unpin or move a chat. A lock doesn't move the chat in the list or
change its activity date. You can still delete a chat or file yourself.
Sharing and access permissions stay the same.

Choose **Unprotect** to remove the lock. The ordinary rules apply immediately.
An already expired chat can be eligible at the next cleanup. A pinned chat
still has the protection of **Protect pinned chats** when that option is on.
A lock always takes precedence over that option. In reports an expired chat
with both protections counts once under **Chats protected by a lock**.

Locks belong to individual saved chats. Copies and imported chats start
unlocked. Check the lock on the original before relying on it, especially
when cleanup is already running. A completed deletion cannot be reversed
by setting a lock.

## Activation

1. Make a consistent backup of the application database, uploaded objects and vector data. Verify that restoration works.
2. Deploy the same image on every worker with dry-run enabled. Check the next run and the configured timezone.
3. Save the settings and preview cleanup. Run a dry-run and inspect **Cleanup history**, including skipped resources and errors.
4. Verify the protection rules against synthetic fixtures with locked and pinned chats, shared files, knowledge documents, images and recent messages. Reports contain counts only.
5. Only on a separately approved deployment without the dry-run lock, disable dry-run, save and confirm. Automatic runs can now permanently delete data. Manual deletion requires separate confirmation. Saving any destructive policy requires confirmation again.
6. Monitor the first destructive run. Check the pending file count, retry exhaustion, application logs, database load and storage metrics. Re-enable dry-run if results are unexpected.

**Automatic retention** controls scheduled execution. Manual previews and dry-runs remain available. A manual cleanup requires a saved destructive policy and explicit confirmation even when scheduling is off. Saving is blocked during a job. Disabling the scheduler does not undo committed changes.

## Defaults and deployment

The first scheduler initialization reads these environment defaults and saves a validated snapshot in the application database. Subsequent restarts use that row. Admin saves replace the row across all workers. The general configuration import, reset and export cannot silently turn on destructive retention. Back up the database to preserve this policy and its journal. An invalid initial environment setting prevents scheduling. Use the complete policy when sending PUT requests, since omitted properties take their built-in defaults.

| Setting           | Environment                      | Initial value |
| ----------------- | -------------------------------- | ------------- |
| enabled           | DATA_RETENTION_ENABLED           | true          |
| retention_days    | DATA_RETENTION_DAYS              | 30            |
| cleanup_files     | DATA_RETENTION_CLEANUP_FILES     | true          |
| include_archived  | DATA_RETENTION_INCLUDE_ARCHIVED  | true          |
| protect_pinned    | DATA_RETENTION_PROTECT_PINNED    | true          |
| protect_knowledge | DATA_RETENTION_PROTECT_KNOWLEDGE | true          |
| dry_run           | DATA_RETENTION_DRY_RUN           | true          |
| schedule          | DATA_RETENTION_SCHEDULE          | 0 3 \* \* \*  |
| timezone          | DATA_RETENTION_TIMEZONE          | Europe/Berlin |
| catch_up          | DATA_RETENTION_CATCH_UP          | false         |

Use true or false. Days must be an integer from 1 through 36500. Presets cover
7, 14, 30, 60, 90, 180 and 365 days. The daily cron subset accepts a minute
from 0–59 and hour from 0–23 followed by three asterisks. Install the system
IANA timezone database. Each local date runs at most once under a stable schedule.
Ambiguous wall times use their first occurrence. Nonexistent wall times are skipped.
A run over five minutes late is skipped unless catch-up is enabled. Catch-up runs
once and schedules the next future occurrence. Timestamps in the UI use the browser timezone.

### Deployment lock

`DATA_RETENTION_FORCE_DRY_RUN=true` overrides the effective policy on every
worker, including previously saved policies and scheduled executions. The status
API exposes `force_dry_run`. The admin interface disables the dry-run switch,
the server rejects a destructive policy with HTTP 403, and cleanup cannot start.
The lock does not rewrite a previously saved policy on read. Saving while locked
persists a dry-run policy. Check the stored setting before any approved removal of
the lock, because an older policy could otherwise become active again.

The standard source build leaves the lock unset by default. The separate ARM64
image enables it by default. Only the literal value `false` (case insensitive)
disables a configured lock. Apply the same setting to all workers. The lock
applies to retention only. Other application actions such as user-initiated
chat deletion retain their existing behavior.

A Compose interpolation file alone need not populate container environment variables.
Use persistent storage across recreations. For replicas use a common PostgreSQL
database, synchronized clocks, identical provider settings and the same durable
object namespace. Avoid network-mounted SQLite in a cluster. Restrict write access
to the upload root and its parent directories to the application. Forward the normal
API, authentication and JSON headers at the reverse proxy. No additional port,
external cron job or queue service is required.

## Eligibility and limitations

- The cutoff is the job start minus the configured number of 24-hour days.
  Chat creation and update must be strictly earlier. Recent message creation,
  message updates and attachment links protect the chat. Reads and private view
  state do not extend retention. An exact boundary is retained.
- Explicitly locked chats are always protected. Pinned chats are protected by
  default. Turning off that option includes expired pins without a lock.
  Archived chats are included unless excluded. Pending timers,
  unfinished messages, active runs, internal chats, parents of child chats and
  chats without a recognized owner are held back. This can leave stale internal
  conversations for manual review.
- A deleted chat loses its messages, file links, share snapshots, tags, comments,
  notifications and view state. Automation run references are detached. Folders,
  user accounts, models, independent evaluations and settings are preserved.
  A public snapshot is revoked with its source. Already downloaded copies remain.
- Only a recorded chat attachment with matching chat, attachment and file owners
  can establish deletion eligibility. The upload must have occurred within an hour
  of the link or identify the source chat in generation metadata. An inline URL
  alone never establishes ownership. Generated images registered as chat files
  use the same path as uploads. Legacy cache images, files from earlier deletions
  without recorded provenance, and arbitrary filesystem objects are left alone.
- Live knowledge links are always protected. The knowledge option additionally
  protects historical knowledge upload metadata. A different collection or
  channel origin blocks deletion. UUID references in remaining messages, snapshots,
  chats, file links, folders, grants, knowledge, model metadata, notes and other
  mapped text/JSON are conservative holds. Matching plain text can cause false
  positives. Custom external tables, encoded links without literal identifiers,
  extensions and off-platform references require separate review.
- The extracted text lives in the file row. Removing this row and recording the
  remaining external work is one transaction. File cleanup disabled leaves files
  and embeddings intact. Later runs retry existing recorded work only when cleanup
  is enabled. No recursive directory sweep is performed.
- Local, S3-compatible, GCS and Azure uploads must match the configured provider,
  bucket/container, prefix and UUID filename. A changed path, symlink or unknown
  object is held. Only measured local file bytes count as reclaimed. Cloud object
  sizes are estimates. Versioned objects, delete markers, soft deletion, object
  locks, service retention policies, replicas, backups, logs, database pages,
  snapshots and browser caches can retain data. Configure those lifecycles separately.
- Only a recorded per-file collection named `file-<uuid>` with matching
  `file_id` and `created_by` metadata is eligible. No collection is dropped.
  The asynchronous vector adapter covers Chroma, Qdrant and Milvus (including
  multitenancy), PostgreSQL/pgvector, MariaDB Vector, OpenGauss, Oracle 23ai,
  Elasticsearch, OpenSearch, Pinecone, S3 Vectors, Valkey and Weaviate. Pinecone
  uses the collection-scoped metadata filter. Other adapters use verified IDs.
  Unverified responses, incomplete pagination and unavailable providers leave
  pending work. An unindexed upload has no recorded collection to remove.
  Validate the actual provider version and metadata on staging before activation.

## Chat owner API

Use the normal authenticated session at
`/api/v1/chats/{id}/retention-protection`. GET returns the current state,
for example `{"protected":true,"pinned":false}`. PUT accepts exactly
`{"protected":true}` or `{"protected":false}` as JSON and returns the
resulting state. Retrying the same request is safe. Only the owner may
use these endpoints. Another account receives 404, including an administrator
or a member of the same folder. The chat and list responses expose the
owner's explicit setting as `retention_protected`. Ordinary edits to chat
content cannot change it.

## Admin API

All routes use the prefix `/api/v1/admin/data-retention` and the normal administrator
session or bearer authentication. Since v0.14.2 the browser sends same-origin
HTTP-only cookies. Only a native session supplies a bearer token to the UI.
Write requests use JSON. Cross-site browser
writes are rejected. Job endpoints return 202 and an ID. Poll status or the job endpoint.

| Method | Route                    | Request or result                                                                                                           |
| ------ | ------------------------ | --------------------------------------------------------------------------------------------------------------------------- |
| GET    | /config                  | Effective policy                                                                                                            |
| PUT    | /config                  | Full policy and `confirm: true` when dry-run is false                                                                       |
| GET    | /status                  | Last attempt, last successful non-preview run, next run, latest job, outstanding files, exhausted retries and recent errors |
| POST   | /preview                 | Empty JSON object. Always simulates                                                                                         |
| POST   | /run                     | `{"mode":"dry_run"}` or `{"mode":"cleanup","confirm":true}`                                                                 |
| GET    | /history?page=1&limit=10 | Newest first, maximum 50 jobs per page                                                                                      |
| GET    | /jobs/{job_id}           | One UUID-keyed job and its applied policy                                                                                   |

A 409 indicates an active job or missing destructive confirmation. A 429 means
wait at least ten seconds between job starts. Invalid inputs return 422 and
invalid content types return 415. Standard authentication and API key restrictions
apply. Use the ID to correlate count-only logs with history. Previews and dry-runs
write only operational metadata.

## Operations, failure recovery and upgrade

The scheduler checks every 30 seconds. A conditional update of one state row
serializes claims and fences every destructive transaction to its active job ID.
The worker checks for active requests before taking the writer lock. It then
rechecks eligibility and locks rows for destructive work in batches of 20.
Configuration changes require an idle worker. Each run processes at most 500 chats and 100 files and
checks a ten-minute budget between batches. A batch exceeding 1,000 attachment
links aborts for review. A vector operation is limited to 10,000 IDs and 100 pages.
Previews and cleanup order eligible file work by due time and ID. Fresh
attachments use the job start time. Older due retries take priority.
Provider calls run outside the write transaction with a five-minute wait
limit per operation. The worker checks its claim again on the next write.
Cancellation cannot guarantee that an external operation stopped. Configure
provider timeouts and test database load. Indirect reference checks can scan
large text columns, and SQLite serializes writers during destructive work.

The last 100 jobs are retained. Inspect `PARTIALLY_COMPLETED`, `FAILED` and
`SKIPPED` records. A limit means more work may remain. A crashed worker's
claim becomes reclaimable after 15 minutes without a heartbeat. The next
execution recalculates eligibility. An interrupted transaction rolls back.
Committed file intents survive in `retention_file` with only identifiers,
path, timestamps and progress. Stages are `verify`, `vectors` and `storage`.
Subsequent destructive runs recheck references and retry due operations
with exponential delays starting at two minutes, up to five failures.
Retries run on the next eligible job, not on a separate timer. Treat exhausted
items as a manual review queue. Check provider permissions, metadata,
connectivity, paths and live references. After verified repair a database
administrator can reset attempts and retry_at to zero for the reviewed intent
while the workers are stopped. Never remove an intent to hide an error.

Run Alembic upgrade through the usual application startup with one migration
leader before scaling out. Revision `ea4b7f019d32` follows `3b7e1c9a5f20`
and creates three retention tables and a chat-file lookup index. The
`ce255f3d9fbf` merge joins this branch to the v0.14.1 head `7d2f4b9c1e60`.
The v0.14.2 merge `94904daed80b` joins the previous fork to the upstream
nonce revision `a8c3e5f2d917`. Neither merge rewrites retention data.
Revision `fc3965e6eba7` adds the boolean `chat.retention_protected` with
a default of false. Existing pins, dates and policy settings are preserved.
v0.14.3 and grouped automation chats leave that revision unchanged.
Downgrading past this revision discards the individual locks.
Check for exactly one head. An older Alembic tree may reject an unknown
revision on startup. For rollback, restore a coordinated pre-upgrade
snapshot of all affected stores and keys before starting the matching old
image. Downgrading past the retention migration drops policy, history,
pending intents and the index. It cannot restore deleted content.

## Developer and security notes

Treat storage keys, filenames, JSON references and vector results as untrusted.
The API accepts policy fields and modes only. It never accepts target users,
chat IDs, object paths or vector selectors for deletion. SQLAlchemy binds
values. Only verified provider paths may reach single-object deletion.
Keep provider credentials scoped to this deployment. The worker logs counts
and failure categories without document bodies, filenames or exception text.
Review provider SDK logging and secure the database and backups separately.

Open WebUI and external stores have no shared atomic commit. The durable journal
permits replay after a crash between provider success and local commit. Repeated
deletes must be idempotent. Foreign keys and row locks protect relational links.
Concurrent external writers and new free-form references after logical removal
cannot be made atomic with object deletion. Do not reuse UUIDs or object keys.
Do not rotate provider namespaces with pending work. Validate custom integrations
before enabling deletion. Review new models, timestamp semantics and vector
adapters on each upstream update.

Run `make fork-test` for disposable fixtures, including tests that enable
destructive paths in separate processes. The development stack remains locked.
For direct test runs, install `backend/tests/requirements-retention.txt` as
test-only dependencies in the project environment. Run
`python backend/tests/test_retention.py` as an unprivileged user with
PostgreSQL server tools (`initdb` and `pg_ctl`). It creates private SQLite
and PostgreSQL databases, local files, Moto S3 and in-memory Qdrant.
Run `python backend/tests/retention_browser.py` with a built frontend and
Chromium. Verify actual providers and representative workloads separately
before a production rollout.
