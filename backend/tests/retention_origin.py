"""Keep a synthetic SQLite fixture's one canonical origin in step with Compose."""

import json
import os
import sqlite3
import time
from pathlib import Path


def set_fixture_origin(database, origin):
    # Open WebUI seeds webui.url once. Switching between loopback and LAN
    # later would leave a different origin in force for browser sign-in.
    with sqlite3.connect(database.as_uri() + '?mode=rw', uri=True) as db:
        row = db.execute("SELECT value FROM config WHERE key='webui.url'").fetchone()
        if row and json.loads(row[0]) != origin:
            db.execute(
                "UPDATE config SET value=?, updated_at=? WHERE key='webui.url'",
                (json.dumps(origin), int(time.time())),
            )
            print('Updated the synthetic WebUI origin to', origin, flush=True)


def main():
    root = Path('/app/backend/data')
    if not __debug__ or os.getenv('RETENTION_TEST') != 'synthetic':
        raise SystemExit('Requires a synthetic test container')
    assert (root / '.retention-fixture').read_text() == os.environ['FIXTURE_ID']
    assert os.getenv('DATA_RETENTION_FORCE_DRY_RUN') == 'true'
    assert os.getenv('DATABASE_URL') == 'sqlite:////app/backend/data/webui.db'
    origin = os.environ['WEBUI_URL']
    assert origin in os.environ['CORS_ALLOW_ORIGIN'].split(';')
    if os.getenv('ENABLE_PERSISTENT_CONFIG', 'true').lower() == 'true':
        set_fixture_origin(root / 'webui.db', origin)


if __name__ == '__main__':
    main()
