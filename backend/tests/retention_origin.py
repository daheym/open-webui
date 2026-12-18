"""Use Open WebUI's request origin for each allowed local test address."""

import json
import os
import sqlite3
import time
from pathlib import Path


def use_request_origin(database):
    # Older fixtures have one saved webui.url. A single fixed address rejects
    # same-origin socket connections from the other local listeners.
    with sqlite3.connect(database.as_uri() + '?mode=rw', uri=True) as db:
        row = db.execute("SELECT value FROM config WHERE key='webui.url'").fetchone()
        if row and json.loads(row[0]) != '':
            db.execute(
                "UPDATE config SET value=?, updated_at=? WHERE key='webui.url'",
                (json.dumps(''), int(time.time())),
            )
            print('Cleared the fixed WebUI URL on the synthetic fixture.', flush=True)


def main():
    root = Path('/app/backend/data')
    if not __debug__ or os.getenv('RETENTION_TEST') != 'synthetic':
        raise SystemExit('Requires a synthetic test container')
    assert (root / '.retention-fixture').read_text() == os.environ['FIXTURE_ID']
    assert os.getenv('DATA_RETENTION_FORCE_DRY_RUN') == 'true'
    assert os.getenv('DATABASE_URL') == 'sqlite:////app/backend/data/webui.db'
    assert os.environ['WEBUI_URL'] == ''
    assert '*' not in os.environ['CORS_ALLOW_ORIGIN']
    if os.getenv('ENABLE_PERSISTENT_CONFIG', 'true').lower() == 'true':
        use_request_origin(root / 'webui.db')


if __name__ == '__main__':
    main()
