"""Standalone browser acceptance test. Requires a built frontend and Chromium."""

import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

import httpx
from playwright.sync_api import expect, sync_playwright
from retention_model import ANSWER, MODEL, WINDOW, Handler, stream_deltas
from retention_origin import use_request_origin

BACKEND = Path(__file__).resolve().parents[1]
BUILD = BACKEND.parent / 'build'
API = '/api/v1/admin/data-retention'


@contextmanager
def local_model():
    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}/v1'
        finally:
            server.shutdown()
            worker.join(timeout=5)


@contextmanager
def isolated_server(root, model_url, listener=None, *, polling=False, manual_only=True):
    # A restart or second worker uses the same signing key as the first worker.
    secret = root / '.test-key'
    if not secret.exists():
        secret.write_text(secrets.token_hex(32))
    # Pass a bound socket directly to uvicorn to avoid selecting another app's port.
    with nullcontext(listener) if listener else socket.socket() as sock:
        if listener is None:
            sock.bind(('127.0.0.1', 0))
        url = f'http://127.0.0.1:{sock.getsockname()[1]}'
        alias = url.replace('127.0.0.1', 'retention.test')
        origin = alias if polling else url
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(('DATABASE_', 'DATA_RETENTION_', 'WEBUI_', 'REDIS_', 'OPENAI_', 'OLLAMA_', 'CHROMA_'))
        }
        env.update(
            DATA_DIR=str(root),
            STATIC_DIR=str(root / ('static-' + str(sock.getsockname()[1]))),
            FRONTEND_BUILD_DIR=str(BUILD),
            DATABASE_URL='sqlite:///' + str(root / 'test.db'),
            WEBUI_SECRET_KEY=secret.read_text(),
            WEBUI_URL='' if polling else origin,
            ENABLE_WEBSOCKET_SUPPORT='false' if polling else 'true',
            ENABLE_OPENAI_API='true',
            OPENAI_API_BASE_URL=model_url,
            OPENAI_API_KEY='synthetic',
            OPENAI_API_CONFIGS='{"0":{"provider":"vllm"}}',
            ENABLE_OLLAMA_API='false',
            ENABLE_CONTEXT_COMPACTION='true',
            CONTEXT_COMPACTION_MANUAL_ONLY=str(manual_only).lower(),
            # Deliberately cross this threshold in an ordinary two-turn chat.
            CONTEXT_COMPACTION_TOKEN_THRESHOLD='5',
            VECTOR_DB='chroma',
            OFFLINE_MODE='true',
            USE_SLIM_DOCKER='true',
            STORAGE_PROVIDER='local',
            ENABLE_DB_MIGRATIONS='true',
            CORS_ALLOW_ORIGIN=f'{url};{alias}',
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
            yield origin
        finally:
            proc.terminate()
            proc.wait(timeout=45)


def check_replica_claim(root, origin, password, model_url):
    with isolated_server(root, model_url) as replica:

        def execute(url):
            with httpx.Client(base_url=url, trust_env=False, timeout=20) as client:
                signin = client.post('/api/v1/auths/signin', json={'email': 'test@example.org', 'password': password})
                client.headers['Authorization'] = 'Bearer ' + signin.raise_for_status().json()['token']
                return client.post(API + '/run', json={'mode': 'cleanup', 'confirm': True}).status_code

        with httpx.Client(base_url=origin, trust_env=False, timeout=20) as client:
            signin = client.post('/api/v1/auths/signin', json={'email': 'test@example.org', 'password': password})
            client.headers['Authorization'] = 'Bearer ' + signin.raise_for_status().json()['token']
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


def sign_in(browser, origin, password, sockets=None):
    context = browser.new_context(base_url=origin, locale='en-US')
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    if sockets is not None:
        page.on('websocket', lambda ws: sockets.append(ws.url) if '/ws/socket.io/' in ws.url else None)
    context.route(
        '**/*',
        lambda route: (
            route.continue_() if route.request.url.startswith((origin + '/', 'blob:', 'data:')) else route.abort()
        ),
    )
    page.goto('/auth?lang=en-US', wait_until='domcontentloaded')
    page.locator('#email').fill('test@example.org')
    page.locator('#password').fill(password)
    with page.expect_response('**/api/v1/auths/signin') as login:
        page.locator('#password').press('Enter')
    assert login.value.ok, login.value.status
    page.add_locator_handler(page.get_by_role('button', name="Okay, Let's Go!"), lambda button: button.click())
    expect(page.locator('#model-selector-model-button')).to_contain_text(MODEL, timeout=30000)
    return page, errors


def check_chat_protection(page, chat_id):
    row = page.locator(f'[data-sidebar-chat-id="{chat_id}"]')
    menu = row.locator('[name="sidebar-chat-menu"]')
    lock = row.get_by_role('img', name='This chat and its files are protected from retention cleanup.')
    endpoint = f'/api/v1/chats/{chat_id}/retention-protection'

    def item(name):
        return page.get_by_role('menuitem', name=name, exact=True)

    def change(enabled, keyboard=False):
        button = item('Protect' if enabled else 'Unprotect')
        expect(button).to_be_visible()
        with page.expect_response('**' + endpoint) as result:
            if keyboard:
                button.press('Enter')
            else:
                button.click()
        assert result.value.request.method == 'PUT' and result.value.ok
        assert 'authorization' not in result.value.request.headers
        assert result.value.json() == {'protected': enabled, 'pinned': False}
        expect(lock).to_have_count(int(enabled))

    expect(row).to_be_visible(timeout=15000)
    expect(lock).to_have_count(0)
    menu.press('Enter')
    item('Pin').press('ArrowDown')
    expect(item('Protect')).to_be_focused()
    change(True, keyboard=True)
    page.reload(wait_until='domcontentloaded')
    expect(lock).to_be_visible(timeout=15000)
    # A failed unlock must not make the chat look unprotected.
    row.hover()
    menu.click()
    expect(item('Unprotect')).to_be_visible()
    page.route('**' + endpoint, lambda route: route.fulfill(status=503, json={}), times=1)
    item('Unprotect').click()
    expect(page.get_by_text('Could not change protection. Reopen the chat menu to check its status.')).to_be_visible()
    expect(lock).to_be_visible()
    assert page.request.get(endpoint).json() == {'protected': True, 'pinned': False}
    # Moving between lists and toggling a pin must both preserve the lock.
    for action in ('Pin', 'Unpin'):
        row.hover()
        menu.click()
        expect(item('Unprotect')).to_be_visible()
        with page.expect_response('**/api/v1/chats/pinned') as pins:
            item(action).click()
        assert any(chat['id'] == chat_id and chat['retention_protected'] for chat in pins.value.json()) == (
            action == 'Pin'
        )
        expect(lock).to_be_visible()
    page.locator('#chat-context-menu-button').click()
    change(False)
    assert page.request.get(endpoint).json() == {'protected': False, 'pinned': False}

    # An API client can change protection while the owner has another tab open.
    origin = page.evaluate('location.origin')
    for enabled in (True, False):
        response = page.request.put(endpoint, data={'protected': enabled}, headers={'Origin': origin})
        assert response.ok
        expect(lock).to_have_count(int(enabled))

    # Reopen immediately, including while the previous menu can still be fading out.
    page.set_viewport_size({'width': 375, 'height': 720})
    page.goto(f'/c/{chat_id}?lang=de-DE', wait_until='domcontentloaded')
    page.locator('#sidebar-toggle-button:visible').first.click()
    badge = row.get_by_role('img', name='Dieser Chat und seine Dateien sind vor der Bereinigung geschützt.')
    for label, enabled in [('Schützen', True), ('Schutz aufheben', False)]:
        menu.click()
        action = item(label)
        expect(action).to_be_in_viewport(ratio=1)
        with page.expect_response('**' + endpoint) as result:
            action.click()
        assert result.value.request.method == 'PUT' and result.value.json() == {'protected': enabled, 'pinned': False}
        expect(badge).to_have_count(int(enabled))
    print('Chat protection, keyboard, reload, pin independence, unlock and mobile German controls passed.', flush=True)


def check_interrupted_folder_load(page):
    # A navigation can cancel the sidebar request while the saved chat is loading.
    endpoint = '**/api/v1/folders/'
    interrupted = Event()

    def cancel(route):
        if route.request.method != 'GET':
            return route.fallback()
        interrupted.set()
        route.abort('aborted')

    page.route(endpoint, cancel)
    try:
        page.reload(wait_until='domcontentloaded')
        expect(page.locator('[data-context-window]')).to_be_visible(timeout=30000)
        expect(page.locator('#chat-input')).to_be_visible()
        assert interrupted.is_set()
    finally:
        page.unroute(endpoint, cancel)
    with page.expect_response(endpoint, timeout=30000) as fetched:
        page.reload(wait_until='domcontentloaded')
    assert fetched.value.ok
    expect(page.locator('[data-context-window]')).to_be_visible(timeout=30000)
    print('Interrupted sidebar folder request and retry completed.', flush=True)


def check_chat(browser, origin, password):
    page, errors = sign_in(browser, origin, password)
    policy = page.request.get(API + '/config').json()
    assert policy['retention_days'] == 60 and policy['dry_run']
    prompt = 'Synthetic browser check'
    # Upstream #36624. Stream literal tags split across deltas, followed by a real block.
    code = 'Quote ``<think>`` literally.\n\n```python\nlabel = "<think>"\n```'
    with patch('retention_model.ANSWER', f'{code}\n\n<think>Example reasoning.</think>\n\n{ANSWER}'):
        page.locator('#chat-input').fill(prompt)
        page.locator('#chat-input').press('Enter')
        expect(page.get_by_text(ANSWER, exact=True).first).to_be_visible(timeout=30000)
        page.wait_for_url('**/c/*', timeout=15000)
        page.evaluate("localStorage.setItem('sidebar', 'true')")
        page.reload(wait_until='domcontentloaded')
        for text in (prompt, ANSWER):
            expect(page.get_by_text(text, exact=True).first).to_be_visible(timeout=30000)
    chat_id = page.url.split('/c/')[1].split('?')[0]
    saved = page.request.get('/api/v1/chats/' + chat_id).json()['chat']['history']['messages']
    assistant = next(m for m in saved.values() if m['role'] == 'assistant')
    items = assistant['output']
    assert [item['type'] for item in items] == ['message', 'reasoning', 'message'], items
    assert items[0]['content'][0]['text'].strip() == code
    assert items[1]['content'][0]['text'].strip() == 'Example reasoning.'
    assert items[2]['content'][0]['text'].strip() == ANSWER
    check_interrupted_folder_load(page)
    expect(page.get_by_text(ANSWER, exact=True).first).to_be_visible(timeout=30000)
    assert not errors, errors[:2]
    check_chat_protection(page, chat_id)
    assert not errors, errors[:2]
    page.context.close()
    print('Browser sign-in, model selection, streaming and saved chat reload passed.', flush=True)


def check_automation_chats(browser, origin, password):
    page, errors = sign_in(browser, origin, password)
    name = 'Daily report'
    response = page.request.post(
        '/api/v1/automations/create',
        headers={'Origin': origin},
        data={
            'name': name,
            'is_active': False,
            'data': {
                'triggers': [{'type': 'schedule', 'rrule': 'FREQ=DAILY;BYHOUR=8;BYMINUTE=0'}],
                'action': {'type': 'prompt', 'model_id': MODEL, 'prompt': 'Daily report fixture'},
            },
        },
    )
    assert response.ok, response.text()
    path = '/api/v1/automations/' + response.json()['id']
    # Run the scheduled action on demand so the test never waits for the clock.
    for _ in range(2):
        assert page.request.post(path + '/run', headers={'Origin': origin}).ok
    for _ in range(100):
        runs = page.request.get(path + '/runs').json()
        if len(runs) == 2:
            break
        time.sleep(0.1)
    assert len(runs) == 2 and all(run['status'] == 'success' for run in runs), runs

    def group_by(choice):
        heading = page.locator('#sidebar-chats-button')
        heading.hover()
        heading.locator('xpath=../..').get_by_role('button', name='More').click()
        page.get_by_role('menuitem', name='Group by').click()
        page.get_by_role('menuitemradio', name=choice, exact=True).click()

    page.evaluate("localStorage.setItem('sidebar', 'true')")
    page.reload(wait_until='domcontentloaded')
    separate = page.locator('#sidebar').get_by_role('link', name=name, exact=True)
    expect(separate).to_have_count(2)
    group_by('Automation')
    group = page.locator('#sidebar').get_by_role('button', name='Automation ' + name)
    expect(group).to_have_attribute('aria-expanded', 'false')
    expect(group).to_contain_text('2')
    expect(separate).to_have_count(0)
    page.reload(wait_until='domcontentloaded')
    group.press('Enter')
    members = page.locator('#sidebar').get_by_role('list', name=name)
    expect(members.get_by_role('link')).to_have_count(2)
    assert len(set(members.get_by_role('link').all_inner_texts())) == 2
    for run in runs:
        link = members.locator(f'a[href="/c/{run["chat_id"]}"]')
        expect(link).to_be_visible()
        expect(link).to_have_accessible_name(re.compile(r'\d+:\d{2}'))
        expect(link).to_have_accessible_description(re.compile(r'.+ ago'))
    members.get_by_role('link').last.click()
    expect(page.get_by_text('Daily report fixture', exact=True).first).to_be_visible()
    group.click()
    expect(members).to_have_count(0)
    group_by('None')
    expect(separate).to_have_count(2)
    assert not errors, errors[:2]
    page.context.close()
    print('Automation chat grouping, reload, keyboard expansion and individual chats passed.', flush=True)


def check_automatic_model(browser, origin, password):
    page, errors = sign_in(browser, origin, password)
    page.goto('/automations', wait_until='domcontentloaded')
    page.get_by_role('button', name='New automation', exact=True).click()
    page.get_by_text('Create manually', exact=True).click()
    expect(page.get_by_role('button', name='Create', exact=True)).to_be_enabled()
    page.get_by_placeholder('Automation name').fill('Follow available model')
    page.get_by_placeholder('Enter prompt here.').fill('Automatic model fixture')
    page.get_by_text('Select model', exact=True).click()
    page.get_by_text('Automatic', exact=True).click()
    page.get_by_role('switch', name='Active', exact=True).click()
    with page.expect_response('**/api/v1/automations/create') as response:
        page.get_by_role('button', name='Create', exact=True).click()
    assert response.value.ok, response.value.text()
    saved = response.value.json()
    assert saved['data']['action']['model_id'] is None and not saved['is_active']
    path = '/api/v1/automations/' + saved['id']
    page.goto('/automations/' + saved['id'], wait_until='domcontentloaded')
    expect(page.get_by_text('Automatic', exact=True)).to_be_visible(timeout=15000)
    for count, model_id in enumerate([MODEL, 'replacement-model'], 1):
        with patch('retention_model.MODEL', model_id):
            assert page.request.post(path + '/run', headers={'Origin': origin}).ok
            for _ in range(150):
                runs = page.request.get(path + '/runs').json()
                if len(runs) == count:
                    break
                time.sleep(0.1)
            assert len(runs) == count and runs[0]['status'] == 'success', runs
            chat = page.request.get('/api/v1/chats/' + runs[0]['chat_id']).json()['chat']
            assert chat['models'] == [model_id], chat['models']
    assert page.request.get(path).json()['data']['action']['model_id'] is None
    assert not errors, errors[:2]
    page.context.close()
    print('Automatic automation followed a changed provider model across two runs.', flush=True)


def check_context_window(browser, origin, password):
    page, errors = sign_in(browser, origin, password)
    meter = page.locator('[data-context-window]')
    notice = page.locator('[data-context-warning]')
    compact = page.get_by_role('button', name='Compact context', exact=True)
    editor = page.locator('#chat-input')

    def button(name):
        return page.get_by_role('button', name=name, exact=True)

    def saved_messages():
        chat_id = page.url.split('/c/')[1].split('?')[0]
        return page.request.get('/api/v1/chats/' + chat_id).json()['chat']['history']['messages']

    features = page.request.get('/api/config').json()['features']
    assert features['enable_context_compaction'] and features['context_compaction_manual_only']
    expect(meter).to_have_text('0%')
    expect(compact).to_have_count(0)
    meter.click()
    expect(page.get_by_text(f'{WINDOW:,}', exact=True).first).to_be_visible()
    button('Set display limit').click()
    field = page.get_by_role('spinbutton', name='Custom display limit')
    field.fill('0')
    expect(button('Apply')).to_be_disabled()
    field.fill('1000')
    with page.expect_response('**/users/user/settings/update') as saved:
        field.press('Enter')
    assert saved.value.ok
    expect(button('Edit display limit')).to_be_visible()
    page.keyboard.press('Escape')

    with patch('retention_model.USAGE', {'prompt_tokens': 800, 'completion_tokens': 20, 'total_tokens': 820}):
        for turn in (1, 2):
            editor.fill(f'Check context usage for turn {turn}')
            editor.press('Enter')
            expect(page.get_by_text(ANSWER, exact=True)).to_have_count(turn, timeout=30000)
            expect(compact).to_be_enabled(timeout=15000)
            expect(meter).to_have_text('82%')
            expect(notice).to_have_attribute('data-context-warning', 'warning')
            expect(notice).to_contain_text('180 tokens left')
    original = saved_messages()
    assert len(original) == 4 and not any(message.get('contextSummary') for message in original.values())
    editor.fill('a' * 720)
    expect(notice).to_have_attribute('data-context-warning', 'full')
    expect(notice).to_contain_text('4 tokens over the limit')
    editor.fill('Keep this draft')
    page.set_viewport_size({'width': 360, 'height': 780})
    expect(notice).to_have_attribute('data-context-warning', 'warning')
    for control in (meter, compact, page.locator('#send-message-button')):
        expect(control).to_be_in_viewport()
    # A model failure must not save a truncated transcript as the new context.
    with patch('retention_model.ANSWER', ''), page.expect_response('**/compact', timeout=30000) as failed:
        compact.click()
    assert failed.value.status == 502
    expect(compact).to_be_enabled()
    assert not any(message.get('contextSummary') for message in saved_messages().values())
    expect(editor).to_contain_text('Keep this draft')
    with page.expect_response('**/compact', timeout=30000) as response:
        compact.click()
    assert response.value.ok and response.value.json()['compacted']
    expect(notice).to_have_count(0)
    expect(editor).to_contain_text('Keep this draft')
    after = saved_messages()
    assert original.keys() == after.keys()
    assert sum(bool(message.get('contextSummary')) for message in after.values()) == 1
    page.set_viewport_size({'width': 1180, 'height': 780})
    page.reload(wait_until='domcontentloaded')
    expect(compact).to_be_enabled(timeout=30000)
    expect(notice).to_have_count(0)
    meter.click()
    expect(page.get_by_text('1,000', exact=True)).to_be_visible()
    page.keyboard.press('Escape')

    # The next model request must use the summary and the retained reply. The UI
    # should continue to show every original message after a reload.
    continued = Event()

    def check_request(messages):
        system = ' '.join(str(m.get('content')) for m in messages if m.get('role') == 'system')
        history = ' '.join(str(m.get('content')) for m in messages if m.get('role') != 'system')
        if (
            '[CONVERSATION SUMMARY]' in system
            and ANSWER in system
            and 'Check context usage for turn' not in history
            and ANSWER in history
            and 'Continue from the summary' in history
        ):
            continued.set()
        yield from stream_deltas(messages)

    with patch('retention_model.stream_deltas', check_request):
        editor.fill('Continue from the summary')
        editor.press('Enter')
        expect(page.get_by_text(ANSWER, exact=True)).to_have_count(3, timeout=30000)
        expect(compact).to_be_enabled(timeout=15000)
    assert continued.is_set(), 'The provider did not receive the compacted branch'
    assert original.keys() <= saved_messages().keys()
    meter.click()
    button('Edit display limit').click()
    page.get_by_role('button', name='Use automatic size').click()
    expect(button('Set display limit')).to_be_visible()
    button('Display settings').click()
    display = page.get_by_role('combobox', name='Show in composer')
    for mode in ('hidden', 'percent'):
        with page.expect_response('**/users/user/settings/update') as change:
            display.select_option(mode)
        assert change.value.ok and change.value.json()['ui']['contextWindowDisplay'] == mode
        expect(display).to_be_enabled()
    button('Back').click()
    expect(meter).to_be_visible()
    assert not errors, errors[:2]
    page.context.close()
    print('Context window, warning, draft, display preferences and manual-only compaction passed.', flush=True)


def check_automatic_compaction(browser, origin, password):
    page, errors = sign_in(browser, origin, password)
    page.goto('/settings/admin/features')
    unit = page.get_by_role('combobox', name='Automatic compaction')
    expect(unit).to_have_value('tokens', timeout=30000)
    unit.select_option('percent')
    page.get_by_label('Window usage (%)').fill('60')
    page.get_by_label('Token Cap', exact=True).fill('100000')
    page.get_by_role('button', name='Save', exact=True).click()
    confirm = page.get_by_role('dialog', name='Unsaved changes')
    with page.expect_response('**/api/v1/chats/config') as saved:
        confirm.get_by_role('button', name='Save', exact=True).click()
    config = saved.value.json()
    key = 'CONTEXT_COMPACTION_THRESHOLD_PERCENTAGE'
    assert config.pop(key) == 60

    # Older clients omit the optional field. Explicit null switches back to fixed tokens.
    def save_config(data):
        return page.request.post('/api/v1/chats/config', headers={'Origin': origin}, data=data)

    assert save_config({**config, key: 101}).status == 422
    assert save_config(config).json()[key] == 60
    page.reload()
    expect(unit).to_have_value('percent', timeout=30000)
    expect(page.get_by_label('Fallback threshold (tokens)')).to_have_value('5')

    preset = {'id': 'compact-test', 'name': 'Compact test', 'base_model_id': MODEL, 'params': {}, 'meta': {}}
    assert page.request.post('/api/v1/models/create', headers={'Origin': origin}, data=preset).ok
    page.goto('/workspace/models/edit?id=compact-test')
    page.get_by_text('Advanced Params', exact=True).click()
    unit = page.get_by_role('combobox', name='Context Compaction Threshold')
    expect(unit).to_have_value('default')
    unit.select_option('tokens')
    expect(page.get_by_role('spinbutton', name='Context Compaction Threshold')).to_be_visible()
    unit.select_option('percent')
    page.get_by_label('Window usage (%)').fill('1')
    with page.expect_response('**/models/model/update*') as update:
        page.get_by_role('button', name='Save & Update').click()
    assert update.value.json()['params']['compact_token_threshold'] == '1%'

    page.goto('/?models=compact-test')
    expect(page.locator('#model-selector-model-button')).to_contain_text('Compact test', timeout=30000)
    with patch('retention_model.USAGE', {'prompt_tokens': 1400, 'completion_tokens': 20, 'total_tokens': 1420}):
        for turn in (1, 2):
            editor = page.locator('#chat-input')
            editor.fill(f'Automatic summary test {turn}')
            editor.press('Enter')
            expect(page.locator('[data-context-compact]')).to_be_enabled(timeout=30000)
            expect(page.get_by_text(ANSWER, exact=True)).to_have_count(turn, timeout=30000)
    page.locator('[data-context-window]').click()
    expect(page.get_by_text(f'{WINDOW // 100:,}', exact=True)).to_be_visible()
    chat_id = page.url.split('/c/')[1].split('?')[0]
    saved_chat = page.request.get('/api/v1/chats/' + chat_id).json()
    assert saved_chat['context_usage']['threshold'] == WINDOW // 100
    assert any(m.get('contextSummary') for m in saved_chat['chat']['history']['messages'].values())
    assert save_config({**config, key: None}).json()[key] is None
    assert not errors, errors[:2]
    page.context.close()
    print('Global and per-model compaction controls, automatic summary and meter passed.', flush=True)


def check_interrupted_refresh(page):
    # Upstream #36703. Stop a second tab before it sends its request so it
    # cannot rotate the cookie. A closed tab must release its storage lock.
    tab = page.context.new_page()
    tab.add_init_script("""
        const send = window.fetch.bind(window);
        window.fetch = (...args) => {
            if (String(args[0]).endsWith('/api/v1/auths/sessions/refresh/browser')) {
                window.refreshWaiting = true;
                return new Promise(() => {});
            }
            return send(...args);
        };
    """)
    tab.goto('/', wait_until='domcontentloaded')
    tab.wait_for_function('() => window.refreshWaiting === true')
    assert tab.evaluate("!!localStorage.getItem('webui-session-lock')")
    tab.close()
    page.wait_for_function("() => !localStorage.getItem('webui-session-lock')", timeout=5000)
    with page.expect_response('**/api/v1/auths/sessions/refresh/browser') as renewed:
        page.reload(wait_until='domcontentloaded')
    assert renewed.value.ok and renewed.value.json()['expires_at']
    expect(page.locator('#model-selector-model-button')).to_contain_text(MODEL, timeout=30000)
    print('Interrupted plain HTTP renewal released the tab lock and the session resumed.', flush=True)


def check_http_stream(browser, origin, password, *, polling):
    # Non-localhost HTTP omits Fetch Metadata. Check both WebSocket and polling.
    # Hold the last chunk until the browser has actually rendered the first.
    sockets = []
    page, errors = sign_in(browser, origin, password, sockets)
    assert not page.evaluate('window.isSecureContext')
    finish = Event()

    def paused_reply(messages):
        yield {'role': 'assistant'}
        for part in ('Test ', 'reply ', 'in progress', '.'):
            yield {'content': part}
            time.sleep(0.25)
        if finish.wait(30):
            yield {'content': ' Finished.'}
        yield {}

    # Exercise a provider without counts and one returning cumulative vLLM counters.
    with patch('retention_model.stream_deltas', paused_reply), patch('retention_model.CONTINUOUS_USAGE', polling):
        meter = page.locator('[data-context-window]')
        rate = meter.locator('[data-generation-rate]')
        expect(rate).to_have_count(0)
        try:
            page.locator('#chat-input').fill('Test a streamed reply')
            page.locator('#chat-input').press('Enter')
            expect(page.get_by_text('Test reply in progress').first).to_be_visible(timeout=15000)
            expect(page.locator('[data-context-compact]')).to_be_disabled()
            expect(rate).to_have_text(re.compile(r'^\d+(\.\d+)? t/s$' if polling else r'^≈\d+(\.\d+)? t/s$'))
            meter.click()
            label = 'Output tokens per second' if polling else 'Estimated output tokens per second'
            expect(page.get_by_text(label, exact=True)).to_be_visible()
            page.keyboard.press('Escape')
            if polling:
                # The provider stalls without closing the stream.
                expect(rate).to_have_count(0, timeout=5000)
        finally:
            finish.set()
        expect(page.get_by_text('Test reply in progress. Finished.').first).to_be_visible(timeout=15000)
    expect(page.locator('[data-context-compact]')).to_be_enabled(timeout=15000)
    expect(rate).to_have_count(0)
    assert len(sockets) == (0 if polling else 1), len(sockets)
    transport = 'polling' if polling else 'WebSocket'
    print(f'Plain HTTP {transport} streamed a partial reply and then completed.', flush=True)
    if polling:
        check_interrupted_refresh(page)
    assert not errors, errors[:2]
    page.context.close()


def run():
    if not (BUILD / 'index.html').exists():
        raise RuntimeError('Build the UI before running the browser test')
    with (
        tempfile.TemporaryDirectory() as temp,
        local_model() as model_url,
        sync_playwright() as pw,
        socket.socket() as listener,
    ):
        # Keep the canonical origin stable for cookie and websocket validation across restarts.
        listener.bind(('127.0.0.1', 0))
        browser = pw.chromium.launch(
            executable_path=shutil.which('chromium'),
            args=['--host-resolver-rules=MAP retention.test 127.0.0.1', '--no-proxy-server'],
        )
        root = Path(temp)
        with isolated_server(root, model_url, listener) as origin:
            context = browser.new_context(base_url=origin, locale='en-US', color_scheme='dark')
            page = context.new_page()
            password = secrets.token_urlsafe(24) + 'A!4'
            signup = page.request.post(
                '/api/v1/auths/signup',
                headers={'Origin': origin, 'X-WebUI-Client': 'browser'},
                data={'name': 'Test', 'email': 'test@example.org', 'password': password},
            )
            assert signup.ok
            assert 'token' not in signup.json()
            cookies = {cookie['name'] for cookie in context.cookies() if cookie['httpOnly']}
            assert {'token', 'refresh_token'} <= cookies

            page.goto('/settings/admin/database')
            expect(page.get_by_text('Data retention policy', exact=True)).to_be_visible(timeout=30000)
            assert page.evaluate("localStorage.getItem('token')") is None

            def button(label):
                return page.get_by_role('button', name=label, exact=True)

            with page.expect_response('**' + API + '/preview') as preview:
                button('Preview cleanup').click()
            assert preview.value.status == 202
            assert 'authorization' not in preview.value.request.headers
            expect(page.get_by_text('COMPLETED', exact=True)).to_be_visible(timeout=15000)
            expect(page.get_by_text('Chats protected by a lock', exact=True)).to_be_visible()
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
            assert page.request.get(API + '/config', headers={'Origin': origin}).json()['dry_run']
            button('Save').click()
            with page.expect_response('**' + API + '/config'):
                button('Confirm').click()
            button('Execute cleanup now').click()
            expect(page.get_by_text('Confirm permanent deletion')).to_be_visible()
            button('Cancel').click()
            assert len(page.request.get(API + '/history', headers={'Origin': origin}).json()) == 1
            check_replica_claim(root, origin, password, model_url)
            # Restore test mode before checking the persisted configuration on restart.
            page.get_by_role('switch', name='Dry-run mode').click()
            with page.expect_response('**' + API + '/config'):
                button('Save').click()
            page.close()
        with isolated_server(root, model_url, listener) as origin:
            # Simulate an expired access cookie. The original browser must be
            # able to renew its session after a server restart and read history.
            context.clear_cookies(name='token')
            page = context.new_page()
            with page.expect_response('**/api/v1/auths/sessions/refresh/browser') as renewed:
                page.goto('/settings/admin/database')
            assert renewed.value.ok and 'token' not in renewed.value.json()
            expect(page.get_by_text('Data retention policy', exact=True)).to_be_visible(timeout=30000)
            assert [job['mode'] for job in page.request.get(API + '/history').json()] == ['cleanup', 'preview']
            assert page.request.post('/api/v1/auths/signout', headers={'Origin': origin}).ok
            assert page.request.get(API + '/history').status in (401, 403)
            context.close()
            print('Cookie renewal after restart, retention history and sign-out passed.', flush=True)
            check_chat(browser, origin, password)
            check_context_window(browser, origin, password)
            check_automation_chats(browser, origin, password)
            # Reuse the same database through a second listener, as the Docker profiles do.
            use_request_origin(root / 'test.db')
            check_http_stream(browser, origin.replace('127.0.0.1', 'retention.test'), password, polling=False)
            check_automatic_model(browser, origin, password)
        with isolated_server(root, model_url, polling=True, manual_only=False) as origin:
            check_http_stream(browser, origin, password, polling=True)
            check_automatic_compaction(browser, origin.replace('retention.test', '127.0.0.1'), password)
        browser.close()


if __name__ == '__main__':
    run()
