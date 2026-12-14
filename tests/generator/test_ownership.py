import json
import unittest
import psycopg
from unittest.mock import patch, AsyncMock
from fastapi.testclient import TestClient
from app import main, storage, slack_history
from app.current_user import get_current_user_id
from tests.pg_support import EngineTestCase, scratch_environment


class OwnershipAPITests(EngineTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch('app.local_access.LOCAL_HOSTS', {'127.0.0.1','testclient'}))
        self.client=self.enterContext(TestClient(main.app,base_url='http://127.0.0.1'))
        self.user_id=1
        main.app.dependency_overrides[get_current_user_id]=lambda:self.user_id
        self.addCleanup(main.app.dependency_overrides.clear)
        with storage.connection() as db:
            db.execute("INSERT INTO users(id,auth_provider,auth_subject,display_name,created_at,updated_at) VALUES(2,'test','user-two','Second QA','now','now')")
        self.sender=self.enterContext(patch.object(main,'post_message',AsyncMock(side_effect=AssertionError('No network in ownership tests'))))
        self.task=self.create_task()
        self.path=f"/api/tasks/{self.task['id']}"
        self.settings={'fields':{'method':'User one method','password':'fixture-only'}}
        self.client.put(self.path+'/settings',json=self.settings)
        self.saved=self.client.post(self.path+'/sets',json={'name':'First set','settings':self.settings,'region':'TR','cases':[{'title':'A','text':'Steps'}]}).json()
        self.set_path=f"{self.path}/sets/{self.saved['id']}"
        self.case=self.saved['cases'][0]
        self.case_path=f"{self.set_path}/cases/{self.case['id']}"
        self.delivery=slack_history.record_send([self.case['id']],{'channel':'C_TEST','ts':'1.000002'})

    def create_task(self):
        response=self.client.post('/api/tasks',json={'jira_id':'QA-7','title':'Same Jira, independent task'})
        self.assertEqual(response.status_code,201,response.text)
        return response.json()

    def test_same_jira_per_user_and_independent_settings(self):
        self.assertEqual(self.task['owner_user_id'],1)
        self.user_id=2
        self.assertEqual(self.client.get('/api/tasks?q=QA-7').json(),[])
        other=self.create_task()
        self.assertNotEqual(other['id'],self.task['id']);self.assertEqual(other['owner_user_id'],2)
        self.assertEqual(self.client.get(f"/api/tasks/{other['id']}/settings").json(),{})
        self.assertEqual(len(self.client.get('/api/tasks').json()),1)
        self.assertEqual(self.client.post('/api/tasks',json={'jira_id':'qa-7','title':'Duplicate'}).status_code,409)
        self.user_id=1
        self.assertEqual(self.client.get(self.path+'/settings').json()['fields'],self.settings['fields'])
        self.assertEqual(self.client.get('/api/tasks').json()[0]['id'],self.task['id'])

    def test_all_foreign_record_paths_return_404(self):
        self.user_id=2
        attempts=[('GET',self.path,None),('PUT',self.path,{'jira_id':'QA-9','title':'Wrong owner'}),
                  ('DELETE',self.path,None),('GET',self.path+'/settings',None),
                  ('PUT',self.path+'/settings',{'fields':{}}),('GET',self.path+'/sets',None),
                  ('POST',self.path+'/sets',{'name':'Other','region':'TR','settings':{},'cases':[{'title':'x','text':'y'}]}),
                  ('GET',self.set_path,None),('PATCH',self.case_path,{'status':'Failed'}),
                  ('POST',self.case_path+f'/slack-sends/{self.delivery}/permalink',None)]
        for method,path,payload in attempts:
            with self.subTest(method=method,path=path):
                self.assertEqual(self.client.request(method,path,json=payload).status_code,404)
        self.user_id=1
        self.assertEqual(self.client.get(self.set_path).json()['cases'][0]['status'],'Not tested')

    def test_request_cannot_choose_owner(self):
        self.client.app.dependency_overrides.clear()
        response=self.client.post('/api/tasks?user_id=2',headers={'X-User-ID':'2'},json={'jira_id':'QA-8','title':'Local identity'})
        self.assertEqual(response.json()['owner_user_id'],1)
        self.assertEqual(self.client.post('/api/tasks',json={'jira_id':'QA-9','title':'x','owner_user_id':2}).status_code,422)

    def test_slack_foreign_binding_blocked_before_post(self):
        self.user_id=2
        other=self.create_task()
        saved=self.client.post(f"/api/tasks/{other['id']}/sets",json={'name':'Other','region':'TR','settings':{},'cases':[{'title':'Other','text':'Other'}]}).json()
        self.user_id=1
        with patch.object(storage,'get_slack_token',return_value='fake'),patch.object(main,'get_slack_route',return_value=('C_TEST',[])):
            response=self.client.post('/slack/send-cases',json={'region':'TR','mention_users':[],'cases':[{'title':'x','text':'y','case_ids':[saved['cases'][0]['id']]}]})
        self.assertEqual(response.status_code,404);self.sender.assert_not_awaited()
        with storage.connection() as db:
            with self.assertRaises(psycopg.errors.RaiseException):
                db.execute('INSERT INTO slack_send_cases VALUES(?,?)',(self.delivery,saved['cases'][0]['id']))
        self.user_id=2
        storage.save_slack_token(1, 'fake-local-token')
        self.assertFalse(self.client.get('/api/slack-status').json()['connected'])
        # User 2 has no token of their own: connect-first (401), never a send.
        self.assertEqual(self.client.post('/slack/send-cases',json={'region':'TR','cases':[{'title':'x','text':'y'}]}).status_code,401)
        self.sender.assert_not_awaited()

    def test_foreign_keys_and_no_implicit_owner_transfer(self):
        # PostgreSQL aborts a whole transaction after one rejected statement, so
        # each ownership guard gets its own connection.
        for statement, params in (
            ('UPDATE tasks SET owner_user_id=2 WHERE id=?', (self.task['id'],)),
            ('UPDATE slack_sends SET owner_user_id=2 WHERE id=?', (self.delivery,)),
            ('DELETE FROM users WHERE id=1', ()),
        ):
            with self.subTest(statement=statement):
                with storage.connection() as db:
                    with self.assertRaises(psycopg.errors.Error):
                        db.execute(statement, params)


if __name__ == '__main__':
    unittest.main()
