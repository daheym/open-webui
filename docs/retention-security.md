# Security review for the retention fork

**20 December 2026 · Local evaluation only. Production remains blocked.**

## v0.14.3 integration

The [v0.14.3 release](https://github.com/open-webui/open-webui/releases/tag/v0.14.3)
includes application security fixes. The image audit still blocks production.
A scan of the ARM64 v0.14.3 fork (`563c586c010c`) and the previous v0.14.2
fork (`ac10f0611f06`) with the same Trivy database found identical critical
and high matches by package, installed version, advisory and severity.
Both images had four critical and 137 high Debian matches, plus two critical
and two high Python matches. The npm audit found zero critical matches,
one high match in the production graph and three high matches in total.

## Scope

These results describe the Linux ARM64 CPU image and the checked-in
dependency graph on the review date. A package match requires an exposure
assessment. The audit command fails on any critical match, including one
whose affected feature is disabled. It contains no local ignore list.

## Repeat the review

Run `make fork-audit` from the clean candidate. Review the revision, image ID,
scan date, package versions, fixed versions and references in
`artifacts/retention/review.txt`. Keep `npm.json`, `npm-production.json`
and `image.json` with the build record. Recheck the reports before any
promotion and whenever a relevant advisory changes. Raw reports can include
image configuration and should stay private.

The helper runs npm audit on the full and production lock graphs. Trivy
downloads its database separately, then scans an exported image with
networking disabled and without access to the Docker socket. It requires
both an OS and a Python result and checks the scanned source and revision.
The scan does not cover the host kernel, third-party tools installed at
runtime, external services or every library bundled inside binary wheels.

## v0.14.2 comparison on 18 December 2026

| Scan                            | Official v0.14.2 | Fork candidate |
| ------------------------------- | ---------------: | -------------: |
| Python critical matches         |                2 |              2 |
| Python high matches             |               10 |              2 |
| Debian critical matches         |                4 |              4 |
| Debian high matches             |              135 |            133 |
| Production npm critical matches |                2 |              0 |
| Production npm high matches     |                9 |              1 |

The ARM64 fork image has the same six critical matches as the official
image. Its 135 high matches are a subset of the official image's 145. Keep
the audit gate closed until the critical findings are addressed and the high
findings reviewed. Both scans used the same Trivy database. Counts represent
package and advisory pairs in Trivy and affected packages in
npm. The npm production graph includes browser build tools that are absent
from the serving container.

## Critical review

| Component and owner                   | Applicability and required action                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| ------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Chroma 1.5.9 · application maintainer | [CVE-2026-45829](https://github.com/advisories/GHSA-f4j7-r4q5-qw2c) and [CVE-2026-45833](https://github.com/advisories/GHSA-36p7-vc44-83pf) concern the Chroma server. The local profile runs an embedded persistent client. The vector test verifies local storage, absence of the server routes and disabled remote model code. Keep the Chroma API private and remote model code off. Verify the actual target separately. Track [Chroma releases](https://github.com/chroma-core/chroma/releases). |
| libxml2 · image maintainer            | Debian tracks [CVE-2026-6653](https://security-tracker.debian.org/tracker/CVE-2026-6653) for the installed trixie build `2.12.7+dfsg+really2.9.14-2.1+deb13u3`. It can affect XML parsing. Media libraries depend on this package. The stable and security repositories offered no newer fixed package in this review. **Hold promotion until patched or the input paths are verified safe.**                                                                                                          |
| libmbedcrypto16 · image maintainer    | [CVE-2026-115490](https://security-tracker.debian.org/tracker/CVE-2026-115490) and [CVE-2026-116375](https://security-tracker.debian.org/tracker/CVE-2026-116375) describe TLS 1.3 behavior. The Debian image contains the crypto component via librist, with no matching Mbed TLS protocol library installed. Recheck native libraries and distribution fixes on each rebuild.                                                                                                                        |
| linux-libc-dev · host operator        | [CVE-2026-143060](https://security-tracker.debian.org/tracker/CVE-2026-143060) concerns the kernel SMB server. This package supplies build headers. Check the actual host's kernel and service exposure through its own update process.                                                                                                                                                                                                                                                                |

The Chroma advisories list no patched version at review time. Two additional
high matches, CVE-2026-45830 and CVE-2026-45831, also require review before
using a remote or multi-tenant Chroma service. Avoid switching vector
backends just to remove a scanner match. Existing embeddings and access
controls would need a separate migration and validation.

## Resolved matches and remaining high priorities

- The v0.14.2 release incorporates the earlier [JWT and OAuth fixes](https://github.com/open-webui/open-webui/pull/36590) and [sentence-transformers update](https://github.com/open-webui/open-webui/pull/36591). These address critical matches in [PyJWT](https://github.com/advisories/GHSA-ffc3-869f-jxw9), [Authlib](https://github.com/advisories/GHSA-6v38-4h7w-rj9h) and [sentence-transformers](https://github.com/advisories/GHSA-jhr6-gm9c-rqjv).
- The additional Python locks update cryptography, filelock, fsspec, datasets, PyArrow and transformers. The CPU build checks package compatibility and native imports, pairs torch and torchaudio 2.10.0 with torchvision 0.25.0, disables automatic embedding model updates and uses hash-verified wheels. Older Raspberry Pi CPUs need separate qualification.
- The image applies the [Debian shadow update](https://security-tracker.debian.org/tracker/CVE-2026-150246) for `passwd` and `login.defs`. The Dockerfile checks the SHA-256 values from the signed Debian security package lists and installs the packages offline. Remove the extra stages once both supported base architectures include the fix. Recheck the distribution and the pins on each release.
- The frontend maintainer updated Vite, Vitest, cross-spawn, DOMPurify and SheetJS. The production npm graph retains one high match in [SvelteKit remote functions](https://github.com/advisories/GHSA-3r8g-jcqq-3p5j). This project builds a static frontend with the experimental remote functions flag off. Revisit when changing adapters or moving to the next major version.
- The full npm graph has three high matches including Cypress and [extract-zip](https://github.com/advisories/GHSA-jmr9-qjv8-65gv). The Docker build skips Cypress binary installation. The isolated browser suite uses Chromium and Playwright. Keep untrusted archives out of developer tools and follow the [second extraction advisory](https://github.com/advisories/GHSA-7pqw-9j4j-h8q3).
- The image maintainer must assess the Debian high matches listed individually in `review.txt`. Prioritize packages handling user files, media, network traffic, SQLite and authentication. Track the [Debian security tracker](https://security-tracker.debian.org/tracker/) and rebuild using the next reviewed official digest. A new base requires another full test and scan.

## Browser sessions on the LAN

v0.14.2 uses HTTP-only cookies. Use HTTPS for real users, a private signing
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
