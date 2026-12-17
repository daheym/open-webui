"""One-time fixture for an empty, isolated official container before upgrading."""

import asyncio
import json
import os
import secrets
import sqlite3
import time
from pathlib import Path
from uuid import uuid4

root = Path('/app/backend/data')
if not __debug__ or os.getenv('RETENTION_TEST') != 'synthetic' or any(root.iterdir()):
    raise SystemExit('Requires a new empty retention test volume')
head = os.environ['EXPECTED_HEAD']
marker = os.environ['FIXTURE_ID']
os.umask(0o077)
os.environ['WEBUI_SECRET_KEY'] = secrets.token_hex(32)
(root / '.webui_secret_key').write_text(os.environ['WEBUI_SECRET_KEY'])
password = secrets.token_urlsafe(32) + 'A1!'
(root / '.test-password').write_text(password)

from open_webui.main import create_admin_user  # noqa: E402 - run upstream migrations first
from open_webui.models.auths import Auths  # noqa: E402
from open_webui.utils.auth import get_password_hash  # noqa: E402


async def accounts():
    admin = await create_admin_user('retention@example.org', password, 'Retention Test')
    assert admin and admin.role == 'admin'
    users = {}
    for name in ('member', 'nonmember'):
        login = {'email': name + '@example.org', 'password': secrets.token_urlsafe(24) + 'Aa1!'}
        user = await Auths.insert_new_auth(
            login['email'], await get_password_hash(login['password']), name, role='user'
        )
        assert user and user.role == 'user'
        users[name] = login, user.id
    (root / '.test-accounts').write_text(json.dumps({key: value[0] for key, value in users.items()}))
    return admin, users['member'][1]


admin, member = asyncio.run(accounts())
now = int(time.time())
old = now - 60 * 86400
with sqlite3.connect(root / 'webui.db') as db:
    db.execute('PRAGMA foreign_keys=ON')
    assert db.execute('SELECT version_num FROM alembic_version').fetchall() == [(head,)]
    db.execute(
        'INSERT INTO folder(id,user_id,name,created_at,updated_at,is_expanded) VALUES(?,?,?,?,?,0)',
        ('team', admin.id, 'Synthetic team', old, old),
    )
    db.execute(
        'INSERT INTO memory(id,user_id,folder_id,content,created_at,updated_at,type) VALUES(?,?,?,?,?,?,?)',
        ('before-upgrade', admin.id, 'team', 'Shared fixture memory', old, old, 'context'),
    )
    db.execute(
        'INSERT INTO access_grant(id,resource_type,resource_id,principal_type,principal_id,permission,created_at) '
        'VALUES(?,?,?,?,?,?,?)',
        (str(uuid4()), 'folder', 'team', 'user', member, 'read', old),
    )
    for name in ('expired', 'pinned', 'archived', 'recent', 'recent-message'):
        stamp = now if name == 'recent' else old
        db.execute(
            'INSERT INTO chat(id,user_id,title,chat,created_at,updated_at,archived,pinned,meta) '
            'VALUES(?,?,?,?,?,?,?,?,?)',
            (name, admin.id, 'Synthetic ' + name, '{}', stamp, stamp, name == 'archived', name == 'pinned', '{}'),
        )
    db.execute(
        'INSERT INTO chat_message(id,chat_id,user_id,role,content,created_at,updated_at,done) VALUES(?,?,?,?,?,?,?,?)',
        ('msg', 'recent-message', admin.id, 'user', json.dumps('Synthetic message'), now, now, True),
    )
    db.execute(
        'INSERT INTO knowledge(id,user_id,name,description,created_at,updated_at) VALUES(?,?,?,?,?,?)',
        ('kb', admin.id, 'Synthetic', 'Test only', old, old),
    )
    for name in ('owned', 'shared', 'knowledge'):
        key = str(uuid4())
        path = root / 'uploads' / (key + '_' + name + '.txt')
        path.write_bytes(b'synthetic')
        db.execute(
            'INSERT INTO file(id,user_id,filename,path,data,meta,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
            (key, admin.id, name + '.txt', str(path), '{}', '{}', old, old),
        )
        chats = ['expired', 'recent'] if name == 'shared' else ['expired']
        for chat in chats:
            db.execute(
                'INSERT INTO chat_file(id,user_id,chat_id,file_id,created_at,updated_at) VALUES(?,?,?,?,?,?)',
                (str(uuid4()), admin.id, chat, key, old, old),
            )
        if name == 'knowledge':
            db.execute(
                'INSERT INTO knowledge_file(id,user_id,knowledge_id,file_id,created_at,updated_at) VALUES(?,?,?,?,?,?)',
                (str(uuid4()), admin.id, 'kb', key, old, old),
            )
(root / '.retention-fixture').write_text(marker)
print('Seeded synthetic SQLite at upstream revision', head)
