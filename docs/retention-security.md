# Security review for the retention fork

**20 December 2026 · The Linux ARM64 CPU candidate clears the critical audit gate. Private staging and operator approval remain open.**

## What changed

The [v0.14.3](https://github.com/open-webui/open-webui/releases/tag/v0.14.3)
fork started at `2f21cb09511e` with six critical image matches. The following
results apply to the final serving stage of the [retention Dockerfile](../deploy/retention/Dockerfile).
The generic upstream Dockerfile, development tools, other architectures,
installed extensions, external services and host kernel need separate review.

| Scan                   | Starting critical | Candidate critical | Candidate high |
| ---------------------- | ----------------: | -----------------: | -------------: |
| Debian packages        |                 4 |                  0 |             83 |
| Python distributions   |                 2 |                  0 |              0 |
| Embedded Chroma crates |        Unreported |                  0 |              5 |
| Production npm graph   |                 0 |                  0 |              1 |
| Full npm graph         |                 0 |                  0 |              3 |

Trivy counts package and advisory pairs. Its 88 high matches cover 30
Debian advisories and three Rust advisories. The full npm count includes
the production graph. The original image scan missed Rust dependencies
inside the Python wheel. A separate check of that wheel's inventory also
flagged [ZIP extraction](https://github.com/zip-rs/zip2/security/advisories/GHSA-m665-v7pm-7grj).
The new build omits the Chroma CLI and Swagger UI and rejects a dependency
graph containing either ZIP crate.

## The six image fixes

- [CVE-2026-143060](https://security-tracker.debian.org/tracker/CVE-2026-143060) matched Linux headers. The serving stage purges the headers and compiler. Check the actual host's kernel SMB server separately, as described below.
- [CVE-2026-115490](https://security-tracker.debian.org/tracker/CVE-2026-115490) concerns the Mbed TLS client. Distribution FFmpeg pulled in the crypto component through RIST. A [verified FFmpeg 8.1.4 release](https://ffmpeg.org/download.html) now provides local audio conversion and probing. Its protocols are limited to files, pipes and caching. The serving stage removes RIST and Mbed TLS.
- [CVE-2026-116375](https://security-tracker.debian.org/tracker/CVE-2026-116375) matched the same package for a TLS server issue. The build pins the affected APT package families to negative priority and checks for shared copies, including renamed libraries shipped in wheels.
- [CVE-2026-6653](https://security-tracker.debian.org/tracker/CVE-2026-6653) affects XML parsing. The serving stage removes Debian libxml2 and replaces the PyAV wheel bundling 2.9.13. [PyAV 18.1.1](https://pypi.org/project/av/18.1.1/) retains the audio API used by faster-whisper. The [build check](../deploy/retention/verify_runtime.py) checks shared copies and the versions linked into lxml and xmlsec.
- [CVE-2026-45829](https://github.com/advisories/GHSA-f4j7-r4q5-qw2c) concerns collection creation. The image removes the Chroma Python SDK, server and model loader. The [local binding](../deploy/retention/chroma/embedded.py) builds from the pinned [1.5.9 source](https://github.com/chroma-core/chroma/releases/tag/1.5.9) and accepts no model configuration or schema at creation. WebUI supplies the vectors.
- [CVE-2026-45833](https://github.com/advisories/GHSA-36p7-vc44-83pf) concerns collection updates. Removing the SDK cleared both scanner matches. The binding also omits the collection configuration update method. Updating individual records still works. Existing collection settings stay on disk without invoking a Python embedding function.

Both Chroma advisories listed no patched release at review time. This
profile uses embedded SQLite and HNSW in the existing `vector_db` directory.
Setting `CHROMA_HTTP_HOST` causes startup to fail so an existing remote
store cannot silently appear empty. Keep remote model code and automatic
model updates off. A remote Chroma deployment needs its own security review.
Revisit the local changes when a fixed supported release is available.

## Additional media finding

The package scan missed two more copies of the ASF reader affected by
[CVE-2026-154752](https://security-tracker.debian.org/tracker/CVE-2026-154752).
The ARM64 PyAV 18.1.1 wheel included FFmpeg 8.1.3. The OpenCV 4.13.0.92
wheel included FFmpeg 5.1.6. Both reported ASF support even with a patched
command-line tool installed.

The [CPU build](../deploy/retention/Dockerfile) compiles PyAV against the
same local FFmpeg 8.1.4 libraries as the two commands. It builds
[OpenCV 4.14.0.94](https://pypi.org/project/opencv-python-headless/4.14.0.94/)
with image processing and codecs for OCR, omitting video capture. Review
custom tools that need other OpenCV modules. The build rejects extra FFmpeg
shared libraries in wheels and checks the linked version. Repeat the
[audio and PDF tests](../deploy/retention/media.py) when changing any pin.
Check [upstream media advisories](https://security-tracker.debian.org/tracker/source-package/ffmpeg)
separately on each release.

## Repeat the review

Run `make fork-audit` from the clean candidate. Check the revision, image
ID, scan date, package versions, fixed versions and references in
`artifacts/retention/review.txt`. Keep `npm.json`, `npm-production.json`,
`image.json` and `chroma.cdx.json` with the build record. Raw reports can
include image configuration and should stay private.

The helper audits both npm graphs. Trivy downloads its database separately,
then scans an exported image offline without Docker socket access. The
build binds the native inventory to the extension's SHA-256 digest. The
audit requires OS and Python results, a matching source tree and revision,
and coverage of every Cargo component in the inventory. This includes build
dependencies. Missing coverage or a critical match fails the gate. There
is no ignore list. Recheck on the intended architecture before promotion
and when advisories change. Scanning cannot find every statically linked
library or code installed after the build.

## Host and high findings to review before promotion

**Kernel SMB server.** Check [the host vendor's status](https://ubuntu.com/security/CVE-2026-143060)
against the running kernel. On the target Linux host inspect the configured
driver, loaded module and listeners.

```bash
uname -r
grep '^CONFIG_SMB_SERVER=' "/boot/config-$(uname -r)"
test ! -d /sys/module/ksmbd
ss -H -ltn 'sport = :445'
```

A modular driver can load later. Keep the affected server disabled on a
vulnerable host. If built in, loaded or required, verify a vendor fix and
the effective SMB service before promotion. An empty listener check alone
cannot establish that the kernel is patched.

**Untrusted input and storage.** These paths need explicit checks on a
private restore. The Debian scan lists no fixed versions for its high matches.

- [Expat](https://security-tracker.debian.org/tracker/source-package/expat) has five matches for parser state, entities and attributes. CPython's bundled parser also reports 2.9.0. CalDAV responses and Yandex search results can reach XML parsers. Disable unused integrations, restrict providers to trusted endpoints and review uploaded document parsers. Block untrusted XML paths pending fixes or verified isolation.
- [SQLite](https://security-tracker.debian.org/tracker/source-package/sqlite3) has six matches involving FTS5, changesets and shell recovery. The WebUI database uses 3.46.1. Chroma also builds SQLite 3.46.0 and uses a trigram FTS5 table. The adapter exposes record operations and metadata filters. Keep arbitrary SQL, external changesets, untrusted database files, shell recovery and write access by other containers out of this deployment. Only restore trusted snapshots.

**Service and tool isolation.** Reassess the following if the target differs
from the isolated CPU profile.

- The [curl SSH](https://curl.se/docs/CVE-2026-12064.html) and [connection reuse](https://curl.se/docs/CVE-2026-8458.html) paths require options or authentication absent from the local HTTP probes. Keep probes on loopback with explicit schemes.
- [Git](https://security-tracker.debian.org/tracker/source-package/git), [dpkg](https://security-tracker.debian.org/tracker/source-package/dpkg), [Perl archives](https://security-tracker.debian.org/tracker/CVE-2026-9538) and [infocmp](https://security-tracker.debian.org/tracker/CVE-2025-69720) require repository, source package, archive or terminal operations. Keep developer workflows, untrusted tools, external package installs and shell access out of the service.
- [Mount and namespace utilities](https://security-tracker.debian.org/tracker/source-package/util-linux) and [libacl](https://security-tracker.debian.org/tracker/CVE-2026-54369) need local privilege and file boundary review. Avoid privileged containers, added mount capabilities, host namespaces and user-controlled bind sources. Keep the Docker socket and host filesystems inaccessible.
- The image contains client libraries for [MariaDB](https://security-tracker.debian.org/tracker/source-package/mariadb), [Kerberos](https://security-tracker.debian.org/tracker/CVE-2026-137717), [systemd](https://security-tracker.debian.org/tracker/CVE-2026-16742) and [X11](https://security-tracker.debian.org/tracker/CVE-2026-88806). The local profile runs SQLite with no MySQL client program or replication service, KDC, homed service or X display. Recheck any external database and desktop integrations.
- The embedded engine uses local storage. It serves no [Smithy JSON endpoint](https://aws.amazon.com/security/security-bulletins/2026-067-aws/) and supplies no [revocation list](https://github.com/advisories/GHSA-82j2-j2ch-gfr8) to webpki. Review of the binding found no indexed traversal of PyO3 list or tuple iterators using [the affected methods](https://github.com/advisories/GHSA-36hh-v3qg-5jq4). Recheck these assumptions and the locked crates on every native update.
- [SvelteKit remote functions](https://github.com/advisories/GHSA-3r8g-jcqq-3p5j) are disabled in this static build. Cypress and [extract-zip](https://github.com/advisories/GHSA-jmr9-qjv8-65gv) are development dependencies. The build skips Cypress binary installation and the separate browser suite uses Chromium and Playwright. Keep untrusted archives out of [extraction tools](https://github.com/advisories/GHSA-7pqw-9j4j-h8q3).

## Earlier fixes still in place

The [December baseline review](https://github.com/daheym/open-webui/blob/2f21cb09511e88224f985b5cecd70b1f426c43e6/docs/retention-security.md)
records the v0.14.2 comparison and the original v0.14.3 hold.

- The v0.14.2 release incorporates the earlier [JWT and OAuth fixes](https://github.com/open-webui/open-webui/pull/36590) and [sentence-transformers update](https://github.com/open-webui/open-webui/pull/36591). These address critical matches in [PyJWT](https://github.com/advisories/GHSA-ffc3-869f-jxw9), [Authlib](https://github.com/advisories/GHSA-6v38-4h7w-rj9h) and [sentence-transformers](https://github.com/advisories/GHSA-jhr6-gm9c-rqjv).
- The additional Python locks update cryptography, filelock, fsspec, datasets, PyArrow and transformers. The CPU build checks package compatibility and native imports, pairs torch and torchaudio 2.10.0 with torchvision 0.25.0, disables automatic embedding model updates and uses hash-verified wheels. Older Raspberry Pi CPUs need separate qualification.
- The image applies the [Debian shadow update](https://security-tracker.debian.org/tracker/CVE-2026-150246) for `passwd` and `login.defs`. The Dockerfile checks the SHA-256 values from the signed Debian security package lists and installs the packages offline. Remove the extra stages once both supported base architectures include the fix. Recheck the distribution and the pins on each release.

## Browser sessions on the LAN

The current release uses HTTP-only cookies. Use HTTPS for real users, a private signing
key, an exact canonical URL and explicit CORS origins. A different port
alone cannot isolate cookies. Use a separate hostname or browser profile
for the test site. Keep the optional HTTP listener restricted to a trusted
subnet and synthetic data. Only the multi-address development profile leaves
the WebUI URL empty to use request hosts. Its proxy must preserve the Host
header and each allowed origin must be explicit.

For [polling on plain HTTP](https://github.com/open-webui/open-webui/pull/36702)
the fork accepts the explicit browser marker on HTTP polling GETs when
both Origin and Sec-Fetch-Site are absent. An explicit foreign origin or
cross-site value still faces the upstream checks. Verify reverse proxies
preserve browser origin headers and test the actual deployment before use.

Return to the [rollout checklist](fork-maintenance.md#cutover-and-recovery)
only after documenting fixes or verified absence of exposure. Keep the
official service and its recovery copy available during evaluation.
