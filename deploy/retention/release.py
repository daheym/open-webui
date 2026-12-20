"""Git and Docker operations shared by the retention fork commands."""

import ast
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
UPSTREAM = 'https://github.com/open-webui/open-webui.git'
RELEASE = dict(
    line.split('=', 1) for line in (HERE / 'release.env').read_text().splitlines() if line and not line.startswith('#')
)
FRONTEND = [
    'package.json',
    'package-lock.json',
    'tsconfig.json',
    'CHANGELOG.md',
    'vite.config.ts',
    'svelte.config.js',
    'postcss.config.js',
    'tailwind.config.js',
    'i18next-parser.config.ts',
    'src',
    'scripts',
    'crypto',
    'static',
    'backend/requirements-licenses.json',
    'deploy/retention/Dockerfile',
    'deploy/retention/torch-cpu.lock',
    'deploy/retention/release.env',
]
INPUTS = [
    *FRONTEND,
    'deploy/retention/chroma',
    'deploy/retention/opencv-build.lock',
    'deploy/retention/verify_runtime.py',
    'backend/open_webui',
    'backend/start.sh',
    'backend/requirements.lock',
    'backend/requirements.txt',
    'backend/requirements-slim.lock',
    'backend/requirements-slim.txt',
]
TESTS = ['backend/tests']
CHECKED = [
    *INPUTS,
    *TESTS,
    'backend/update-locks.sh',
    'backend/lock-licenses.py',
    'pyproject.toml',
    'uv.lock',
    'deploy/retention',
    'Makefile',
    '.github/workflows',
]


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(*args, capture=False, **kwargs):
    if capture:
        kwargs['stdout'] = subprocess.PIPE
    return subprocess.run(args, cwd=ROOT, check=True, **kwargs).stdout


def output(*args, **kwargs):
    return run(*args, capture=True, **kwargs).decode().strip()


def git(*args, **kwargs):
    return output('git', *args, **kwargs)


def inspect(kind, name):
    result = subprocess.run(['docker', kind, 'inspect', name], capture_output=True, text=True)
    if result.returncode:
        require('no such' in result.stderr.lower(), result.stderr.strip())
        return None
    return json.loads(result.stdout)[0]


def require_local_engine():
    endpoint = (not os.getenv('DOCKER_CONTEXT') and os.getenv('DOCKER_HOST')) or output(
        'docker', 'context', 'inspect', '--format', '{{.Endpoints.docker.Host}}'
    )
    require(endpoint.startswith('unix://'), 'The fork helper requires a local Docker Engine')


def check_host():
    require_local_engine()
    platform = output('docker', 'version', '--format', '{{.Server.Os}}/{{.Server.Arch}}')
    require(platform in ('linux/arm64', 'linux/amd64'), f'Unsupported Docker platform {platform}')
    output('docker', 'compose', 'version')
    directory = Path(output('docker', 'info', '--format', '{{.DockerRootDir}}'))
    space = shutil.disk_usage(directory if os.access(directory, os.R_OK) else ROOT).free / 2**30
    print(f'{platform}, {space:.1f} GiB free', flush=True)
    require(space > 2, 'Insufficient space for Docker builds')


def official(which='UPSTREAM'):
    image = RELEASE[which + '_IMAGE']
    require(re.fullmatch(r'ghcr.io/open-webui/open-webui@sha256:[0-9a-f]{64}', image), 'Pin an official image digest')
    if not inspect('image', image):
        run('docker', 'pull', image)
    info = inspect('image', image)
    labels = info['Config']['Labels']
    require(info['Architecture'] == output('docker', 'version', '--format', '{{.Server.Arch}}'), 'Wrong base platform')
    require(labels['org.opencontainers.image.revision'] == RELEASE[which + '_COMMIT'], 'Wrong base image revision')
    return image


def latest_tag():
    refs = git('ls-remote', '--tags', '--refs', UPSTREAM, 'refs/tags/v*')
    versions = re.findall(r'\trefs/tags/(v[0-9]+\.[0-9]+\.[0-9]+)$', refs, re.MULTILINE)
    require(versions, 'No stable upstream tags found')
    return max(versions, key=lambda version: tuple(map(int, version[1:].split('.'))))


def fetch_tag(tag):
    require(re.fullmatch(r'v\d+\.\d+\.\d+', tag), 'Use a stable official tag such as v0.14.2')
    ref = 'refs/tags/' + tag
    run('git', 'fetch', '--no-tags', UPSTREAM, f'{ref}:{ref}')
    return git('rev-parse', ref + '^{commit}')


def migration_sources(tree):
    directory = 'backend/open_webui/migrations/versions'
    if not tree:
        for path in (ROOT / directory).glob('*.py'):
            yield path.read_bytes()
        return
    data = run('git', 'archive', '--format=tar', tree, '--', directory, capture=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for entry in archive:
            if entry.name.endswith('.py'):
                require(entry.isfile(), 'Expected migrations to be regular files')
                yield archive.extractfile(entry).read()


def migration_heads(tree=None):
    revisions = set()
    parents = set()
    for source in migration_sources(tree):
        for node in ast.parse(source).body:
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                target = node.targets[0] if isinstance(node, ast.Assign) else node.target
                name = getattr(target, 'id', None)
                if name == 'revision':
                    key = ast.literal_eval(node.value)
                    require(key not in revisions, f'Duplicate migration {key}')
                    revisions.add(key)
                if name == 'down_revision':
                    parent = ast.literal_eval(node.value)
                    if parent:
                        parents.update([parent] if isinstance(parent, str) else parent)
    require(not parents - revisions, f'Missing migrations {parents - revisions}')
    return revisions - parents


def preflight():
    check_host()
    tag = RELEASE['UPSTREAM_TAG']
    base = RELEASE['UPSTREAM_COMMIT']
    ref = f'refs/tags/{tag}'
    if subprocess.run(['git', 'show-ref', '--verify', '--quiet', ref], cwd=ROOT).returncode:
        fetch_tag(tag)
    require(git('rev-parse', ref + '^{commit}') == base, 'Pinned release tag and commit differ')
    run('git', 'merge-base', '--is-ancestor', base, 'HEAD')
    require(migration_heads(base) == {RELEASE['UPSTREAM_HEAD']}, 'Review the official migration revision')
    require('v' + json.loads((ROOT / 'package.json').read_text())['version'] == tag, 'Update the release pins')
    require(migration_heads() == {RELEASE['FORK_HEAD']}, 'Review Alembic heads and the pinned fork revision')
    # The build reuses exactly the offline Pyodide distribution bundled by this release.
    run('git', 'diff', '--exit-code', base, '--', 'scripts/prepare-pyodide.js')
    lock = 'package-lock.json'
    pyodide = 'node_modules/pyodide'
    require(
        json.loads(git('show', f'{base}:{lock}'))['packages'][pyodide]
        == json.loads((ROOT / lock).read_text())['packages'][pyodide],
        'Review the Pyodide bundle',
    )
    official()
    print(f'Official base {tag} at {base}, migration head {RELEASE["FORK_HEAD"]}', flush=True)


def snapshot(development=False):
    revision = git('rev-parse', 'HEAD')
    status = git('status', '--porcelain', '--untracked-files=normal', '--', *CHECKED)
    if not status:
        return revision, revision
    require(development, f'Commit changes for a release build, or use make fork-dev for local edits\n{status}')
    untracked = git('ls-files', '--others', '--exclude-standard', '--', *CHECKED)
    require(not untracked, f'Stage new sources explicitly before building\n{untracked}')
    # Keep the real index untouched. Include edits to tracked files only.
    with tempfile.TemporaryDirectory() as temp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(temp) / 'index'))
        git('read-tree', git('write-tree'), env=env)
        git('add', '-u', '--', *CHECKED, env=env)
        return git('write-tree', env=env), revision


def archive(ref, paths, target):
    run('git', 'archive', '--format=tar', ref, '--', *paths, stdout=target)
    target.seek(0)


def fingerprint(ref, paths):
    entries = run('git', 'ls-tree', '-r', '-z', ref, '--', *paths, capture=True)
    return hashlib.sha256(entries).hexdigest()


def matching_revision(ref, revision):
    """Keep a qualified application build across deployment-only changes."""
    require(re.fullmatch(r'[0-9a-f]{40}', revision), 'FORK_APP_REVISION must be a full Git commit ID')
    require(git('rev-parse', revision + '^{commit}') == revision, 'Expected a commit')
    require(fingerprint(revision, INPUTS) == fingerprint(ref, INPUTS), 'Application build inputs differ')
    return revision


def build(ref, revision, target='application'):
    test = target == 'tests'
    paths = [*INPUTS, *TESTS] if test else INPUTS
    fingerprint_id = fingerprint(ref, INPUTS)
    frontend_id = fingerprint(ref, FRONTEND)
    suffix = f'-dev-{fingerprint(ref, paths)[:12]}' if revision != ref else ''
    version = RELEASE['UPSTREAM_TAG'][1:] + '-' + revision[:12] + suffix
    name = 'open-webui-retention:' + version + ('-tests' if test else '')
    labels = {
        'org.opencontainers.image.revision': revision,
        'org.opencontainers.image.version': version,
        'org.opencontainers.image.base.name': RELEASE['UPSTREAM_IMAGE'],
        'retention.source': fingerprint_id,
        'retention.frontend': frontend_id,
        'retention.upstream': RELEASE['UPSTREAM_COMMIT'],
    }
    if test:
        labels['retention.tests'] = fingerprint(ref, TESTS)
    existing = inspect('image', name)
    if not existing:
        args = {
            'UPSTREAM_IMAGE': RELEASE['UPSTREAM_IMAGE'],
            'UPSTREAM_COMMIT': RELEASE['UPSTREAM_COMMIT'],
            'SOURCE_HASH': fingerprint_id,
            'FRONTEND_HASH': frontend_id,
            'SOURCE_REVISION': revision,
            'FORK_VERSION': version,
        }
        with tempfile.TemporaryFile() as tar:
            archive(ref, paths, tar)
            run(
                'docker',
                'build',
                '--target',
                target,
                '-f',
                'deploy/retention/Dockerfile',
                '-t',
                name,
                *[f'--build-arg={k}={v}' for k, v in args.items()],
                *[f'--label={k}={v}' for k, v in labels.items()],
                '-',
                stdin=tar,
            )
    info = inspect('image', name)
    require(all(info['Config']['Labels'].get(k) == v for k, v in labels.items()), f'Unexpected image under {name}')
    print(f'{name} {info["Id"]} source {fingerprint_id}', flush=True)
    return name
