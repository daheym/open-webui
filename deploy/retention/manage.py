"""Entry point for make fork-*. Never operates on a host deployment."""

import argparse
import os
import subprocess
import sys
import time

import checks
from release import HERE, RELEASE, ROOT, build, check_host, fetch_tag, git, preflight, require, run, snapshot
from stack import ISOLATED, Stack, digest, mount

COMMANDS = (
    'check',
    'lint',
    'build',
    'test',
    'audit',
    'dev',
    'up',
    'lan',
    'stop',
    'logs',
    'status',
    'password',
    'initialize',
    'backup',
    'sync-check',
)


def preview_merge():
    tag = os.getenv('VERSION', RELEASE['UPSTREAM_TAG'])
    sha = fetch_tag(tag)
    ref = RELEASE['UPSTREAM_COMMIT']
    changed = set(git('diff', '--name-only', ref, sha).splitlines())
    overlap = changed & set(git('diff', '--name-only', ref, 'HEAD').splitlines())
    migrations = sorted(p for p in changed if '/migrations/versions/' in p)
    print(f'{tag} at {sha} changes {len(changed)} files, including {len(overlap)} fork files')
    for path in sorted(overlap | set(migrations)):
        print(path)
    run('git', 'merge-tree', '--write-tree', '--name-only', 'HEAD', sha)
    print('No Git conflicts. Review migrations, locks, patches and release.env before merging.')


def backup(stack, token):
    require(token, 'No synthetic volume to back up')
    require(not stack.compose('ps', '--status', 'running', '-q', capture=True).strip(), 'Run make fork-stop first')
    directory = ROOT / 'artifacts' / 'retention' / 'backups'
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / f'{stack.volume}-{time.time_ns()}.tar'
    with path.open('x+b') as tar:
        path.chmod(0o600)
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
        path.with_suffix('.sha256').write_text(f'{digest(tar)}  {path.name}\n')
    print(f'Synthetic volume backup saved to {path}. Keep it private.')


def tests(ref, revision, image):
    test_image = build(ref, revision, 'tests')
    for script in ('test_retention.py', 'retention_browser.py'):
        run(*ISOLATED, '--shm-size=512m', test_image, 'python', 'tests/' + script, timeout=600)
    run(
        *ISOLATED,
        '-i',
        '-e',
        'RETENTION_TEST=synthetic',
        image,
        'python',
        '-',
        input=(HERE / 'vectors.py').read_bytes(),
        timeout=240,
    )
    for which in ('PREVIOUS', 'UPSTREAM'):
        Stack(image, disposable=True).rehearse(which)
    print(f'Both upgrade and rollback rehearsals passed for {image}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=COMMANDS)
    action = parser.parse_args().action
    if action == 'sync-check':
        return preview_merge()

    local = Stack('open-webui-retention:unselected', lan=action == 'lan')
    if action in ('status', 'logs', 'stop', 'password', 'backup'):
        check_host()
        token = local.check(ports=False)
        if action == 'backup':
            return backup(local, token)
        if action == 'password':
            require(token, 'Missing synthetic volume')
            local.compose('exec', '-T', 'webui', 'cat', '/app/backend/data/.test-password')
            print()
            return
        commands = {'logs': ['logs', '--tail=80'], 'stop': ['stop'], 'status': ['ps', '-a']}
        return local.compose(*commands[action])

    preflight()
    ref, revision = snapshot(development=action == 'dev')
    if action in ('lint', 'test', 'check'):
        run(sys.executable, '-B', HERE / 'test_helpers.py', '-v')
    if action in ('check', 'initialize', 'dev', 'up', 'lan'):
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
    image = build(ref, revision)
    if action == 'test':
        return tests(ref, revision, image)
    if action == 'audit':
        return checks.audit(ref, image)
    if action in ('dev', 'up', 'lan'):
        stack = Stack(image, lan=action == 'lan')
        stack.start(token or stack.initialize())
        print('Run make fork-password to display the generated synthetic password.')


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'Fork command stopped. {error}')
