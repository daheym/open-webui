# Maintaining the retention fork

**17 December 2026 · Development and local evaluation are supported. Production promotion is on hold.**

Use [the Docker guide](retention-arm64.md) to start the isolated build. The
[retention policy](data-retention.md) describes the scope of deletion and the
deployment lock. Keep the existing service and the development stack separate.
The latter uses synthetic records, an offline model and forced dry-run.

## Release baseline

The fork integrates [Open WebUI v0.14.1](https://github.com/open-webui/open-webui/releases/tag/v0.14.1)
at `1a60bc562b5f002cefe136332f30d54bfefac7c5`. The previous supported official
image is v0.14.0. [release.env](../deploy/retention/release.env) pins both
multi-platform image digests, commit IDs and database heads. The Docker helper
checks the selected platform and image revision. The application version stays
aligned with upstream. Record the full fork revision, image ID, base digest,
lockfile checksums and test reports together before any deployment.

The release includes security fixes and changes how folder members see
previously saved memories, new notes and automation runs. Review folder
membership and sensitive content **before either an official or a fork upgrade**.
Test a writer, a read-only member and a nonmember. Check model identifiers,
archived accounts and configured integrations. If an official deployment is
still on v0.14.0, arrange its security update independently of this fork.
Use a coordinated offline backup. See the [SQLite backup fix](https://github.com/open-webui/open-webui/pull/36498).

### What the thousands of errors mean

The failing `npm run check` runs Svelte and TypeScript static analysis.
Individual diagnostics are separate from failed test cases. The original
v0.14.0 checkout and original retention branch each produced 5,464 errors
and 197 warnings. The next baseline increased with the official release.

| Node 22 check    | Errors | Warnings | Files with diagnostics | Frontend tests |
| ---------------- | -----: | -------: | ---------------------: | -------------: |
| Official v0.14.1 |  5,577 |      199 |                    323 |              4 |
| Retention fork   |  5,577 |      199 |                    323 |              8 |

`make fork-lint` runs both checkouts with their own locks. It compares
severity, source file, column, diagnostic text, source excerpt and occurrence
count. Lines may move. New diagnostics, duplicates, incomplete output and a
crashed checker fail the comparison. The raw reports remain in
`artifacts/retention/{upstream,fork}.txt`. Keep reviewing conventional
`npm run check` failures when touching upstream code. A passing comparison
does not make the entire project type-correct.

### What the fork owns

- Keep the [retention migration](../backend/open_webui/migrations/versions/ea4b7f019d32_data_retention.py) and the [merge revision](../backend/open_webui/migrations/versions/ce255f3d9fbf_merge_retention.py). The original clean Git merge produced **two Alembic heads** and could not start. The merge revision joins `ea4b7f019d32` to `7d2f4b9c1e60` without rewriting either history.
- Keep the dry-run lock, admin/API checks, ordered attachment retries, active-chat protection, reference rechecks, provider timeouts and database concurrency tests. Avoid holding SQLite's writer lock over remote calls. Preserve the journal and the ordinary chat deletion behavior when integrating upstream changes.
- Maintain [English and German retention strings](../src/lib/i18n/retention.ts) with locale fallback and checks for upstream overrides. Keep generated catalogs clean.
- Keep [the fork lifecycle](../deploy/retention/manage.py) and [PR checks](../.github/workflows/fork.yaml) separate from the inherited Compose deployment. The PR workflow uses read-only repository permissions. Inherited registry, GitHub Release and PyPI publication jobs on this branch require the upstream repository. Review workflow changes before each merge and before publishing any tags.

## Backports and watch list

The following fixes are on upstream `dev`. They are carried here as individual
patches against v0.14.1. On the first official release that includes each
one, confirm the implementation and retain its regression test. Avoid
reapplying a patch already included by upstream.

An uncommitted merge rehearsal against upstream `dev` at
[`32476a1ca`](https://github.com/open-webui/open-webui/commit/32476a1ca2615d46fa7fb379ac086a852b97f0f1)
produced two conflicts, both for the transformers pin in
`backend/requirements.txt` and `pyproject.toml`. Keeping 5.10.4 in that
rehearsal preserved the lockfiles and one migration head. All 21 backend
cases passed on each database in the temporary tree. Re-evaluate the newer
official pins on the actual release.

A second rehearsal at
[`985befa77`](https://github.com/open-webui/open-webui/commit/985befa77d657a1819c597ffbf0d9121e43bd8ab)
also touched `ShareChatModal.svelte`. That snapshot uses cookies for browser
sessions. When this lands in a release, use its session helper in the
retention client. Test sign-in through the browser, keep the same origin
across restarts and check native bearer authentication separately. The
v0.14.1 branch keeps its existing authentication contract.

| Patch                                                                                                                         | Local reason and check                                                                                                                                        |
| ----------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [#36590](https://github.com/open-webui/open-webui/pull/36590) · [#36591](https://github.com/open-webui/open-webui/pull/36591) | Update JWT, OAuth and sentence-transformer dependencies. Check login, dependency locks and offline embeddings. Separately qualify any real identity provider. |
| [#36552](https://github.com/open-webui/open-webui/pull/36552)                                                                 | Blank model-generated search queries lost the user's retrieval fallback. Exercise whitespace, empty results and valid queries.                                |
| [#36587](https://github.com/open-webui/open-webui/pull/36587)                                                                 | Bulk unsharing left a chat link and grant when the snapshot row was absent. Verify both are cleared.                                                          |
| [#36545](https://github.com/open-webui/open-webui/pull/36545)                                                                 | Saving one sender's snapshot dropped a concurrent canvas edit. Merge real document updates and check both edits survive.                                      |
| [#36594](https://github.com/open-webui/open-webui/pull/36594)                                                                 | A writer could choose sharing on a subfolder owned by someone else. Verify ordinary creation succeeds and the sharing override is denied.                     |

The fork also carries a local fix for [#36624](https://github.com/open-webui/open-webui/issues/36624).
A streamed answer quoting a reasoning marker in Markdown code could be saved
partly as reasoning, hiding the rest of the answer after reload. The fix
checks code spans and fenced blocks for default markers. It preserves
explicit model settings and existing history. The browser test checks
literal examples followed by genuine reasoning in one saved answer.
Compare the next official parser against these cases and retire the local
patch when they pass upstream.

Keep inactive integrations out of the default profile. If using Entra SCIM,
qualify [group membership preservation](https://github.com/open-webui/open-webui/pull/36560)
before synchronization. Check [MCP OAuth](https://github.com/open-webui/open-webui/issues/36559)
and [its upstream fix](https://github.com/open-webui/open-webui/pull/36607)
against the registered issuer. Keep issuer validation enabled. For external
vector stores, check [read-only permissions](https://github.com/open-webui/open-webui/pull/36537)
with a second account. Revisit [pinning performance](https://github.com/open-webui/open-webui/pull/36568),
image handling, browser sessions and proxy changes on the next release.

No equivalent open feature surfaced in the review. Track
[retention discussions](https://github.com/open-webui/open-webui/discussions/12091)
and [new issues](https://github.com/open-webui/open-webui/issues?q=is%3Aissue+retention).
Reassess native retention against scheduling, preview, protection, audit and
recovery requirements before retiring any fork-specific schema or jobs.

## Take an official release

Keep `main` as the official baseline. Start integrations and fixes from
`fork/stable`. Review [releases](https://github.com/open-webui/open-webui/releases),
[security advisories](https://github.com/open-webui/open-webui/security/advisories),
[bugs](https://github.com/open-webui/open-webui/issues?q=is%3Aissue+is%3Aopen+label%3Abug)
and [PRs](https://github.com/open-webui/open-webui/pulls) weekly. Triage
urgent security or data-loss fixes immediately. Group ordinary updates in a
monthly integration window. Prefer official stable tags. Require a reproduced
failure and a focused regression test for an early backport.

In a new checkout, configure the official remote once.

```bash
git remote add upstream https://github.com/open-webui/open-webui.git
git remote set-url --push upstream DISABLED
git config remote.upstream.tagOpt --no-tags
```

Discover and preview the newest numeric release tag. Confirm that GitHub has
published the release and the matching container images before integrating it.

```bash
git switch fork/stable
git status --short --branch
make fork-sync-check
```

To select a specific tag, run `make fork-sync-check VERSION=v0.14.1`.
The preview fetches the tag from the official repository. It lists overlapping
paths and migrations, simulates a merge of committed HEAD and checks the
prospective Alembic graph. It leaves local source files and the branch
unchanged. For a new tag, use a short-lived integration branch with a clean
checkout. Set `VERSION` to the reviewed tag. Resolve conflicts and any split heads on that branch.

```bash
git switch -c "sync/$VERSION"
git merge --no-ff "$VERSION"
git diff --stat "$VERSION"..HEAD
docker buildx imagetools inspect "ghcr.io/open-webui/open-webui:$VERSION"
```

1. Review the changelog and upstream diff. Verify release provenance, image digest and OCI revision. Move the old official pins to `PREVIOUS_*` in `release.env`, then update `UPSTREAM_*` and `FORK_HEAD`. Keep the previous deployed fork image and matching snapshots separately.
2. Check both migration histories. If they diverge, add a new explicit merge revision after reviewing data operations on both branches. Preserve deployed revision IDs. Update migration fixtures for the old official release, previous fork, new official release and clean install. Recheck uploaded objects, shared grants, model metadata and all newly introduced reference tables.
3. Review the npm, Python, CPU wheel and Pyodide inputs, image build stages, default security settings and inherited workflows. Compare patch IDs with upstream. Resolve superseded backports and regenerate locks and third-party notices. Commit the intended build and test inputs.
4. Run all checks below and review every failure. Keep the branch out of production while any blocking condition remains. Merge accepted integrations back into `fork/stable` with history intact. Rebuild and recheck the actual final commit. Never rebase a published stable branch or publish upstream-style `v*` tags from the fork.

```bash
make fork-check
make fork-lint
make fork-test
make fork-up
make fork-smoke
make fork-audit
```

## What the qualification covers

The test command builds the application and a separate test image.
Destructive-path tests run only on disposable fixtures. The isolated suite
covers SQLite and PostgreSQL on a private Unix socket, local files, Moto S3,
in-memory Qdrant, protection rules, retries, expired workers and a preview
with 501 chats and 101 attachments during concurrent writes. Chromium tests
the admin policy, worker coordination, browser sign-in, model selection,
streaming and saved chat reload. An offline MiniLM and embedded
Chroma test verifies that deleting a per-file vector leaves an identical ID
in a knowledge collection intact.

Two temporary Compose projects exercise upgrades from each pinned official
image. They check sign-in, member and nonmember access, pins, streamed chat
with a model fixture, shares, file retrieval, a restart, manual and scheduled
simulations, and ordinary deletion. Each preview should identify two chats
and one nine-byte file, with zero retained content removed. Each rehearsal
restores the original snapshot under the matching official image and verifies
login, database integrity and uploads.

## Security and production decision

Read [the dependency review](retention-security.md) alongside the machine reports.
A clean build, synthetic rollback or new release alone cannot qualify production.
Block on any unresolved critical exposure, data loss, unauthorized access,
incorrect migrations, broken core workflow, failed recovery or unreviewed high finding.
No operator approval or production cutover is implied by a local branch name.

## Cutover and recovery

1. **Obtain approval for a private staging restore.** Stop or quiesce writers for a coordinated snapshot. Include the database and sidecars, uploads, vector stores, keys, effective configuration and exact current image. Check checksums and restore into a separate private location with external side effects disabled. Keep real data and credentials out of the synthetic helper and CI.
2. **Verify the restored deployment.** Review folder permissions and old memories with the owners. Test authentication, chat, pinned and archived records, unsharing, retrieval, model IDs, provider behavior and configured tools. Compare latency and memory with the official deployment at equal load. Check that the bounded batches keep up with daily expiry.
3. **Run an extended dry-run trial.** The proposed minimum is seven days with seven successful scheduled simulations and a restart. Require zero unexpected content changes, unexplained skipped runs, lock timeouts or growing retry queues. Review every protection category in [the policy guide](data-retention.md).
4. **Schedule an approved maintenance window.** Stop writers and take a fresh, verified snapshot. Keep traffic closed. Set `FORK_IMAGE` to the tested local release tag after matching its image ID and revision. Append [compose.host.yaml](../deploy/retention/compose.host.yaml) to the existing host Compose configuration on every invocation. Inspect the merged configuration privately. Preserve ports, mounts, secrets, inference dependencies and security settings. Recreate only the WebUI service, with a single migration leader. Avoid mixed-version workers.
5. **Before reopening writes**, verify readiness, migration head, image ID, effective dry-run lock and the core workflows. The host override disables scheduling for new policies. Stored policy rows take precedence over the enable flag. The forced dry-run setting applies even to an existing destructive policy.
6. **If a check fails**, isolate the fork and preserve its state. Restore the entire pre-upgrade snapshot and keys to a clean location with the previous image. Verify integrity, login and retrieval. If writes have resumed, reconcile later changes before restoring. Swapping the image alone cannot undo a migration.

Removing the deployment lock and allowing deletion is a separate operator
decision. Test destructive behavior on disposable data first.
