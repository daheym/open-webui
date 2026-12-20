"""Isolated local Compose lifecycle and a disposable upgrade and rollback drill."""

import hashlib
import ipaddress
import os
import re
import secrets
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

from release import HERE, RELEASE, ROOT, inspect, official, output, require, run

DEV = 'open-webui-retention-dev'
LABEL = 'io.openwebui.retention'
DATA = '/app/backend/data'
ISOLATED = ['docker', 'run', '--rm', '--init', '--network', 'none', '--pull', 'never', '--cpus=2', '--memory=6g']
ENV = [
    '-e',
    'RETENTION_TEST=synthetic',
    '-e',
    'OFFLINE_MODE=true',
    '-e',
    'DATA_RETENTION_FORCE_DRY_RUN=true',
    '-e',
    'DATA_RETENTION_DRY_RUN=true',
    '-e',
    'ENABLE_OPENAI_API=false',
    '-e',
    'ENABLE_OLLAMA_API=false',
    '-e',
    f'WEBUI_SECRET_KEY_FILE={DATA}/.webui_secret_key',
    '-e',
    f'DATABASE_URL=sqlite:///{DATA}/webui.db',
    '-e',
    'EMBEDDING_MODEL_TRUST_REMOTE_CODE=false',
    '-e',
    'RERANKING_MODEL_TRUST_REMOTE_CODE=false',
]


def private_network(address, cidr):
    ip = ipaddress.IPv4Address(address)
    net = ipaddress.IPv4Network(cidr)
    allowed = ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')
    require(
        ip in net and any(net.subnet_of(ipaddress.IPv4Network(block)) for block in allowed),
        'Choose a private LAN address and its allowed subnet',
    )
    return str(ip), str(net)


def ready(test, description):
    for _ in range(90):
        try:
            if test():
                return
        except OSError:
            pass
        time.sleep(2)
    raise RuntimeError(f'Timed out waiting for {description}')


def marker(volume):
    info = inspect('volume', volume)
    if not info:
        return None
    labels = info.get('Labels') or {}
    token = labels.get('retention.fixture', '')
    require(
        labels.get(LABEL) == volume and re.fullmatch(r'[0-9a-f]{32}', token), f'Refusing unrecognized volume {volume}'
    )
    return token


def create_volume(volume):
    require(marker(volume) is None, f'Refusing to overwrite {volume}')
    nonce = secrets.token_hex(16)
    run('docker', 'volume', 'create', '--label', f'{LABEL}={volume}', '--label', f'retention.fixture={nonce}', volume)
    require(marker(volume) == nonce, f'Volume ownership changed for {volume}')
    return nonce


def mount(volume, read_only=False):
    return ['--mount', f'type=volume,source={volume},target={DATA},volume-nocopy' + (',readonly' if read_only else '')]


def seed(volume, image, head, token):
    run(
        *ISOLATED,
        '-i',
        *mount(volume),
        *ENV,
        '-e',
        f'FIXTURE_ID={token}',
        '-e',
        f'EXPECTED_HEAD={head}',
        image,
        'python',
        '-',
        input=(HERE / 'seed.py').read_bytes(),
        timeout=240,
    )


def check_vector_upgrade(image):
    upstream = official()
    volume = f'open-webui-retention-ci-vectors-{secrets.token_hex(6)}'
    token = create_volume(volume)
    try:
        for phase, target in [('seed', upstream), ('upgrade', image), ('reopen', upstream)]:
            require(marker(volume) == token, 'Vector fixture volume changed')
            run(
                *ISOLATED,
                '-i',
                *mount(volume),
                *ENV,
                '-e',
                f'FIXTURE_ID={token}',
                target,
                'python',
                '-',
                phase,
                input=(HERE / 'chroma_compat.py').read_bytes(),
                timeout=240,
            )
        print('Persisted Chroma upgrade and reopen with the official SDK passed.')
    finally:
        require(marker(volume) == token, 'Refusing to remove an unknown vector volume')
        run('docker', 'volume', 'rm', volume)


def digest(archive):
    archive.seek(0)
    checksum = hashlib.sha256()
    for chunk in iter(lambda: archive.read(1024 * 1024), b''):
        checksum.update(chunk)
    archive.seek(0)
    return checksum.hexdigest()


class Stack:
    def __init__(self, image, *, disposable=False, lan=False, model=False):
        self.disposable = disposable
        self.name = f'open-webui-retention-ci-{secrets.token_hex(6)}' if disposable else DEV
        self.image = image
        self.volume = self.name + '-data'
        self.port = int(os.getenv('FORK_PORT', '3001'))
        if disposable:
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                self.port = sock.getsockname()[1]
        require(1024 <= self.port <= 65535 and self.port != 3000, 'Choose an unused port other than 3000')
        self.url = f'http://127.0.0.1:{self.port}'
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('COMPOSE_', 'FORK_'))}
        self.env.update(FORK_IMAGE=image, FORK_VOLUME=self.volume, FORK_PORT=str(self.port))
        self.files = ['-f', HERE / 'compose.yaml']
        if lan:
            ip, net = private_network(os.getenv('FORK_LAN_IP', ''), os.getenv('FORK_LAN_CIDR', ''))
            self.env.update(FORK_LAN_IP=ip, FORK_LAN_CIDR=net)
            self.files.extend(['-f', HERE / 'compose.lan.yaml'])

        if model:
            require(not disposable, 'Disposable checks must use the offline fixture')
            network = os.environ.get('FORK_MODEL_NETWORK', '')
            target = os.environ.get('FORK_MODEL_TARGET', '')
            key = Path(os.environ.get('FORK_MODEL_KEY_FILE', '')).expanduser().resolve()
            match = re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*:([0-9]{1,5})', target)
            require(match and 1 <= int(match.group(1)) <= 65535, 'Set FORK_MODEL_TARGET to a service name and port')
            require(
                network
                and network not in {'host', 'none', 'bridge', self.name + '_default', self.name + '_local'}
                and inspect('network', network),
                'Set FORK_MODEL_NETWORK to the provider Docker network',
            )
            require(
                key.is_file()
                and not key.is_relative_to(ROOT)
                and key.stat().st_size
                and not key.stat().st_mode & 0o077,
                'Set FORK_MODEL_KEY_FILE to a nonempty private file (mode 600) outside the checkout',
            )
            # Compose bind mounts file secrets with the host file's numeric ownership.
            owner = key.stat()
            self.env.update(
                FORK_MODEL_NETWORK=network,
                FORK_MODEL_TARGET=target,
                FORK_MODEL_KEY_FILE=str(key),
                FORK_MODEL_PROXY_USER=f'{owner.st_uid}:{owner.st_gid}',
            )
            self.files.extend(['-f', HERE / 'compose.model.yaml'])

    def compose(self, *args, **kwargs):
        return run(
            'docker', 'compose', '--env-file', '/dev/null', '-p', self.name, *self.files, *args, env=self.env, **kwargs
        )

    def check(self, ports=True):
        self.compose('config', '-q')
        containers = output('docker', 'ps', '-aq', '--filter', 'label=com.docker.compose.project=' + self.name)
        owns_port = False
        for cid in containers.splitlines():
            item = inspect('container', cid)
            labels = item['Config']['Labels']
            require(not self.disposable and labels.get(LABEL) == 'synthetic', 'Compose project already in use')
            for bindings in ((item.get('NetworkSettings') or {}).get('Ports') or {}).values():
                owns_port |= any(b['HostIp'] == '127.0.0.1' and b['HostPort'] == str(self.port) for b in bindings or [])
        token = marker(self.volume)
        require(not self.disposable or token is None, 'Test volume already exists')
        cache = inspect('volume', self.name + '_cache')
        if cache:
            require(
                not self.disposable and (cache.get('Labels') or {}).get('com.docker.compose.project') == self.name,
                'Unexpected cache volume',
            )
        if ports and not owns_port:
            with socket.socket() as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(('127.0.0.1', self.port))
        return token

    def initialize(self):
        image = official()
        token = create_volume(self.volume)
        seed(self.volume, image, RELEASE['UPSTREAM_HEAD'], token)
        return token

    def start(self, token):
        require(token and marker(self.volume) == token, 'Missing synthetic data volume')
        run(
            *ISOLATED,
            *mount(self.volume, True),
            self.image,
            'python',
            '-c',
            f"from pathlib import Path; assert Path('{DATA}/.retention-fixture').read_text() == '{token}'",
        )
        self.compose('up', '-d', '--no-build', '--wait', '--wait-timeout', '210')
        self.wait()
        self.script(ROOT / 'backend/tests/retention_origin.py')
        print(f'{self.url}  retention@example.org', flush=True)

    def wait(self):
        http = build_opener(ProxyHandler({}))

        def reachable():
            with http.open(self.url + '/ready', timeout=3) as response:
                return response.status == 200

        ready(reachable, self.url)
        actual = self.compose('images', '-q', 'webui', capture=True).decode().strip()
        require(inspect('image', actual)['Id'] == inspect('image', self.image)['Id'], 'Unexpected running image')

    def running_base(self):
        cid = self.compose('ps', '--status', 'running', '-q', 'webui', capture=True).decode().strip()
        require(cid, 'Start the isolated backend with make fork-up first')
        labels = inspect('container', cid)['Config']['Labels']
        require(labels.get(LABEL) == 'synthetic', 'Expected the synthetic WebUI container')
        return labels.get('retention.upstream')

    def smoke(self, model):
        # A checkout can move ahead while an existing dry-run trial is still running.
        base = self.running_base()
        if base == RELEASE['PREVIOUS_COMMIT']:
            tag = RELEASE['PREVIOUS_TAG']
            head = RELEASE['PREVIOUS_FORK_HEAD']
        else:
            require(base == RELEASE['UPSTREAM_COMMIT'], 'Unknown running release. Check make fork-status.')
            tag = RELEASE['UPSTREAM_TAG']
            head = RELEASE['FORK_HEAD']
        print(f'Checking the running {tag} fork at migration {head}', flush=True)
        self.script('smoke.py', model, expected_head=head)

    def script(self, script, *args, expected_head=None):
        self.compose(
            'exec',
            '-T',
            '-e',
            'FIXTURE_ID=' + marker(self.volume),
            '-e',
            'EXPECTED_HEAD=' + (expected_head or RELEASE['FORK_HEAD']),
            'webui',
            'python',
            '-',
            *args,
            input=(HERE / script).read_bytes(),
            timeout=300,
        )

    def rollback(self, image, head, backup, checksum, volume, token):
        require(checksum == digest(backup), 'Backup checksum mismatch')
        run(*ISOLATED, '-i', *mount(volume), image, 'tar', '-xf', '-', '-C', DATA, stdin=backup)
        cid = output(
            *ISOLATED,
            '-d',
            *mount(volume),
            '--mount',
            f'type=volume,target={DATA}/cache',
            *ENV,
            '-e',
            f'FIXTURE_ID={token}',
            '-e',
            f'EXPECTED_HEAD={head}',
            image,
        )
        try:
            ready(
                lambda: (
                    subprocess.run(
                        ['docker', 'exec', cid, 'curl', '-fsS', 'http://127.0.0.1:8080/ready'],
                        capture_output=True,
                        timeout=6,
                    ).returncode
                    == 0
                ),
                'restored release',
            )
            run('docker', 'exec', '-i', cid, 'python', '-', 'rollback', input=(HERE / 'verify.py').read_bytes())
        finally:
            run('docker', 'stop', '-t', '30', cid)

    def rehearse(self, which):
        require(self.disposable, 'A rehearsal needs a disposable project')
        image = official(which)
        head = RELEASE[which + '_HEAD']
        self.check()
        restore = self.name + '-restore'
        owned = {}
        started = False
        try:
            token = owned[self.volume] = create_volume(self.volume)
            seed(self.volume, image, head, token)
            # All writers are stopped. Nothing is copied onto the host filesystem by tar.
            with tempfile.TemporaryFile() as backup:
                run(*ISOLATED, *mount(self.volume, True), image, 'tar', '-cf', '-', '-C', DATA, '.', stdout=backup)
                checksum = digest(backup)
                print(f'{which} offline snapshot SHA256 {checksum}', flush=True)
                started = True
                self.start(token)
                self.smoke('')
                self.script('verify.py')
                self.script('chat.py', 'create')
                self.compose('restart', 'webui')
                self.wait()
                self.script('chat.py', 'reload')
                self.compose('stop')
                owned[restore] = create_volume(restore)
                self.rollback(image, head, backup, checksum, restore, token)
        except Exception:
            if started:
                self.compose('logs', '--tail=50')
            raise
        finally:
            if started:
                self.compose('down', '--volumes', '--timeout', '30')
            for volume, nonce in owned.items():
                require(marker(volume) == nonce, 'Synthetic volume ownership changed')
                run('docker', 'volume', 'rm', volume)
