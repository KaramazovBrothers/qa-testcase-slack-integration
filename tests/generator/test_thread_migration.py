"""Exercise the v13 -> v14 migration against real disposable PostgreSQL schemas."""
import unittest
import psycopg
from app import pg_schema, storage, slack_events, slack_history, thread_migration
from tests.pg_support import scratch_environment


class ThreadMigrationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(scratch_environment())
        with storage.connection() as db:
            db.execute(pg_schema.CREATE_SCHEMA)
            for sql in pg_schema.POSTGRES_UPGRADES:
                db.execute(sql)
            db.execute(pg_schema.CREATE_RULES)
            self.task = db.execute("INSERT INTO tasks(owner_user_id,title,created_at,updated_at) VALUES(1,'T','','')").lastrowid
            self.case_set = db.execute("""INSERT INTO case_sets(task_id,name,created_at,settings,region,operation)
                                         VALUES(?,'S','','{}','TR','deposit')""", (self.task,)).lastrowid
            self.cases = [db.execute("""INSERT INTO test_cases(set_id,position,title,text,updated_at)
                                        VALUES(?,?,'C','Body','')""", (self.case_set, i)).lastrowid for i in range(2)]

    def legacy_send(self, cases, root='1.0', reply_ts='1.1'):
        with storage.connection() as db:
            send = db.execute("""INSERT INTO slack_sends(owner_user_id,channel,ts,sent_at,thread_ts,own_ts)
                                 VALUES(1,'C',?,'2026-01-01',?,'[]')""", (root, root)).lastrowid
            for case in cases:
                db.execute('INSERT INTO slack_send_cases(send_id,case_id) VALUES(?,?)', (send, case))
            reply = db.execute("""INSERT INTO slack_replies
                (send_id,event_id,channel,thread_ts,ts,author_id,author_name,text,attachments,received_at)
                VALUES(?,'event','C',?,?,'U','Name','Ответ','[{"kind":"image"}]','2026-01-02')""",
                               (send, root, reply_ts)).lastrowid
            db.execute("INSERT INTO slack_reply_reads(user_id,reply_id,read_at) VALUES(1,?,'2026-01-03')", (reply,))
        return send, reply

    def test_existing_reply_fields_ids_and_read_marks_survive_idempotent_upgrade(self):
        send, reply = self.legacy_send([self.cases[0]])
        with storage.connection() as db:
            before = dict(db.execute('SELECT * FROM slack_replies WHERE id=?', (reply,)).fetchone())
        storage.initialize()
        storage.initialize()
        with storage.connection() as db:
            after = dict(db.execute('SELECT * FROM slack_replies WHERE id=?', (reply,)).fetchone())
            self.assertEqual({k: after[k] for k in before}, before)
            self.assertIsNotNone(after['thread_id'])
            self.assertEqual(pg_schema.user_version(db), 14)
            self.assertEqual(db.execute('SELECT count(*) FROM slack_threads').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT read_at FROM slack_reply_reads WHERE reply_id=?', (reply,)).fetchone()[0], '2026-01-03')
            self.assertFalse(slack_events.replies_for_case(db, self.cases[0])[0]['unread'])

    def test_shared_legacy_send_keeps_each_cases_history_and_read_state(self):
        _, reply = self.legacy_send(self.cases)
        storage.initialize()
        with storage.connection() as db:
            histories = [slack_events.replies_for_case(db, case) for case in self.cases]
            self.assertEqual([len(h) for h in histories], [1, 1])
            self.assertEqual(histories[0][0]['id'], reply)
            self.assertNotEqual(histories[0][0]['id'], histories[1][0]['id'])
            self.assertTrue(all(h[0]['text'] == 'Ответ' and not h[0]['unread'] for h in histories))
            self.assertEqual(db.execute('SELECT count(*) FROM slack_reply_reads').fetchone()[0], 2)

    def test_forgetting_send_preserves_thread_and_new_replies_still_arrive(self):
        send, reply = self.legacy_send([self.cases[0]])
        storage.initialize()
        slack_history.forget_send(send)
        storage.initialize()  # audit removal must not recreate or erase the thread
        result = slack_events.handle_event({'event_id': 'next', 'event': {
            'type': 'message', 'channel': 'C', 'thread_ts': '1.0', 'ts': '1.2', 'text': 'New', 'user': 'U'}})
        self.assertEqual(result['status'], 'stored')
        with storage.connection() as db:
            rows = slack_events.replies_for_case(db, self.cases[0])
            self.assertEqual([r['id'] for r in rows[:1]], [reply])
            self.assertEqual([r['unread'] for r in rows], [False, True])
            self.assertIsNone(rows[0]['send_id'])
            self.assertEqual(db.execute('SELECT count(*) FROM slack_threads').fetchone()[0], 1)

    def test_ambiguous_duplicates_abort_without_losing_any_old_rows(self):
        self.legacy_send([self.cases[0]])
        self.legacy_send([self.cases[0]])
        with self.assertRaisesRegex(RuntimeError, 'conflicting legacy replies'):
            storage.initialize()
        with storage.connection() as db:
            self.assertEqual(pg_schema.user_version(db), 13)
            self.assertEqual(db.execute('SELECT count(*) FROM slack_replies').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT count(*) FROM slack_reply_reads').fetchone()[0], 2)
            self.assertIsNone(db.execute("SELECT to_regclass('slack_threads')").fetchone()[0])

    def test_orphan_reply_aborts_without_deleting_it(self):
        self.legacy_send([])
        with self.assertRaisesRegex(RuntimeError, 'replies without a case'):
            storage.initialize()
        with storage.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM slack_replies').fetchone()[0], 1)
            self.assertEqual(pg_schema.user_version(db), 13)

    def test_foreign_thread_owner_rejected_by_database(self):
        storage.initialize()
        other = storage.ensure_user('test', 'other', 'Other')
        with self.assertRaises(psycopg.errors.RaiseException):
            with storage.connection() as db:
                db.execute("""INSERT INTO slack_threads(case_id,owner_user_id,team_id,channel,thread_ts,created_at)
                              VALUES(?,?,'T','C','1','')""", (self.cases[0], other))

    def test_repeat_send_to_same_case_and_thread_does_not_duplicate_discussion(self):
        storage.initialize()
        for _ in range(2):
            slack_history.record_send([self.cases[0]], {'channel': 'C', 'ts': '1'})
        with storage.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM slack_threads').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT count(*) FROM slack_sends').fetchone()[0], 2)
