"""v15 evidence marks: which reply holds the proof for the report."""
import unittest

from app import storage
from app.report import evidence
from tests.pg_support import EngineTestCase


class EvidenceMarkTests(EngineTestCase):
    def setUp(self):
        super().setUp()
        self.channel, self.ts, self.case_id = self.one_reply()

    def db(self):
        return storage.connection()

    def one_reply(self):
        """One real reply of the schema, so the mark hits the real key."""
        with self.db() as db:
            task = db.execute(
                'INSERT INTO tasks(owner_user_id, jira_id, title, status, created_at, updated_at) '
                "VALUES(?, 'EVID-1', 'Evidence', 'active', '2026-01-01', '2026-01-01') RETURNING id",
                (storage.LOCAL_USER_ID,),
            ).fetchone()['id']
            case_set = db.execute(
                'INSERT INTO case_sets(task_id, name, settings, region, operation, created_at) '
                'VALUES(?, ?, ?, ?, ?, ?) RETURNING id',
                (task, 'Evidence set', '{}', 'TR', 'deposit', '2026-01-01'),
            ).fetchone()['id']
            case = db.execute(
                'INSERT INTO test_cases(set_id, position, title, text, updated_at) '
                'VALUES(?, 0, ?, ?, ?) RETURNING id',
                (case_set, 'Case', 'body', '2026-01-01'),
            ).fetchone()['id']
            thread = db.execute(
                'INSERT INTO slack_threads(case_id, owner_user_id, channel, thread_ts, created_at) '
                'VALUES(?, ?, ?, ?, ?) RETURNING id',
                (case, storage.LOCAL_USER_ID, 'C_EVID', '1.0', '2026-01-01'),
            ).fetchone()['id']
            db.execute(
                'INSERT INTO slack_replies(thread_id, channel, thread_ts, ts, author_id, text, received_at) '
                "VALUES(?, 'C_EVID', '1.0', '2.0', 'U_TEST', 'proof', '2026-01-01')",
                (thread,),
            )
        return 'C_EVID', '2.0', case

    def test_a_reply_is_marked_once(self):
        with self.db() as db:
            self.assertEqual(evidence.mark(db, self.channel, self.ts, marked_by='tester'), 1)
            # A second call changes nothing: the mark is idempotent.
            self.assertEqual(evidence.mark(db, self.channel, self.ts, marked_by='other'), 0)

    def test_unmark_clears_only_the_mark(self):
        with self.db() as db:
            evidence.mark(db, self.channel, self.ts)
            before = db.execute(
                'SELECT id, evidence_at FROM slack_replies WHERE channel=? AND ts=?',
                (self.channel, self.ts),
            ).fetchone()
            self.assertTrue(before['evidence_at'])

            self.assertEqual(evidence.unmark(db, self.channel, self.ts), 1)
            after = db.execute('SELECT * FROM slack_replies WHERE id=?',
                               (before['id'],)).fetchone()
        # The reply itself survives; only the mark is gone.
        self.assertEqual(after['id'], before['id'])
        self.assertIsNone(after['evidence_at'])
        self.assertEqual(after['evidence_marked_by'], '')

    def test_unknown_reply_is_not_reported_as_marked(self):
        with self.db() as db:
            self.assertEqual(evidence.mark(db, 'C_UNKNOWN', '0.0'), 0)
            self.assertEqual(evidence.unmark(db, 'C_UNKNOWN', '0.0'), 0)

    def test_marked_lists_only_evidence_of_its_case(self):
        with self.db() as db:
            evidence.mark(db, self.channel, self.ts, kind='video')
            marked = evidence.marked(db, self.case_id)
            other = evidence.marked(db, self.case_id + 10_000)
        self.assertEqual([item['ts'] for item in marked], [self.ts])
        self.assertEqual(marked[0]['evidence_kind'], 'video')
        self.assertEqual(other, [])


if __name__ == '__main__':
    unittest.main()
