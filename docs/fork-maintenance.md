# Maintaining the retention fork

**20 December 2026 · The ARM64 CPU image is a local staging candidate. Production requires target-specific verification and operator approval.**

Use [the Docker guide](retention-arm64.md) to start the isolated build. The
[retention policy](data-retention.md) describes the scope of deletion and the
deployment lock. Keep the existing service and the development stack separate.
The development stack uses synthetic records, forced dry-run and manual-only
[context compaction](context-window.md). It starts with an offline test model
by default and supports an opt-in connection to a local model server.

## Release baseline

The fork integrates [Open WebUI v0.14.3](https://github.com/open-webui/open-webui/releases/tag/v0.14.3)
at `dd63cdd5ee1124ca10ac73bdea8fae7744dc5be5`. [release.env](../deploy/retention/release.env)
pins the image digests, commit IDs and database heads for v0.14.0, v0.14.2
and v0.14.3. The two latest releases share the official database head
`a8c3e5f2d917`. The fork stays at `fc3965e6eba7`. The Docker helper
checks the selected platform and image revision. The application version stays
aligned with upstream. Record the full fork revision, image ID, base digest,
lockfile checksums and test reports together before any deployment.

The [six critical image findings](retention-security.md) are cleared in the
retention build. Check the target kernel, integrations and remaining high
findings before promotion. This build requires local storage when using
Chroma. Confirm the current vector directory and tenant before restarting.
Never clear a remote host setting just to make the application start.

**Plan for a new browser sign-in.** Since v0.14.2 the browser uses HTTP-only cookies and short-lived
access tokens. For a production deployment set the canonical WebUI URL to the browser's actual origin,
including scheme and port. Check any saved URL in Admin Settings before changing
hosts. A persisted value can override the environment. Preserve the signing
key, test refresh after a restart and check native bearer clients separately.
Use separate browser profiles for services sharing a hostname. [Cookies can
cross ports](https://datatracker.ietf.org/doc/html/rfc6265#section-8.5).
The isolated [development profile](retention-arm64.md#optional-lan-access)
uses request hosts and a short list of allowed origins for its multiple listeners.

When upgrading from v0.14.0, also review v0.14.1's changes to folder members'
access to previously saved memories, new notes and automation runs. Review folder
membership and sensitive content **before either an official or a fork upgrade**.
Test a writer, a read-only member and a nonmember. Check model identifiers,
archived accounts and configured integrations. The newer releases contain
security fixes. Plan the official service's security updates independently.
Use a coordinated offline backup. See the [SQLite backup fix](https://github.com/open-webui/open-webui/pull/36498).

### What the thousands of errors mean

The failing `npm run check` runs Svelte and TypeScript static analysis.
Individual diagnostics are separate from failed test cases. The original
v0.14.0 checkout and original retention branch each produced 5,464 errors
and 197 warnings. v0.14.1 produced 5,577 errors and 199 warnings.

| Node 22 check    | Errors | Warnings | Files with diagnostics | Frontend tests |
| ---------------- | -----: | -------: | ---------------------: | -------------: |
| Official v0.14.2 |  5,563 |      210 |                    328 |              4 |
| Fork v0.14.2     |  5,475 |      210 |                    327 |             28 |
| Official v0.14.3 |  5,565 |      210 |                    328 |              4 |
| Fork v0.14.3     |  5,467 |      210 |                    327 |             31 |

`make fork-lint` runs both checkouts with their own locks. It compares
severity, source file, column, diagnostic text, source excerpt and occurrence
count. Lines may move. New diagnostics, duplicates, incomplete output and a
crashed checker fail the comparison. The raw reports remain in
`artifacts/retention/{upstream,fork}.txt`. Keep reviewing conventional
`npm run check` failures when touching upstream code. A passing comparison
does not make the entire project type-correct.

### What the fork owns

- Preserve the [retention migration](../backend/open_webui/migrations/versions/ea4b7f019d32_data_retention.py) and [v0.14.1 merge](../backend/open_webui/migrations/versions/ce255f3d9fbf_merge_retention.py). The [v0.14.2 merge](../backend/open_webui/migrations/versions/94904daed80b_merge_nonce_and_retention.py) joins the upstream nonce revision `a8c3e5f2d917` and previous fork `ce255f3d9fbf` into one head, `94904daed80b`. Both merges preserve deployed revision IDs.
- Keep the [chat protection migration](../backend/open_webui/migrations/versions/fc3965e6eba7_chat_retention_protection.py) after the v0.14.2 merge. Preserve `retention_protected` in the chat and sidebar queries, including folders. Check the [owner controls](data-retention.md#keep-a-chat-and-its-files) after any changes to chat actions. Only the owner may set a lock. An explicit lock must survive unpinning and disabling pin protection.
- Recheck [the context window](context-window.md) when merging changes to the composer, usage counters or summary checkpoints. Test the first request after a manual summary. Verify that manual-only mode suppresses automatic compaction on both chat turns and tool calls and that a failed summary leaves history intact.
- Check [grouped automation chats](retention-arm64.md#group-scheduled-chats) in both sidebar modes. Keep the date and time of each run as its accessible name and its relative update time as the description.
- Preserve the [sidebar folder check](../src/lib/components/layout/Sidebar.svelte) while the folders API can return null on interrupted navigation. The browser test cancels the request and opens the saved chat again.
- Keep the dry-run lock, admin/API checks, ordered attachment retries, active-chat protection, reference rechecks, provider timeouts and database concurrency tests. Avoid holding SQLite's writer lock over remote calls. Preserve the journal and the ordinary chat deletion behavior when integrating upstream changes.
- Maintain [English and German retention strings](../src/lib/i18n/retention.ts) with locale fallback and checks for upstream overrides. Keep generated catalogs clean.
- Keep [the fork lifecycle](../deploy/retention/manage.py) and [PR checks](../.github/workflows/fork.yaml) separate from the inherited Compose deployment. The PR workflow uses read-only repository permissions. Inherited registry, GitHub Release and PyPI publication jobs on this branch require the upstream repository. Review workflow changes before each merge and before publishing any tags.

## Backports and watch list

The release incorporates the earlier backports listed below. Keep their
regression tests. The merge took the official share dialog and updated the
retention client to use the same session helper. The fork retains its tested
transformers 5.10.4 pin in both Python manifests and the CPU dependency locks.
Revisit those pins on each release.

| Patch                                                                                                                         | Local reason and check                                                                                                                                        |
| ----------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [#36590](https://github.com/open-webui/open-webui/pull/36590) · [#36591](https://github.com/open-webui/open-webui/pull/36591) | Update JWT, OAuth and sentence-transformer dependencies. Check login, dependency locks and offline embeddings. Separately qualify any real identity provider. |
| [#36552](https://github.com/open-webui/open-webui/pull/36552)                                                                 | Blank model-generated search queries lost the user's retrieval fallback. Exercise whitespace, empty results and valid queries.                                |
| [#36587](https://github.com/open-webui/open-webui/pull/36587)                                                                 | Bulk unsharing left a chat link and grant when the snapshot row was absent. Verify both are cleared.                                                          |
| [#36545](https://github.com/open-webui/open-webui/pull/36545)                                                                 | Saving one sender's snapshot dropped a concurrent canvas edit. Merge real document updates and check both edits survive.                                      |
| [#36594](https://github.com/open-webui/open-webui/pull/36594)                                                                 | A writer could choose sharing on a subfolder owned by someone else. Verify ordinary creation succeeds and the sharing override is denied.                     |

v0.14.3 incorporates [HTTP polling](https://github.com/open-webui/open-webui/pull/36702)
and [tab lock release](https://github.com/open-webui/open-webui/pull/36704).
Use upstream's session renewal and [return to the open chat](https://github.com/open-webui/open-webui/pull/36706)
after sign-in. The fork limits the cookie fallback to HTTP GET polling with
the browser header when both Origin and Sec-Fetch-Site are absent. Keep
the origin rejection tests. Check a partial reply before the final chunk and
a second tab's renewal after closing the first tab.

Keep the incremental matcher for [literal reasoning tags](https://github.com/open-webui/open-webui/issues/36624).
The upstream fix in v0.14.2 left cases involving multi-backtick code and
quoted markers mixed with genuine markers in a single delta. Test code spans,
quoted fences, every split point and the saved answer after reload.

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

To select a specific tag, run `make fork-sync-check VERSION=v0.14.3`.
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

1. Review the changelog and upstream diff. Verify release provenance, image digest and OCI revision. Move the old official pins to `PREVIOUS_*` and the old fork head to `PREVIOUS_FORK_HEAD` in `release.env`, then update `UPSTREAM_*` and `FORK_HEAD`. Keep `LEGACY_*` aligned with any older deployed release. Keep the previous deployed fork image and matching snapshots separately.
2. Check both migration histories. If they diverge, add a new explicit merge revision after reviewing data operations on both branches. Preserve deployed revision IDs. Update migration fixtures for the old official release, previous fork, new official release and clean install. Recheck uploaded objects, shared grants, model metadata and all newly introduced reference tables.
3. Review the npm, Python, CPU wheel and Pyodide inputs, image build stages, default security settings and inherited workflows. Verify signed FFmpeg sources, Debian hashes and the embedded Chroma tag, Cargo lock and binding changes. Recheck the [runtime guards](../deploy/retention/verify_runtime.py) and the [native inventory](../deploy/retention/chroma/inventory.py). Compare patch IDs with upstream. Resolve superseded backports and regenerate locks and third-party notices. Commit the intended build and test inputs.
4. Run all checks below and review every failure. Keep the branch out of production while any blocking condition remains. Merge accepted integrations back into `fork/stable` with history intact. Rebuild and recheck the actual final commit. Never rebase a published stable branch or publish upstream-style `v*` tags from the fork.

```bash
make fork-check
make fork-lint
make fork-test
make fork-audit
```

These checks use disposable projects. To change the long-running trial,
first [back up its volume](retention-arm64.md#back-up-the-development-volume),
then start the desired profile and run `make fork-smoke`. Record a new test
window when changing the build under evaluation.

## What the qualification covers

The test command builds the application and a separate test image.
Destructive-path tests run only on disposable fixtures. The isolated suite
covers SQLite and PostgreSQL on a private Unix socket, local files, Moto S3,
in-memory Qdrant, protection rules, retries, expired workers and a preview
with 501 chats and 101 attachments during concurrent writes. Chromium tests
the admin policy, worker coordination, HTTP-only cookies, session renewal
after restart, sign-out, model selection, streaming with and without
WebSockets, interrupted tab renewal, saved chat reload, keyboard interaction,
grouped run labels and the mobile protection controls in German. An offline
MiniLM and embedded Chroma test verifies that deleting a per-file vector
leaves an identical ID in a knowledge collection intact. The serving image
also converts WebM, MP4, FLAC and raw PCM, decodes MP3 with Whisper and
splits oversized audio. It exports a text canvas to a PDF and reads the text
back using offline OCR. The [vector tests](../deploy/retention/vectors.py)
cross both write and read batch limits. A [separate compatibility test](../deploy/retention/chroma_compat.py)
opens an official client's persisted HNSW index, updates records with
collection settings intact, checks tenant isolation and reopens the store
with the official client.

Three temporary Compose projects exercise upgrades from v0.14.0, v0.14.2
and v0.14.3. They check sign-in, member and nonmember access, pins, streamed chat
with a model fixture, shares, file retrieval, a restart, manual and scheduled
simulations, and ordinary deletion. Each preview should identify two chats
and one nine-byte file. After the owner locks the chat containing the
attachments, the scheduled simulation should identify one chat and zero
files. No retained content may be removed. Each rehearsal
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
