"""Durable unread state, atomic ingestion and isolation between Slack users."""
import asyncio
import json
from unittest.mock import patch
from fastapi.testclient import TestClient
from app import main, storage, slack_events, slack_stream, slack_history
from app.current_user import get_current_user_id
from tests.pg_support import EngineTestCase


class ReplyOwnershipTests(EngineTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch('app.local_access.LOCAL_HOSTS', {'127.0.0.1', 'testclient'}))
        self.client = self.enterContext(TestClient(main.app, base_url='http://127.0.0.1'))
        self.a = storage.ensure_user('sso', 'a', 'A')
        self.b = storage.ensure_user('sso', 'b', 'B')
        storage.save_slack_token(self.a, 'token-a', team_id='TA', slack_user_id='UA')
        storage.save_slack_token(self.b, 'token-b', team_id='TB', slack_user_id='UB')
        self.addCleanup(main.app.dependency_overrides.clear)
        self.ta, self.sa, self.ca, self.send_a = self.create(self.a)
        self.tb, self.sb, self.cb, self.send_b = self.create(self.b)
        self.as_user(self.a)

    def as_user(self, uid):
        main.app.dependency_overrides[get_current_user_id] = lambda: uid

    def create(self, uid):
        self.as_user(uid)
        task = self.client.post('/api/tasks', json={'title': 'Task'}).json()['id']
        saved = self.client.post(f'/api/tasks/{task}/sets', json={
            'name': 'Cases', 'settings': {}, 'region': 'TR',
            'cases': [{'title': 'Case', 'text': 'Test'}],
        }).json()
        case = saved['cases'][0]['id']
        send = slack_history.record_send([case], {'channel': 'C', 'ts': '10.1'}, uid)
        return task, saved['id'], case, send

    def deliver(self, team='TA', ts='10.2', **extra):
        payload = {'type': 'event_callback', 'team_id': team, 'event_id': f'{team}-{ts}',
                   'event': {'type': 'message', 'channel': 'C', 'thread_ts': '10.1',
                             'ts': ts, 'user': 'ANSWERER', 'text': 'answer', **extra}}
        return slack_events.handle_event(payload, retry_num='1')

    def path(self):
        return f'/api/tasks/{self.ta}/sets/{self.sa}'

    def replies(self):
        return self.client.get(self.path()).json()['cases'][0]['slack_replies']

    def mark(self, ids, read=True):
        return self.client.post(f'{self.path()}/cases/{self.ca}/reply-read',
                                json={'reply_ids': ids, 'read': read})

    def test_retry_first_delivery_workspace_and_stream_isolation(self):
        self.assertEqual(self.deliver()['status'], 'stored')
        self.assertEqual(self.deliver()['reason'], 'duplicate-reply')
        self.assertEqual(len(self.replies()), 1)
        self.assertEqual(len(slack_stream.user_events(self.a)), 1)
        self.assertEqual(slack_stream.user_events(self.b), [])
        self.deliver(team='TB')
        self.assertEqual(len(slack_stream.user_events(self.b)), 1)
        with storage.connection() as db:
            thread_b = db.execute('SELECT id FROM slack_threads WHERE case_id=?', (self.cb,)).fetchone()['id']
        self.assertTrue(all(json.loads(e['payload'])['thread_id'] == thread_b
                            for e in slack_stream.user_events(self.b)))
        self.assertEqual(storage.get_slack_token(self.a), 'token-a')
        self.assertEqual(storage.get_slack_token(self.b), 'token-b')

    def test_only_explicit_read_clears_and_concurrent_reply_remains(self):
        self.deliver()
        first = self.replies()[0]
        self.assertTrue(first['unread'])
        self.assertTrue(self.replies()[0]['unread'])  # reload
        saved = self.client.post('/api/tasks/save', json={
            'task_id': self.ta, 'set_id': self.sa, 'client_key': 'saved-a',
            'title': 'Edited', 'settings': {'fields': {'region': 'TR'}},
            'cases': [{'id': self.ca, 'client_key': 'case-a', 'title': 'Case', 'text': 'Edited'}],
        })
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertTrue(saved.json()['set']['cases'][0]['slack_replies'][0]['unread'])
        self.assertTrue(self.replies()[0]['unread'])
        self.deliver(ts='10.3')  # arrived after the visible snapshot
        self.assertEqual(self.mark([first['id']]).status_code, 200)
        self.assertEqual([r['unread'] for r in self.replies()], [False, True])
        self.assertEqual(self.client.get('/api/tasks').json()[0]['unread_count'], 1)
        self.assertEqual(self.mark([first['id']], False).status_code, 200)
        self.assertEqual(self.client.get('/api/tasks').json()[0]['unread_count'], 2)

    def test_other_user_cannot_fetch_or_acknowledge(self):
        self.deliver()
        rid = self.replies()[0]['id']
        self.as_user(self.b)
        self.assertEqual(self.client.get(self.path()).status_code, 404)
        self.assertEqual(self.mark([rid]).status_code, 404)
        self.assertEqual(self.client.get('/api/tasks').json()[0]['unread_count'], 0)
        self.as_user(self.a)
        self.assertTrue(self.replies()[0]['unread'])

    def test_atomic_reply_and_outbox_on_failure(self):
        with patch.object(slack_stream, 'file_event', side_effect=RuntimeError('outbox unavailable')):
            with self.assertRaises(RuntimeError):
                self.deliver()
        self.assertEqual(self.replies(), [])
        self.assertEqual(slack_stream.user_events(self.a), [])
        self.assertEqual(self.deliver()['status'], 'stored')
        self.assertEqual(len(self.replies()), 1)

    def test_read_state_survives_outbox_prune(self):
        self.deliver()
        slack_stream.prune('2999-01-01')
        self.assertTrue(self.replies()[0]['unread'])
        self.assertEqual(self.client.get('/api/tasks').json()[0]['unread_count'], 1)

    def test_same_workspace_routes_to_all_owned_threads(self):
        with storage.connection() as db:
            db.execute('UPDATE slack_threads SET team_id=? WHERE case_id=?', ('TA', self.cb))
        self.deliver(subtype='thread_broadcast')
        self.assertEqual(len(slack_stream.user_events(self.a)), 1)
        self.assertEqual(len(slack_stream.user_events(self.b)), 1)

    def test_missing_workspace_fails_closed_for_named_users(self):
        self.assertEqual(self.deliver(team=None)['reason'], 'unknown-thread')
        self.assertEqual(self.replies(), [])

    def test_connected_stream_sees_other_worker_db_event(self):
        async def scenario():
            stream = slack_stream.user_stream(self.a)
            self.assertIn('sync', await anext(stream))
            self.deliver()  # persists only, no in-memory broadcast
            self.assertIn('sync', await anext(stream))
            await stream.aclose()
        asyncio.run(scenario())

    def test_initialization_does_not_reset_user_sequence(self):
        storage.initialize()
        third = storage.ensure_user('sso', 'c', 'C')
        self.assertGreater(third, self.b)

    def test_late_own_timestamp_removes_only_own_echo(self):
        self.deliver(ts='10.2')
        self.deliver(ts='10.3')
        slack_history.append_own_message(self.send_a, '10.2', self.a)
        self.assertEqual([r['ts'] for r in self.replies()], ['10.3'])
        self.assertTrue(self.replies()[0]['unread'])

    def test_removed_send_keeps_closed_task_unread_and_thread_acknowledgement(self):
        self.deliver()
        first = self.replies()[0]
        slack_history.forget_send(self.send_a, self.a)
        self.assertEqual(self.client.post(f'/api/tasks/{self.ta}/status').status_code, 200)
        task = self.client.get('/api/tasks').json()[0]
        self.assertEqual(task['status'], 'done')
        self.assertEqual(task['unread_count'], 1)
        self.assertEqual(self.replies()[0]['id'], first['id'])
        self.assertEqual(self.mark([first['id']]).status_code, 200)
        self.assertEqual(self.deliver(ts='10.3')['status'], 'stored')
        self.assertEqual([r['unread'] for r in self.replies()], [False, True])
        self.assertEqual(self.client.get('/api/tasks').json()[0]['unread_count'], 1)
        self.assertTrue(slack_stream.user_events(self.a))
