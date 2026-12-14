import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
from app import main, storage, slack_history
from tests.pg_support import EngineTestCase
from app.slack_oauth import build_authorize_url


class WorkspaceTests(EngineTestCase):
    def setUp(self):
        super().setUp()
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'data' / 'qa_tests.db'
        storage.initialize()
        self.sender = AsyncMock(side_effect=AssertionError('Real Slack sending forbidden'))
        self.send_patch = patch.object(main, 'post_message', self.sender)
        self.send_patch.start()
        self.client = TestClient(main.app, base_url='http://127.0.0.1:8000')
        # Starlette 0.41 uses a fixed "testclient" peer. Simulate a local socket.
        self.peer_patch = patch('app.local_access.LOCAL_HOSTS', {'localhost','127.0.0.1','::1','testclient'})
        self.peer_patch.start()
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None,None,None)
        self.peer_patch.stop()
        self.send_patch.stop()
        self.temp.cleanup()

    def task(self, jira='QA-1'):
        response = self.client.post('/api/tasks', json={'jira_id':jira,'title':'Payment test'})
        self.assertEqual(response.status_code,201,response.text)
        return response.json()['id']

    def payload(self):
        return {'name':'Run 1','region':'TR','operation':'deposit','mention_users':[],
                'settings':{'fields':{'region':'TR','integration':'HPP','password':'local-test-only','qr':True}},
                'cases':[{'title':'Edited title','text':'Steps\nExpected','comment':'Extra instructions','request_text':'Please test'}]}

    def save(self, task):
        r=self.client.post(f'/api/tasks/{task}/sets',json=self.payload())
        self.assertEqual(r.status_code,201,r.text)
        return r.json()

    def _send_once(self):
        """Record one Slack send through the real endpoint and remember its IDs."""
        task=self.task();saved=self.save(task)
        self.task_id=task;self.set_id=saved['id'];self.case_id=saved['cases'][0]['id']
        payload={key:saved[key] for key in ['region','operation','mention_users']}
        payload['cases']=[{**{key:saved['cases'][0][key] for key in ['title','text','request_text']},
                           'comment':'', 'case_ids':[self.case_id]}]
        sender=AsyncMock(side_effect=[{'ts':'123.0','channel':'C_TEST'},
                                      {'ts':'123.1','channel':'C_TEST'}])
        with patch.object(storage,'get_slack_token',return_value='fake-user-token'), \
             patch.object(main,'get_slack_route',return_value=('C_TEST',[])), \
             patch.object(main,'post_message',sender), \
             patch.object(slack_history,'get_permalink',AsyncMock(side_effect=RuntimeError('no link'))):
            response=self.client.post('/slack/send-cases',json=payload)
            self.assertEqual(response.status_code,200,response.text)
        with storage.connection() as db:
            row=db.execute('SELECT id FROM slack_sends ORDER BY id DESC LIMIT 1').fetchone()
        self.assertIsNotNone(row,'send was not recorded')
        return row[0]

    def test_crud_search_validation(self):
        task=self.task('qa-123')
        self.assertEqual(self.client.get('/api/tasks?q=qa-123').json()[0]['jira_id'],'qa-123')
        self.assertEqual(self.client.post('/api/tasks',json={'jira_id':'QA-123','title':'x'}).status_code,409)
        self.assertEqual(self.client.post('/api/tasks',json={'jira_id':'bad','title':'x'}).status_code,201)
        self.assertEqual(self.client.put(f'/api/tasks/{task}',json={'jira_id':'PAY-3','title':'Updated'}).status_code,200)
        self.assertEqual(self.client.get(f'/api/tasks/{task}').json()['title'],'Updated')
        self.assertEqual(self.client.get('/api/tasks?q=missing').json(),[])
        self.assertEqual(self.client.get('/api/tasks/999999').status_code,404)
        self.assertEqual(self.client.delete(f'/api/tasks/{task}').status_code,204)
        self.assertEqual(self.client.delete(f'/api/tasks/{task}').status_code,404)

    def test_history_isolation_restart_and_cascade(self):
        a,b=self.task(),self.task('QA-2')
        first,second=self.save(a),self.save(a)
        other=self.save(b)
        # Saving again rebuilds the set's cases, so the live rows are `second`'s.
        case=second['cases'][0]
        path=f"/api/tasks/{a}/sets/{second['id']}/cases/{case['id']}"
        for status in ['Passed','Failed','Blocked','Skipped','Not tested']:
            self.assertEqual(self.client.patch(path,json={'status':status}).status_code,200)
        self.assertEqual(self.client.patch(path,json={'status':'Failed','qa_comment':'Issue found','bug_links':['https://jira.example/browse/QA-4']}).status_code,200)
        self.assertEqual(self.client.patch(path,json={'status':'Unknown'}).status_code,422)
        self.assertEqual(self.client.patch(path,json={'status':None}).status_code,422)
        self.assertEqual(self.client.patch(path,json={'bug_links':['javascript:alert(1)']}).status_code,422)
        self.assertEqual(self.client.get(f"/api/tasks/{b}/sets/{second['id']}").status_code,404)
        self.assertEqual(self.client.patch(f"/api/tasks/{b}/sets/{other['id']}/cases/{case['id']}",json={'status':'Passed'}).status_code,404)
        self.client.__exit__(None,None,None)
        self.client.__enter__()  # Lifespan + connection restart over the same file.
        loaded=self.client.get(f"/api/tasks/{a}/sets/{second['id']}").json()
        self.assertEqual(loaded['counts']['Failed'],1)
        self.assertEqual(loaded['cases'][0]['qa_comment'],'Issue found')
        self.assertEqual(loaded['cases'][0]['comment'],'Extra instructions')
        self.assertEqual(loaded['cases'][0]['bug_links'],['https://jira.example/browse/QA-4'])
        self.assertEqual(first['id'],second['id'])
        self.assertEqual(len(self.client.get(f'/api/tasks/{a}/sets').json()),1)
        self.assertEqual(self.client.get(f'/api/tasks/{b}/sets/{other["id"]}').json()['counts']['Not tested'],1)
        self.client.delete(f'/api/tasks/{a}')
        with storage.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM case_sets').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM test_cases').fetchone()[0],1)
        self.sender.assert_not_awaited()

    def test_settings_and_invalid_set_are_atomic(self):
        a,b=self.task(),self.task('QA-2')
        settings={'fields':{'integration':'payout','license':'com','payoutAmount':'100','qr':True},'language':'uk','payout_fee_manual':True,'mention_edits':{'TR':['@testuser1']}}
        self.assertEqual(self.client.put(f'/api/tasks/{a}/settings',json=settings).status_code,200)
        self.assertEqual(self.client.get(f'/api/tasks/{a}/settings').json(),settings)
        self.assertEqual(self.client.get(f'/api/tasks/{b}/settings').json(),{})
        for fields in [{'region':'BAD'},{'qr':'yes'},{'amount':'-1'},{'unknown':'x'}]:
            self.assertEqual(self.client.put(f'/api/tasks/{a}/settings',json={'fields':fields}).status_code,422)
        invalid=self.payload();invalid['cases'].append({'title':'','text':'bad'})
        self.assertEqual(self.client.post(f'/api/tasks/{a}/sets',json=invalid).status_code,422)
        self.assertEqual(self.client.get(f'/api/tasks/{a}/sets').json(),[])
        self.assertEqual(self.client.get(f'/api/tasks/{a}/settings').json(),settings)

    def test_local_access_and_static(self):
        for path in ['/app','/app/workspace.js','/app/workspace.css','/generator','/api/tasks','/api/slack-status']:
            self.assertEqual(self.client.get(path).status_code,200,path)
            self.assertEqual(self.client.get(path,headers={'host':'example.ngrok.app'}).status_code,403,path)
            self.assertEqual(self.client.get(path,headers={'x-forwarded-host':'example.ngrok.app'}).status_code,403,path)
            self.assertEqual(self.client.get(path,headers={'origin':'https://evil.example'}).status_code,403,path)
            self.assertEqual(self.client.get(path,headers={'sec-fetch-site':'cross-site'}).status_code,403,path)
        # Built generator assets served to the browser module.
        for asset in ('generator.js','generator.css'):
            response=self.client.get('/app/'+asset)
            self.assertEqual(response.status_code,200,asset)
            self.assertEqual(response.headers['cache-control'],'no-store')
            self.assertGreater(len(response.content),1000,asset)
        self.assertEqual(self.client.get('/app/other').status_code,404)
        self.assertEqual(self.client.get('/slack/oauth/callback?code=x&state=invalid',headers={'host':'example.ngrok.app'}).status_code,400)
        with patch('app.local_access.LOCAL_HOSTS', {'127.0.0.1','localhost','::1'}):
            self.assertEqual(self.client.get('/app').status_code,403)
        self.assertEqual(self.client.get('/app').headers['cache-control'],'no-store')

    def test_saved_set_slack_and_user_oauth(self):
        task=self.task();saved=self.save(task)
        payload={key:saved[key] for key in ['region','operation','mention_users']}
        payload['cases']=[{key:saved['cases'][0][key] for key in ['title','text','comment','request_text']}]
        sender=AsyncMock(return_value={'ts':'123.1'})
        with patch.object(storage,'get_slack_token',return_value='fake-user-token'),patch.object(main,'get_slack_route',return_value=('C_TEST',[])),patch.object(main,'post_message',sender):
            response=self.client.post('/slack/send-cases',json=payload)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(sender.await_count,3)
        self.assertEqual(sender.call_args_list[0].args[2],'Please test')
        self.assertEqual(sender.call_args_list[1].args[2],'Edited title\n\nSteps\nExpected')
        self.assertEqual(sender.call_args_list[2].kwargs['thread_ts'],'123.1')
        with patch.dict('os.environ',{'SLACK_CLIENT_ID':'fake','SLACK_REDIRECT_URI':'https://example.test/slack/oauth/callback'}):
            url,state=build_authorize_url()
        query=parse_qs(urlsplit(url).query)
        self.assertEqual(query['user_scope'],['chat:write,channels:history,groups:history,users:read,reactions:read,files:read']);self.assertNotIn('scope',query)
        from app import slack_oauth_state
        slack_oauth_state.issue_state(storage.LOCAL_USER_ID,'test-state')
        with patch.object(storage,'get_slack_token',return_value=None),patch.object(storage,'save_slack_token') as save, patch.object(main,'exchange_code',AsyncMock(return_value={'authed_user':{'access_token':'fake-user','id':'U_FAKE'},'team':{'id':'T_FAKE'},'scope':'chat:write'})):
            self.assertEqual(self.client.get('/slack/oauth/callback?state=test-state&code=fake').status_code,200)
            save.assert_called_once_with(storage.LOCAL_USER_ID,'fake-user',slack_user_id='U_FAKE',team_id='T_FAKE',scopes='chat:write')
            # State is single use: replaying the same callback must fail.
            self.assertEqual(self.client.get('/slack/oauth/callback?state=test-state&code=fake').status_code,400)

    def test_blank_licence_is_accepted(self):
        """The workspace sends "" for cases that need no APK; that must not be a 422."""
        task=self.task();saved=self.save(task)
        payload={key:saved[key] for key in ['region','operation','mention_users']}
        base={key:saved['cases'][0][key] for key in ['title','text','comment','request_text']}
        payload['cases']=[{**base,'licence':''}]
        sender=AsyncMock(return_value={'ts':'123.2'})
        with patch.object(storage,'get_slack_token',return_value='fake-user-token'),patch.object(main,'get_slack_route',return_value=('C_TEST',[])),patch.object(main,'post_message',sender):
            response=self.client.post('/slack/send-cases',json=payload)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['sent'],1)

    def test_delete_send_removes_thread_from_slack(self):
        """Our own thread (parent + app replies) is deleted in Slack, then locally."""
        send_id=self._send_once()
        deleted=[]
        async def fake_delete(token,channel,ts):
            deleted.append(ts);return {'ok':True}
        # The parent comes back in the thread too; it must not be counted twice.
        replies=[{'ts':'123.1','bot_id':'B1'},{'ts':'123.0','bot_id':'B1'}]
        with patch.object(storage,'get_slack_token',return_value='fake-user-token'), \
             patch.object(slack_history,'list_thread_replies',AsyncMock(return_value=replies)), \
             patch.object(slack_history,'delete_message',fake_delete):
            response=self.client.delete(f'/api/tasks/{self.task_id}/sets/{self.set_id}/cases/{self.case_id}/slack-sends/{send_id}')
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['deleted_messages'],2)
        self.assertEqual(sorted(deleted),['123.0','123.1'])  # body and parent, each once
        with storage.connection() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM slack_sends WHERE id=?',(send_id,)).fetchone())

    def test_delete_send_refuses_when_a_person_replied(self):
        """A human reply blocks deletion entirely: nothing is removed in Slack."""
        send_id=self._send_once()
        replies=[{'ts':'123.3','user':'U_HUMAN','text':'привет'}]
        deleter=AsyncMock(return_value={'ok':True})
        with patch.object(storage,'get_slack_token',return_value='fake-user-token'), \
             patch.object(slack_history,'list_thread_replies',AsyncMock(return_value=replies)), \
             patch.object(slack_history,'delete_message',deleter):
            response=self.client.delete(f'/api/tasks/{self.task_id}/sets/{self.set_id}/cases/{self.case_id}/slack-sends/{send_id}')
        self.assertEqual(response.status_code,409,response.text)
        self.assertIn('ответы людей',response.json()['detail'])
        self.assertEqual(deleter.await_count,0)
        with storage.connection() as db:
            self.assertIsNotNone(db.execute('SELECT 1 FROM slack_sends WHERE id=?',(send_id,)).fetchone())

    def test_delete_send_ignores_our_own_bot_messages(self):
        """The app posts with the user's token, so its own messages carry bot_id.

        They must not count as "answers from people", otherwise deleting a
        thread with only our messages is refused forever.
        """
        send_id=self._send_once()
        replies=[{'ts':'123.1','user':'U_SELF','bot_id':'B1','text':'case body'},
                 {'ts':'123.2','user':'U_SELF','bot_id':'B1','text':'instructions'},
                 {'ts':'123.3','user':'U_SELF','text':'','files':[{'id':'F1'}]}]
        with storage.connection() as db:
            # The uploaded file id is remembered as ours, so the attachment
            # message is recognised even though it carries no bot flag.
            db.execute("UPDATE slack_sends SET own_ts='[\"123.0\",\"F1\"]' WHERE id=?",(send_id,))
        deleted=[]
        async def fake_delete(token,channel,ts):
            deleted.append(ts);return {'ok':True}
        with patch.object(storage,'get_slack_token',return_value='fake-user-token'), \
             patch.object(slack_history,'list_thread_replies',AsyncMock(return_value=replies)), \
             patch.object(slack_history,'delete_message',fake_delete):
            response=self.client.delete(f'/api/tasks/{self.task_id}/sets/{self.set_id}/cases/{self.case_id}/slack-sends/{send_id}')
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(sorted(deleted),['123.0','123.1','123.2','123.3'])  # every message once
        with storage.connection() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM slack_sends WHERE id=?',(send_id,)).fetchone())

    def test_delete_send_still_refuses_a_real_person_among_ours(self):
        send_id=self._send_once()
        replies=[{'ts':'123.1','user':'U_SELF','bot_id':'B1','text':'case body'},
                 {'ts':'123.2','user':'U_HUMAN','text':'готово'}]
        deleter=AsyncMock(return_value={'ok':True})
        with patch.object(storage,'get_slack_token',return_value='fake-user-token'), \
             patch.object(slack_history,'list_thread_replies',AsyncMock(return_value=replies)), \
             patch.object(slack_history,'delete_message',deleter):
            response=self.client.delete(f'/api/tasks/{self.task_id}/sets/{self.set_id}/cases/{self.case_id}/slack-sends/{send_id}')
        self.assertEqual(response.status_code,409,response.text)
        self.assertEqual(deleter.await_count,0)

    def test_delete_send_rejects_foreign_case(self):
        send_id=self._send_once()
        with storage.connection() as db:
            other=db.execute('SELECT id FROM test_cases WHERE id!=?',(self.case_id,)).fetchone()
        with self.assertRaises(Exception):
            self.client.delete(f'/api/tasks/{self.task_id}/sets/{self.set_id}/cases/{other[0]}/slack-sends/{send_id}')

    def test_delete_send_falls_back_to_body_when_thread_start_is_gone(self):
        """The recorded thread start may be a foreign message that no longer exists.

        Then the case body is its own root message and must still be deleted;
        a failed lookup of the thread start must not silently claim "nothing to
        delete" while the case stays in Slack.
        """
        send_id=self._send_once()
        async def replies(token,channel,ts):
            if ts=='123.0':
                raise RuntimeError('Slack replies failed: thread_not_found')
            return [{'ts':'123.1','bot_id':'B1'}]
        deleted=[]
        async def fake_delete(token,channel,ts):
            deleted.append(ts);return {'ok':True}
        with patch.object(storage,'get_slack_token',return_value='fake-user-token'), \
             patch.object(slack_history,'list_thread_replies',AsyncMock(side_effect=replies)), \
             patch.object(slack_history,'delete_message',fake_delete):
            response=self.client.delete(f'/api/tasks/{self.task_id}/sets/{self.set_id}/cases/{self.case_id}/slack-sends/{send_id}')
        self.assertEqual(response.status_code,200,response.text)
        self.assertIn('123.1',deleted)
        self.assertNotIn('already_gone',response.json())
        with storage.connection() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM slack_sends WHERE id=?',(send_id,)).fetchone())

    def test_own_messages_with_identical_ts_are_kept_in_order(self):
        """Two posts in the same Slack second must not be merged.

        Merging them used to lose the case body, which then looked like a
        foreign root message.
        """
        send_id=self._send_once()
        slack_history.append_own_message(send_id,'123.0')
        with storage.connection() as db:
            own=json.loads(db.execute('SELECT own_ts FROM slack_sends WHERE id=?',(send_id,)).fetchone()[0])
        self.assertEqual(own,['123.0','123.1','123.0'])

    def test_delete_send_when_thread_already_gone_in_slack(self):
        """A thread deleted by hand must not fail: only the local record goes."""
        send_id=self._send_once()
        boom=AsyncMock(side_effect=RuntimeError('Slack replies failed: thread_not_found'))
        with patch.object(storage,'get_slack_token',return_value='fake-user-token'), \
             patch.object(slack_history,'list_thread_replies',boom):
            response=self.client.delete(f'/api/tasks/{self.task_id}/sets/{self.set_id}/cases/{self.case_id}/slack-sends/{send_id}')
        self.assertEqual(response.status_code,200,response.text)
        self.assertTrue(response.json()['already_gone'])
        self.assertEqual(response.json()['deleted_messages'],0)
        with storage.connection() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM slack_sends WHERE id=?',(send_id,)).fetchone())

    def test_delete_send_ignores_message_not_found(self):
        """A message already removed in Slack is skipped, the rest still runs."""
        send_id=self._send_once()
        async def deleter(token,channel,ts):
            return {'ok': False, 'error': 'message_not_found'}
        with patch.object(storage,'get_slack_token',return_value='fake-user-token'), \
             patch.object(slack_history,'list_thread_replies',AsyncMock(return_value=[{'ts':'123.1'}])), \
             patch.object(slack_history,'delete_message',deleter):
            response=self.client.delete(f'/api/tasks/{self.task_id}/sets/{self.set_id}/cases/{self.case_id}/slack-sends/{send_id}')
        self.assertEqual(response.status_code,200,response.text)
        with storage.connection() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM slack_sends WHERE id=?',(send_id,)).fetchone())

    def test_unknown_licence_is_still_rejected(self):
        task=self.task();saved=self.save(task)
        payload={key:saved[key] for key in ['region','operation','mention_users']}
        base={key:saved['cases'][0][key] for key in ['title','text','comment','request_text']}
        payload['cases']=[{**base,'licence':'other'}]
        with patch.object(storage,'get_slack_token',return_value='fake-user-token'):
            response=self.client.post('/slack/send-cases',json=payload)
        self.assertEqual(response.status_code,422)

    def test_copy_creates_a_new_task_with_the_copy_suffix(self):
        task=self.task();saved=self.save(task)
        response=self.client.post(f'/api/tasks/{task}/copy',json={'title_suffix':' COPY'})
        self.assertEqual(response.status_code,201,response.text)
        copy=response.json()['task']
        self.assertNotEqual(copy['id'],task)
        self.assertEqual(copy['title'],'Payment test COPY')
        # The Jira ID is unique per owner, so the copy starts without one.
        self.assertIsNone(copy['jira_id'])
        self.assertEqual(copy['region'],'TR')
        tasks=[item['id'] for item in self.client.get('/api/tasks').json()]
        self.assertIn(copy['id'],tasks)
        copied_set=self.client.get(f"/api/tasks/{copy['id']}/sets").json()[0]
        original_set=self.client.get(f'/api/tasks/{task}/sets').json()[0]
        self.assertEqual(copied_set['case_count'],original_set['case_count'])
        # A copy is a fresh record: no case ID is shared with the source.
        source=self.client.get(f"/api/tasks/{task}/sets/{saved['id']}").json()
        clone=self.client.get(f"/api/tasks/{copy['id']}/sets/{copied_set['id']}").json()
        self.assertNotEqual(source['cases'][0]['id'],clone['cases'][0]['id'])
        self.assertEqual(source['cases'][0]['text'],clone['cases'][0]['text'])

    def test_copy_never_inherits_slack_history(self):
        task=self.task();saved=self.save(task)
        case_id=saved['cases'][0]['id']
        with storage.connection() as db:
            send_id=db.execute(
                "INSERT INTO slack_sends(owner_user_id,channel,ts,sent_at) VALUES(?,?,?,?)",
                (storage.LOCAL_USER_ID,'C1','1.0','now')).lastrowid
            db.execute('INSERT INTO slack_send_cases(send_id,case_id) VALUES(?,?)',(send_id,case_id))
        response=self.client.post(f'/api/tasks/{task}/copy',json={})
        self.assertEqual(response.status_code,201,response.text)
        copy_id=response.json()['task']['id']
        with storage.connection() as db:
            sends=db.execute(
                'SELECT count(*) AS c FROM slack_send_cases WHERE case_id IN '
                '(SELECT id FROM test_cases WHERE set_id IN (SELECT id FROM case_sets WHERE task_id=?))',
                (copy_id,)).fetchone()['c']
        self.assertEqual(sends,0)


if __name__=='__main__':
    unittest.main()
