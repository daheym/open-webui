"""Launch each integration suite with a private database before importing Open WebUI."""

import os
import subprocess
import sys
import unittest
from pathlib import Path


class RetentionIntegration(unittest.TestCase):
    def run_suite(self, postgres):
        env = dict(os.environ, PYTHONPATH='.', TEST_POSTGRES='1' if postgres else '')
        subprocess.run(
            [sys.executable, 'tests/retention_case.py', '-v'],
            cwd=Path(__file__).resolve().parents[1],
            env=env,
            check=True,
            timeout=240,
        )

    def test_sqlite(self):
        self.run_suite(False)

    def test_postgres(self):
        self.run_suite(True)


if __name__ == '__main__':
    unittest.main()
