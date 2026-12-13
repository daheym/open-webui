"""Standalone browser acceptance test. Requires a built frontend and Chromium."""

import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

BACKEND = Path(__file__).resolve().parents[1]
BUILD = BACKEND.parent / 'build'
API = '/api/v1/admin/data-retention'


@contextmanager
def isolated_server(root):
    # Pass a bound socket directly to uvicorn to avoid selecting another app's port.
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        url = f'http://127.0.0.1:{sock.getsockname()[1]}'
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(('DATABASE_', 'DATA_RETENTION_', 'WEBUI_', 'REDIS_'))
        }
        env.update(
            DATA_DIR=str(root),
            STATIC_DIR=str(root / ('static-' + str(sock.getsockname()[1]))),
            FRONTEND_BUILD_DIR=str(BUILD),
            DATABASE_URL='sqlite:///' + str(root / 'test.db'),
            WEBUI_SECRET_KEY=secrets.token_hex(32),
            OFFLINE_MODE='true',
            USE_SLIM_DOCKER='true',
            STORAGE_PROVIDER='local',
            ENABLE_DB_MIGRATIONS='true',
            CORS_ALLOW_ORIGIN=url,
        )
        proc = subprocess.Popen(
            [sys.executable, '-m', 'uvicorn', 'open_webui.main:app', '--fd', str(sock.fileno())],
            cwd=BACKEND,
            env=env,
            pass_fds=(sock.fileno(),),
            stdout=subprocess.DEVNULL,
        )
        try:
            with httpx.Client(base_url=url, trust_env=False) as client:
                for _ in range(120):
                    if proc.poll() is not None:
                        raise AssertionError('Test server failed')
                    try:
                        if client.get('/ready').is_success:
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(0.5)
                else:
                    raise AssertionError('Readiness timeout')
            yield url
        finally:
            proc.terminate()
            proc.wait(timeout=45)


def check_replica_claim(root, origin, password):
    with isolated_server(root) as replica:

        def execute(url):
            with httpx.Client(base_url=url, trust_env=False, timeout=20) as client:
                signin = client.post('/api/v1/auths/signin', json={'email': 'test@example.org', 'password': password})
                signin.raise_for_status()
                return client.post(API + '/run', json={'mode': 'cleanup', 'confirm': True}).status_code

        with httpx.Client(base_url=origin, trust_env=False, timeout=20) as client:
            client.post(
                '/api/v1/auths/signin', json={'email': 'test@example.org', 'password': password}
            ).raise_for_status()
            previous = client.get(API + '/status').json()['last_attempt']
            time.sleep(max(0, previous + 11 - time.time()))
            with ThreadPoolExecutor(max_workers=2) as pool:
                codes = sorted(pool.map(execute, [origin, replica]))
            assert codes in ([202, 409], [202, 429]), codes
            for _ in range(50):
                if not client.get(API + '/status').json()['active']:
                    break
                time.sleep(0.2)
            history = client.get(API + '/history').json()
            assert [job['mode'] for job in history] == ['cleanup', 'preview']
            assert history[0]['status'] == 'COMPLETED'


def run():
    if not (BUILD / 'index.html').exists():
        raise RuntimeError('Build the UI before running the browser test')
    with tempfile.TemporaryDirectory() as temp, sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=shutil.which('chromium'))
        root = Path(temp)
        with isolated_server(root) as origin:
            page = browser.new_page(base_url=origin, locale='en-US', color_scheme='dark')
            password = secrets.token_urlsafe(24) + 'A!4'
            signup = page.request.post(
                '/api/v1/auths/signup', data={'name': 'Test', 'email': 'test@example.org', 'password': password}
            )
            assert signup.ok
            page.goto('/health')
            page.evaluate('(token) => localStorage.setItem("token",token)', signup.json()['token'])
            page.goto('/settings/admin/database')
            expect(page.get_by_text('Data retention policy', exact=True)).to_be_visible(timeout=30000)

            def button(label):
                return page.get_by_role('button', name=label, exact=True)

            button('Preview cleanup').click()
            expect(page.get_by_text('COMPLETED', exact=True)).to_be_visible(timeout=15000)
            button('Cleanup history').click()
            expect(page.locator('summary').filter(has_text='preview')).to_be_visible()
            page.get_by_label('Retention period in days', exact=True).first.select_option(label='60')
            with page.expect_response('**' + API + '/config') as saved:
                button('Save').click()
            assert saved.value.json()['retention_days'] == 60
            page.get_by_role('switch', name='Dry-run mode').click()
            button('Save').click()
            expect(page.get_by_text('Confirm permanent deletion')).to_be_visible()
            button('Cancel').click()
            assert page.request.get(API + '/config').json()['dry_run']
            button('Save').click()
            with page.expect_response('**' + API + '/config'):
                button('Confirm').click()
            button('Execute cleanup now').click()
            expect(page.get_by_text('Confirm permanent deletion')).to_be_visible()
            button('Cancel').click()
            assert len(page.request.get(API + '/history').json()) == 1
            check_replica_claim(root, origin, password)
            # Restore test mode before checking the persisted configuration on restart.
            page.get_by_role('switch', name='Dry-run mode').click()
            with page.expect_response('**' + API + '/config'):
                button('Save').click()
            page.close()
        with isolated_server(root) as origin:
            context = browser.new_context(base_url=origin)
            result = context.request.post(
                '/api/v1/auths/signin', data={'email': 'test@example.org', 'password': password}
            )
            assert result.ok
            policy = context.request.get(API + '/config').json()
            assert policy['retention_days'] == 60 and policy['dry_run']
        browser.close()


if __name__ == '__main__':
    run()
