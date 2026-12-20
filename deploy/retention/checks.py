"""Reproducible checks against a pristine upstream checkout and the fork."""

import json
import subprocess
import tempfile
from pathlib import Path

from diagnostics import compare, parse
from release import HERE, RELEASE, ROOT, archive, fingerprint, INPUTS, inspect, require, run

REPORTS = ROOT / 'artifacts' / 'retention'
DOCKER = ['docker', 'run', '--rm', '--init', '--cpus=3', '--memory=10g', '--pull=never']


def tooling(target, tree):
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / 'id'
        run(
            'docker',
            'build',
            '-q',
            '--target',
            target,
            '-f',
            HERE / 'Dockerfile',
            '--iidfile',
            path,
            '--build-arg',
            'UPSTREAM_IMAGE=' + RELEASE['UPSTREAM_IMAGE'],
            tree,
        )
        return path.read_text().strip()


def extract(revision, tree):
    tree.mkdir()
    with tempfile.TemporaryFile() as tar:
        archive(revision, [], tar)
        run('tar', '-xf', '-', '-C', tree, stdin=tar)


def backend(tree, locks):
    image = tooling('lint-tools', tree)
    command = [*DOCKER, '-v', f'{tree}:/src:ro']
    run(
        *command,
        '--network=none',
        '-w',
        '/src',
        image,
        'sh',
        '-ec',
        """
        ruff format --check --no-cache .
        ruff check --no-cache --select=F --ignore=F401,F403,F405,F541,F811,F841 .
        uv lock --check --offline
    """,
    )
    if locks:
        run(
            *command,
            image,
            'bash',
            '-ec',
            """
            cp -r /src/backend .
            bash backend/update-locks.sh
            for lock in requirements.lock requirements-slim.lock requirements-licenses.json; do
                diff -u /src/backend/$lock backend/$lock
            done
        """,
            timeout=900,
        )


def frontend(tree, fork):
    image = tooling('dependencies', tree)
    command = [
        *DOCKER,
        '--network=none',
        '-e',
        'NODE_OPTIONS=--max-old-space-size=8192',
        '-v',
        f'{tree}:/src:ro',
        image,
        'sh',
        '-ec',
    ]
    if fork:
        # Regenerate in a disposable filesystem. Even new locale files must be detected.
        log = REPORTS / 'format.log'
        with log.open('wb') as stream:
            result = subprocess.run(
                [
                    *command,
                    """
                cp -r /src/. /app
                npm run format
                npm run i18n:parse
                diff -qr -x node_modules -x .svelte-kit /src /app
            """,
                ],
                stdout=stream,
                stderr=subprocess.STDOUT,
            )
        if result.returncode:
            print(log.read_text()[-2400:])
            raise RuntimeError(f'Formatting or translation generation failed, see {log}')
        print('Formatting and locale generation left the fork unchanged', flush=True)

    run(
        *command,
        """
        cp -r /src/. /app
        node_modules/.bin/svelte-kit sync
        # Vitest 1 has a minimum worker option that was removed in 4.
        options=
        case "$(node -p 'require("vitest/package.json").version')" in
            1.*) options=--minWorkers=1 ;;
        esac
        npm run test:frontend -- --run $options --maxWorkers=2 --reporter=json --outputFile=/tmp/result.json
        node -e 'const r = require("/tmp/result.json");
          if (!r.success || r.numPassedTests < Number(process.argv[1]) || r.numFailedTests) process.exit(1);
          console.log(r.numPassedTests, "frontend tests passed");' "$1"
    """,
        'sh',
        '28' if fork else '4',
    )

    path = REPORTS / f'{tree.name}.txt'
    with path.open('wb') as stream:
        result = subprocess.run(
            [
                *command,
                """
            cp -r /src/. /app
            node_modules/.bin/svelte-kit sync >&2
            # Node can exit before the Docker stdout pipe drains a long report.
            # Write to a regular file first, then forward the complete report and original status.
            status=0
            node_modules/.bin/svelte-check --tsconfig ./tsconfig.json --output machine > /tmp/check.txt || status=$?
            cat /tmp/check.txt
            exit "$status"
        """,
            ],
            stdout=stream,
            timeout=600,
        )
    return parse(tree, path.read_text(), result.returncode)


def lint(ref, locks=True):
    REPORTS.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory() as temp:
        base, fork = Path(temp) / 'upstream', Path(temp) / 'fork'
        extract(RELEASE['UPSTREAM_COMMIT'], base)
        extract(ref, fork)
        backend(fork, locks)
        compare(frontend(base, False), frontend(fork, True))
    print(f'Diagnostic reports saved in {REPORTS}', flush=True)


def image_findings(report, revision, source):
    labels = report['Metadata']['ImageConfig']['config']['Labels']
    require(labels.get('org.opencontainers.image.revision') == revision, 'Scan is for another revision')
    require(labels.get('retention.source') == source, 'Scan is for another source tree')
    results = report['Results']
    require({'python-pkg', 'debian'} <= {result['Type'] for result in results}, 'Missing OS or Python scan')
    return vulnerability_rows(results)


def chroma_findings(report, inventory):
    results = report['Results']
    scanned = {
        (package['Name'], package['Version'])
        for result in results
        if result['Type'] == 'cargo'
        for package in result.get('Packages', [])
    }
    expected = {(component['name'], component['version']) for component in inventory['components']}
    require(any(name == 'chromadb_rust_bindings' for name, _ in expected), 'Missing Chroma binding')
    require(expected <= scanned, 'Incomplete Chroma Cargo scan')
    return vulnerability_rows(results)


def vulnerability_rows(results):
    findings = []
    for result in results:
        vulns = result.get('Vulnerabilities') or []
        critical = [v for v in vulns if v['Severity'] == 'CRITICAL']
        print(result['Type'], len(critical), 'critical,', sum(v['Severity'] == 'HIGH' for v in vulns), 'high')
        for item in critical:
            print(item['PkgName'], item['InstalledVersion'], item['VulnerabilityID'])
        for item in vulns:
            if item['Severity'] in ('CRITICAL', 'HIGH'):
                findings.append(
                    (
                        item['Severity'],
                        result['Type'],
                        item['PkgName'],
                        item['InstalledVersion'],
                        item['VulnerabilityID'],
                        item.get('FixedVersion') or 'no fix listed',
                        item.get('PrimaryURL', ''),
                    )
                )
    return sorted(findings)


def scan(scanner, cache, source, kind, output):
    with output.open('wb') as stream:
        run(
            *DOCKER,
            '--network=none',
            '-v',
            f'{cache}:/cache',
            '-v',
            f'{source}:/input:ro',
            scanner,
            '--cache-dir',
            '/cache',
            kind,
            '--offline-scan',
            '--skip-db-update',
            '--skip-java-db-update',
            '--scanners',
            'vuln',
            '--no-progress',
            '--format',
            'json',
            '--input' if kind == 'image' else '--list-all-pkgs',
            '/input',
            stdout=stream,
            timeout=600,
        )
    return json.loads(output.read_text())


def audit(ref, image):
    REPORTS.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory() as temp:
        tree = Path(temp) / 'fork'
        extract(ref, tree)
        node = tooling('dependencies', tree)
        passed = True
        summary = [f'Revision {ref}', f'Image {image} {inspect("image", image)["Id"]}']
        review = REPORTS / 'review.txt'
        review.write_text('\n'.join([*summary, 'Scan incomplete. Do not promote.']) + '\n')
        for name, options in [('npm', []), ('npm-production', ['--omit=dev'])]:
            with (REPORTS / f'{name}.json').open('wb') as stream:
                status = subprocess.run(
                    [*DOCKER, node, 'npm', 'audit', '--json', '--audit-level=critical', *options],
                    stdout=stream,
                    timeout=240,
                )
            report = json.loads((REPORTS / f'{name}.json').read_text())
            findings = report['metadata']['vulnerabilities']
            require(report['metadata']['dependencies']['total'] > 0, 'Empty npm audit')
            print(name, findings, flush=True)
            summary.append(f'{name} {findings["critical"]} critical, {findings["high"]} high')
            for package, issue in report['vulnerabilities'].items():
                if issue['severity'] in ('critical', 'high'):
                    summary.append(f'  {package} {issue["severity"]} {issue["range"]}')
            passed &= status.returncode == 0 and findings['critical'] == 0

        scanner = 'ghcr.io/aquasecurity/trivy@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36'
        cache = REPORTS / 'trivy-cache'
        cache.mkdir(exist_ok=True)
        run(
            'docker',
            'run',
            '--rm',
            '-v',
            f'{cache}:/cache',
            scanner,
            '--cache-dir',
            '/cache',
            'image',
            '--download-db-only',
            '--no-progress',
            timeout=600,
        )
        # Keep the application image and Docker socket away from the networked scanner.
        with tempfile.NamedTemporaryFile() as tar:
            run('docker', 'image', 'save', image, stdout=tar)
            report = scan(scanner, cache, tar.name, 'image', REPORTS / 'image.json')
        rows = image_findings(report, ref, fingerprint(ref, INPUTS))
        # Trivy image scans do not discover Rust crates in a Python extension.
        inventory = REPORTS / 'chroma.cdx.json'
        with inventory.open('wb') as stream:
            run(*DOCKER, '--network=none', image, 'cat', '/usr/local/share/doc/chroma/chroma.cdx.json', stdout=stream)
        native = scan(scanner, cache, inventory, 'sbom', REPORTS / 'chroma.json')
        rows.extend(chroma_findings(native, json.loads(inventory.read_text())))
        rows.sort()
        critical = sum(row[0] == 'CRITICAL' for row in rows)
        passed &= not critical
        summary.extend(
            [
                f'Trivy image + Chroma {report["CreatedAt"]} {critical} critical, {len(rows) - critical} high',
                'No critical matches. Review high findings.'
                if passed
                else 'Promotion blocked. Review the raw reports.',
                '',
                'Severity | Ecosystem | Package | Installed | Advisory | Fixed in | Reference',
                *(' | '.join(row) for row in rows),
            ]
        )
        review.write_text('\n'.join(summary) + '\n')
        print(f'Audit summary saved in {review}')
        require(passed, f'Audit blocks promotion. Review {REPORTS}')
