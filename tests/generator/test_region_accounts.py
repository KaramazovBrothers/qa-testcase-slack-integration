import unittest
from tests.generator import test_unified_save
from app import storage,main
from app.current_user import get_current_user_id
from tests.pg_support import EngineTestCase


class RegionAccountsTests(EngineTestCase):
    def setUp(self):
        super().setUp()
        test_unified_save.UnifiedSaveTests.setup_workspace(self)
    draft=test_unified_save.UnifiedSaveTests.draft
    save=test_unified_save.UnifiedSaveTests.save
    with_cases=test_unified_save.UnifiedSaveTests.with_cases
    def _with_assignment(self, task='QA-1'):
        """A draft whose single case is linked to a freshly saved account."""
        saved=self.save(self.with_cases())
        account=saved['task']['test_accounts'][0]['id']
        p=self.with_cases()
        p['task_id']=saved['task']['id'];p['set_id']=saved['set']['id']
        p['cases'][0].update(id=saved['set']['cases'][0]['id'],test_account_id=account)
        return self.save(p), account

    def test_reuse_between_tasks_region_filter_and_explicit_delete(self):
        # One account serves two tasks of the region; an explicit delete clears
        # every assignment but keeps the case text.
        first=self.save(self.with_cases())
        account=first['task']['test_accounts'][0]['id']
        p=self.with_cases();p['client_key']='task-two';p['jira_id']='QA-2'
        p['task_id']=first['task']['id'];p['set_id']=first['set']['id']
        p['cases'][0].update(id=first['set']['cases'][0]['id'],test_account_id=account)
        linked=self.save(p)
        self.assertEqual(linked['set']['cases'][0]['test_account_id'],account)
        self.assertEqual(len(linked['task']['test_accounts']),1)
        self.assertEqual(len(self.client.get('/api/tasks/accounts?region=EC').json()),1)
        self.assertEqual(self.client.get('/api/tasks/accounts?region=TR').json(),[])
        # An empty list must not delete the region's accounts.
        self.save(self.draft('third'))
        self.assertEqual(len(self.client.get('/api/tasks/accounts?region=EC').json()),1)
        # An explicit delete drops the assignment from every case of the region.
        response=self.client.post('/api/tasks/accounts',
                                   json={'region':'EC','deleted_account_ids':[account]})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.client.get('/api/tasks/accounts?region=EC').json(),[])
        live=self.client.get(f"/api/tasks/{first['task']['id']}/sets").json()
        cleared=self.client.get(f"/api/tasks/{first['task']['id']}/sets/{live[0]['id']}").json()
        self.assertIsNone(cleared['cases'][0]['test_account_id'])
        self.assertIn('AccountID: 123',cleared['cases'][0]['text'])

    def test_deduplication_remaps_new_case_assignment(self):
        a,account=self._with_assignment();p=self.with_cases();p['client_key']='duplicate-entry';p['test_accounts'][0]['id']=None
        p['task_id']=a['task']['id'];p['set_id']=a['set']['id']
        p['cases'][0].update(id=a['set']['cases'][0]['id'],test_account_id=account)
        b=self.save(p)
        self.assertEqual(b['set']['cases'][0]['test_account_id'],account)
        self.assertEqual(len(b['task']['test_accounts']),1)
        storage.initialize()
        self.assertEqual(len(self.client.get('/api/tasks/accounts?region=EC').json()),1)

    def test_owner_and_region_access_isolation(self):
        a=self.save(self.with_cases())
        with storage.connection() as db:
            db.execute("INSERT INTO users(id,auth_provider,auth_subject,display_name,created_at,updated_at) VALUES(2,'test','other','Other','now','now')")
        main.app.dependency_overrides[get_current_user_id]=lambda:2
        self.addCleanup(main.app.dependency_overrides.clear)
        self.assertEqual(self.client.get('/api/tasks/accounts?region=EC').json(),[])
        other={**self.with_cases()['test_accounts'][0],'id':a['task']['test_accounts'][0]['id']}
        response=self.client.post('/api/tasks/accounts',json={'region':'EC','test_accounts':[other]})
        self.assertEqual(response.status_code,404)
        response=self.client.post('/api/tasks/accounts',json={'region':'EC','deleted_account_ids':[a['task']['test_accounts'][0]['id']]})
        self.assertEqual(response.status_code,404)
        main.app.dependency_overrides.clear()
        # The same numeric id in another region belongs to the region check.
        response=self.client.post('/api/tasks/accounts',json={'region':'TR','test_accounts':[other]})
        self.assertEqual(response.status_code,404)
        self.assertEqual(self.client.get('/api/tasks/accounts?region=invalid').status_code,422)

    def test_standalone_account_save_no_task(self):
        response=self.client.post('/api/tasks/accounts',json={'region':'EC','test_accounts':self.with_cases()['test_accounts']})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.client.get('/api/tasks').json(),[])
        response=self.client.post('/api/tasks/accounts',json={'region':'EC','test_accounts':self.with_cases()['test_accounts']})
        self.assertEqual(len(response.json()['accounts']),1)
        self.sender.assert_not_awaited()
