"""PostgreSQL test support.

Every test class that mixes in `EngineTestCase` gets a private schema in the
test database: created before the test, dropped after it. The database is chosen
by `QAHELPER_TEST_DATABASE_URL` (for example `postgresql:///qahelper_test`).
"""

import os
import unittest
import uuid
from contextlib import contextmanager

from app import storage

TEST_URL = (os.getenv('QAHELPER_TEST_DATABASE_URL') or 'postgresql:///qahelper_test').strip()


@contextmanager
def scratch_database():
    """A private schema in the test database, dropped on exit."""
    import psycopg

    schema = 'test_' + uuid.uuid4().hex[:12]
    admin = psycopg.connect(TEST_URL, autocommit=True)
    admin.execute(f'CREATE SCHEMA "{schema}"')
    admin.close()
    sep = '&' if '?' in TEST_URL else '?'
    url = f'{TEST_URL}{sep}options=-csearch_path%3D{schema}'
    try:
        yield url
    finally:
        admin = psycopg.connect(TEST_URL, autocommit=True)
        admin.execute(f'DROP SCHEMA "{schema}" CASCADE')
        admin.close()


class EngineTestCase(unittest.TestCase):
    """Give each test its own PostgreSQL schema."""

    def setUp(self):
        # Registered on the unittest exit stack: subclasses that call
        # `enterContext` themselves then unwind in the correct order, and the
        # scratch schema still disappears if a subclass setUp fails.
        self._db_patch = self.enterContext(scratch_environment())
        super().setUp()
        storage.initialize()


@contextmanager
def scratch_environment():
    """Bind `storage` to a scratch database for the duration of one test."""
    with scratch_database() as url:
        with patch_env('QAHELPER_DATABASE_URL', url):
            _close_pools()
            try:
                yield url
            finally:
                _close_pools()


def _close_pools():
    for pool in list(storage._POOLS.values()):
        pool.close()
    storage._POOLS.clear()


@contextmanager
def patch_env(name, value):
    import os

    old = os.environ.get(name)
    os.environ[name] = value
    try:
        yield
    finally:
        if old is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = old
