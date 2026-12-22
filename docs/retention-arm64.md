# Run the retention fork locally

The `fork/stable` branch provides a separate Docker project for development
and evaluation. Its default address is **http://127.0.0.1:3001**. It starts with
synthetic accounts, chats, uploads and an offline model. Retention deletion
is locked off. An existing Open WebUI service can keep running on port 3000.

The [context window](context-window.md) warns before a prompt fills the
selected model's window. This stack allows manual compaction in saved chats
and keeps automatic summaries off.

**Use a separate browser profile for the trial.** The v0.14.3 browser uses
HTTP-only cookies. Two services on the same host can overwrite one another's
cookies even when the ports differ. Expect to sign in again after the upgrade.
Use a unique hostname and HTTPS for a deployment with real data.

Use Linux, Git 2.38 or newer, Make, Python 3.11 or newer, a local Docker Engine
with BuildKit and a recent Docker Compose plugin supporting `up --wait`.
The full CPU image has been tested on Linux ARM64 on DGX Spark. The locks
also contain x86-64 wheels. Requalify other CPUs, especially older ARM boards,
before relying on them. The initial build needs Internet access for the
release images, dependency registries, CPU wheels, Debian snapshots and
the pinned FFmpeg, PyAV, OpenCV, Chroma and protocol compiler downloads.
The media and embedded storage components compile inside Docker with networking off.
Allow ample disk space and memory for Rust, Node and the test images.
No local compiler, Node, PostgreSQL, Python packages, GPU, Ollama or model
server is required.

The [security review](retention-security.md) covers this CPU build. It
uses local-only FFmpeg and ffprobe for audio. PyAV uses the same libraries.
OpenCV provides the image processing and codecs used for OCR. Custom tools
that need OpenCV video capture or other modules require a separate build.
When `VECTOR_DB=chroma`, the
image uses embedded SQLite and HNSW in `$DATA_DIR/vector_db` with WebUI
supplying the embeddings. It omits the Chroma server, CLI and Python SDK.
An existing `CHROMA_HTTP_HOST` stops startup. A remote store needs a
separately reviewed deployment and migration plan.

## First start

From the repository root with a clean checkout and full Git history, run

```bash
make fork-check
make fork-up
make fork-password
```

Open [the local WebUI](http://127.0.0.1:3001) and sign in as
`retention@example.org` using the generated password. Keep the password
private. To reach a remote Docker host, use an SSH tunnel from your workstation,
for example `ssh -N -L 3001:127.0.0.1:3001 user@docker-host`. To choose another
port, export `FORK_PORT` before starting and use the same value for later
commands. Port 3000 is reserved.

1. Select `offline-test-model`. The OpenAI-compatible test service always returns a short synthetic response. It supports streaming and needs no API key.
2. Open **Settings → Admin → Database → Data retention policy** or [go directly to the page](http://127.0.0.1:3001/settings/admin/database). On the unchanged fixture the preview identifies two chats and one 9-byte file. It leaves them in place. The scheduled job defaults to 03:00 Europe/Berlin.
3. On the build with chat locks, open **… → Protect** beside **Pin** on **Synthetic expired**. Reload and verify the padlock in the sidebar. Repeat the preview after ten seconds. With the default policy it now finds one eligible chat and zero eligible files. Choose **Unprotect** to restore the fixture.
4. Run `make fork-smoke`. It checks the migration revision, login, admin access, forced dry-run, model list and streamed response. It leaves the policy and saved chat history alone. It recognizes the previous v0.14.2 trial and reports which release it checks.

`make fork-up` builds or reuses the image identified by the Git commit,
initializes a fresh labeled data volume from the pinned official image on
first use, waits for readiness and verifies the running image. Subsequent
starts reuse the data. Unexpected volumes or Compose projects cause a refusal.
The test service uses its own secret key. The WebUI and model fixture use an
internal network. Only a proxy publishes a port. These commands do not start
the root Compose project or read its `.env`.

If a v0.14.2 trial is already running, building and testing v0.14.3 will leave
it running. Keep the matching checkout for live UI development against the
old backend. Before running `make fork-up`, `make fork-lan` or another start
command on a new release, **stop and back up the trial** as described below.
Startup applies any pending migrations. Use a freshly restored snapshot for
any rollback to the old image.

## Choose a model for each automation run

When creating or editing an automation, choose **Model → Automatic** and save.
Each run refreshes the provider list and considers visible chat models the
owner can access. Loaded models come first. Ties follow the instance defaults,
then the configured model order, then model ID. If no eligible model is
available, the run records an error. The next trigger checks again.

Automatic selection can send prompts to different providers across runs.
Choose a specific model to keep using it. Existing automations keep their
saved selection. API clients can opt in by sending `null` for `data.action.model_id`.

## Group scheduled chats

Open **…** beside **Chats** in the sidebar and choose **Group by → Automation**.
The browser remembers the choice. Choose **None** to see separate rows again.

An automation with two or more matching chats gets one row with a clock and
a chat count. Expand it to open individual chats by creation date and time.
Use **Show more** for older results. The status filter and sort order apply
both to the group and its contents. Pinned chats, folders and search results
keep their existing layout.

Grouping works with saved and future chats. Each chat keeps its own history,
retention protection and menu. An automation that continues a single chat
still has just one entry.

## Everyday development

| Command                               | Use                                                                                                                                                                                   |
| ------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `make fork-status` / `make fork-logs` | Show the local containers or the last 80 log lines per service. Logs may contain private content.                                                                                     |
| `make fork-stop`                      | Stop only `open-webui-retention-dev`. Keep its volumes.                                                                                                                               |
| `make fork-up`                        | Start or return to the committed loopback build and offline model.                                                                                                                    |
| `make fork-dev`                       | Build and start with edits to tracked sources. Stage new application files explicitly. The helper uses a temporary Git index and leaves the real one alone.                           |
| `make fork-ui`                        | With the backend running, use Vite at http://127.0.0.1:5173. Changes under `src` reload from a read-only mount. Stop it with Ctrl+C. Restart it for configuration or package changes. |
| `make fork-build`                     | Build the committed application without starting any services. Record the printed tag, image ID and source fingerprint.                                                               |
| `make fork-lint`                      | Check dependency locks and notices, formatting, localization, Ruff, Vitest and the difference from upstream Svelte diagnostics.                                                       |
| `make fork-test`                      | Run isolated database, browser, audio and vector tests and three official upgrade and rollback rehearsals. The development stack can stay up.                                         |
| `make fork-audit`                     | Scan the npm graphs and application image, including Chroma's native dependencies. Review `artifacts/retention/review.txt` and the JSON reports.                                      |
| `make fork-sync-check`                | Find the newest stable tag and preview the Git merge and migration heads. Set `VERSION=v0.14.3` for a specific tag.                                                                   |

Use the `fork-` commands in this guide. Plain `make`, `make install` and the
root Compose files use the inherited upstream deployment and may start other
services. The build context contains selected Git paths. Keep secrets,
generated data and credentials outside the checkout. The release tag has the
form `open-webui-retention:0.14.3-<12-character-commit>`. An edited development
snapshot gets an extra `-dev-<fingerprint>` suffix. The UI displays the browser
build fingerprint. The OCI revision records the Git commit.

### Back up the development volume

```bash
make fork-stop
make fork-backup
(cd artifacts/retention/backups && sha256sum --check *.sha256)
make fork-up
```

The helper refuses a mounted volume with a running writer. It archives the
whole synthetic data volume including database sidecars, uploads, vectors,
the application key and test credentials, excluding the separate model cache.
It restores the archive into temporary storage with networking disabled and
checks the fixture ID, keys, migration row and SQLite integrity. The private
tar and checksum are under `artifacts/retention/backups`. Keep both safe.
The application image is separate. To rehearse reversal to an official
release from fresh fixtures, use `make fork-test`. For a live deployment use
the [coordinated recovery procedure](fork-maintenance.md#cutover-and-recovery).

### Optional model connection

Choose the listener and model explicitly. Each command reuses the same
development volume and may briefly interrupt the trial.

| Browser access           | Offline model   | Local OpenAI-compatible provider |
| ------------------------ | --------------- | -------------------------------- |
| Loopback                 | `make fork-up`  | `make fork-model`                |
| Loopback and trusted LAN | `make fork-lan` | `make fork-lan-model`            |

Use Docker Compose with support for `interface_name` and `!override`. Supply
the provider's Docker network, service and model ID in place of these
examples. Use a test credential where possible. Store the key as a single
line in a private file outside this repository. Keep the file available
when restarting the proxy. Use synthetic data only.

```bash
export FORK_MODEL_NETWORK=example_inference
export FORK_MODEL_TARGET=inference:8000
export FORK_MODEL_KEY_FILE="$HOME/.config/openwebui/test-model-key"
chmod 600 "$FORK_MODEL_KEY_FILE"
make fork-model
make fork-smoke FORK_MODEL_ID=example-model
```

For LAN access set the two LAN variables below and use `make fork-lan-model`
in place of `make fork-model`. To switch back to fixed offline replies,
use `make fork-lan` or `make fork-up` and run `make fork-smoke` without a
model ID. A browser refresh may be needed after a provider change.

Only the proxy joins the inference network and reads the key. It listens
on the internal development interface and its own loopback address. It
replaces the placeholder authorization header and forwards only
`GET /v1/models` and `POST /v1/chat/completions`. It allows one active test
generation at a time. Catalog requests can still proceed. The model service
and its GPU capacity are shared with its other clients. The development
database, user sessions and file storage stay separate.

The provider receives the test prompts, relevant chat history and any
attachments included in a request. The smoke check sends one fixed prompt
only when you supply the model ID. In this mode WebUI uses environment
defaults for persistent app configuration. Retention policy and history
stay in their own database tables. Forced dry-run remains enabled.

To keep a previously qualified application during a deployment-only change,
pass `FORK_APP_REVISION=<full-commit-id>` to the chosen start command. The
helper verifies that the application build inputs match the current checkout.
Omit this setting for normal release upgrades.

### Optional LAN access

Prefer the SSH tunnel. On a trusted, isolated LAN only, set `FORK_LAN_IP` to
an address on the Docker host and `FORK_LAN_CIDR` to its allowed private IPv4
subnet. Run `make fork-lan`. This publishes a second HTTP listener on that
address with a source subnet check. Confirm the firewall and actual client
source addresses before use. HTTP provides no transport encryption. Return
to loopback with `make fork-up`. Only `make fork-lan-model` combines LAN
access with the local inference provider.

Use the configured IP and port in the browser. These profiles serve multiple
addresses. The helper clears a fixed `webui.url` only in its labeled synthetic
database, leaving other settings alone. Each browser uses its own request
host for session and WebSocket checks. Vite preserves that host. The allowed
origins are the two loopback addresses and, in LAN mode, the selected LAN
address. Run `make fork-smoke` after switching. It checks each allowed origin
and verifies that a foreign origin cannot renew a browser session. For a live
provider specify `FORK_MODEL_ID` as shown above.

## Troubleshooting

- If initialization refuses an existing volume, inspect its ownership and take a backup. Never relabel a live volume or delete an unknown one to pass the check.
- If a test fails, inspect the printed service logs and the diagnostics in `artifacts/retention`. A stopped test container or an old branch with a different migration head may require its original image and snapshot.
- If Git reports overlapping files or multiple heads during a release preview, follow the [maintenance guide](fork-maintenance.md#take-an-official-release).
- See the [policy and safety guide](data-retention.md) for protection rules, simulated runs and pending work. User-initiated deletion in the development UI still changes test data.
