"""Entry point for make fork-*. Never operates on a host deployment."""

import argparse
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import checks
from release import (
    HERE,
    RELEASE,
    ROOT,
    build,
    fetch_tag,
    git,
    latest_tag,
    matching_revision,
    migration_heads,
    output,
    preflight,
    require,
    require_local_engine,
    run,
    snapshot,
)
from stack import ISOLATED, Stack, check_vector_upgrade, digest, mount

COMMANDS = (
    'check',
    'lint',
    'build',
    'test',
    'audit',
    'dev',
    'up',
    'lan',
    'model',
    'lan-model',
    'ui',
    'smoke',
    'stop',
    'logs',
    'status',
    'password',
    'initialize',
    'backup',
    'sync-check',
)


def preview_merge():
    tag = os.getenv('VERSION') or latest_tag()
    print(f'Pinned {RELEASE["UPSTREAM_TAG"]}. Checking official tag {tag} against committed HEAD.')
    sha = fetch_tag(tag)
    ref = RELEASE['UPSTREAM_COMMIT']
    changed = set(git('diff', '--name-only', ref, sha).splitlines())
    overlap = changed & set(git('diff', '--name-only', ref, 'HEAD').splitlines())
    migrations = sorted(p for p in changed if '/migrations/versions/' in p)
    print(f'{tag} at {sha} changes {len(changed)} files, including {len(overlap)} fork files')
    for path in sorted(overlap | set(migrations)):
        print(path)
    merged = subprocess.run(
        ['git', 'merge-tree', '--write-tree', '--name-only', 'HEAD', sha], cwd=ROOT, capture_output=True, text=True
    )
    require(merged.returncode == 0, f'Git merge needs attention\n{merged.stdout}{merged.stderr}')
    heads = migration_heads(merged.stdout.strip())
    print('Merged Alembic heads', ', '.join(sorted(heads)))
    require(len(heads) == 1, 'Create a merge migration joining the heads on the integration branch')
    print('No Git conflicts and a single Alembic head. Review locks, patches and release.env before merging.')


def backup(stack, token):
    require(token, 'No synthetic volume to back up')
    require(not output('docker', 'ps', '-q', '--filter', 'volume=' + stack.volume), 'Run make fork-stop first')
    directory = ROOT / 'artifacts' / 'retention' / 'backups'
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / f'{stack.volume}-{time.time_ns()}.tar'
    with tempfile.NamedTemporaryFile(dir=directory) as tar:
        run(
            *ISOLATED,
            *mount(stack.volume, True),
            RELEASE['UPSTREAM_IMAGE'],
            'tar',
            '-cf',
            '-',
            '-C',
            '/app/backend/data',
            '.',
            stdout=tar,
        )
        checksum = digest(tar)
        # An anonymous volume, removed by --rm, lets SQLite replay WAL files in isolation.
        run(
            *ISOLATED,
            '-i',
            '--read-only',
            '--mount',
            'type=volume,target=/restore,volume-nocopy',
            '-w',
            '/restore',
            RELEASE['UPSTREAM_IMAGE'],
            'sh',
            '-ec',
            'tar -xf - && exec python -B -c "$1" "$2"',
            'sh',
            """
import sqlite3, sys
from pathlib import Path
assert Path('.retention-fixture').read_text() == sys.argv[1]
for name in ['.webui_secret_key', '.test-password', 'webui.db']:
    assert Path(name).stat().st_size
with sqlite3.connect('file:webui.db?mode=rw', uri=True) as db:
    assert db.execute('pragma integrity_check').fetchall() == [('ok',)]
    head, = db.execute('select version_num from alembic_version').fetchall()
    print('Restored and verified the test database at migration', head[0])
""",
            token,
            stdin=tar,
        )
        os.link(tar.name, path)
        path.with_suffix('.sha256').write_text(f'{checksum}  {path.name}\n')
    print(f'Synthetic volume backup saved to {path}. Keep it private.')


def tests(ref, revision, image):
    test_image = build(ref, revision, 'tests')
    for script in ('test_retention.py', 'retention_browser.py'):
        run(*ISOLATED, '--shm-size=512m', test_image, 'python', 'tests/' + script, timeout=600)
    for script in ('media.py', 'vectors.py'):
        run(
            *ISOLATED,
            '-i',
            '-e',
            'RETENTION_TEST=synthetic',
            image,
            'python',
            '-',
            input=(HERE / script).read_bytes(),
            timeout=240,
        )
    check_vector_upgrade(image)
    for which in ('LEGACY', 'PREVIOUS', 'UPSTREAM'):
        Stack(image, disposable=True).rehearse(which)
    print(f'All three upgrade and rollback rehearsals passed for {image}')


def serve_ui(stack, ref):
    require(stack.check(ports=False), 'Start the isolated backend with make fork-up first')
    require(
        stack.running_base() == RELEASE['UPSTREAM_COMMIT'],
        'The running backend uses a different login protocol. Use matching sources or upgrade the test stack first.',
    )
    with tempfile.TemporaryDirectory() as temp:
        tree = Path(temp) / 'source'
        checks.extract(ref, tree)
        node = checks.tooling('frontend-source', tree)
    print('Opening Vite on http://127.0.0.1:5173. Stop with Ctrl+C.', flush=True)
    run(
        'docker',
        'run',
        '--rm',
        '--init',
        '--name',
        stack.name + '-ui',
        '--network',
        stack.name + '_local',
        '--network',
        stack.name + '_default',
        '-p',
        '127.0.0.1:5173:5173',
        '-v',
        f'{ROOT / "src"}:/app/src:ro',
        '-e',
        'WEBUI_BACKEND_URL=http://webui:8080',
        '--memory=8g',
        '--cpus=3',
        node,
        'sh',
        '-ec',
        """export npm_package_version="$(node -p 'require("./package.json").version')"
        node_modules/.bin/svelte-kit sync
        exec node_modules/.bin/vite dev --host 0.0.0.0 --port 5173 --strictPort""",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=COMMANDS)
    action = parser.parse_args().action
    if action == 'sync-check':
        return preview_merge()

    lan = action in ('lan', 'lan-model')
    model = action in ('model', 'lan-model')
    start = action in ('dev', 'up') or lan or model
    local = Stack('open-webui-retention:unselected', lan=lan, model=model)
    if action in ('status', 'logs', 'stop', 'password', 'backup', 'smoke'):
        require_local_engine()
        token = local.check(ports=False)
        if action == 'backup':
            return backup(local, token)
        if action == 'smoke':
            require(token, 'Run make fork-up first')
            return local.smoke(os.getenv('FORK_MODEL_ID', ''))
        if action == 'password':
            require(token, 'Missing synthetic volume')
            local.compose('exec', '-T', 'webui', 'cat', '/app/backend/data/.test-password')
            print()
            return
        commands = {'logs': ['logs', '--tail=80'], 'stop': ['stop'], 'status': ['ps', '-a']}
        return local.compose(*commands[action])

    preflight()
    ref, revision = snapshot(development=action in ('dev', 'ui'))
    if action == 'ui':
        try:
            return serve_ui(local, ref)
        except KeyboardInterrupt:
            return
        except subprocess.CalledProcessError as error:
            if error.returncode not in (130, 143):
                raise
            return
    if action in ('lint', 'test', 'check'):
        run(sys.executable, '-B', HERE / 'test_helpers.py', '-v')
    if start or action in ('check', 'initialize'):
        token = local.check()
        if action == 'check':
            print('Source, database, Docker, port and volume checks passed.')
            return
        if action == 'initialize':
            require(not token, 'A synthetic volume already exists')
            local.initialize()
            return
    if action == 'lint':
        return checks.lint(ref)
    if start and action != 'dev' and os.getenv('FORK_APP_REVISION'):
        ref = revision = matching_revision(ref, os.environ['FORK_APP_REVISION'])
    image = build(ref, revision)
    if action == 'test':
        return tests(ref, revision, image)
    if action == 'audit':
        return checks.audit(ref, image)
    if start:
        stack = Stack(image, lan=lan, model=model)
        stack.start(token or stack.initialize())
        print('Run make fork-password to display the generated synthetic password.')


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'Fork command stopped. {error}')
