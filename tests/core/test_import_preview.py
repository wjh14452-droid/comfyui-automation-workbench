"""Use the real local file and SQLite paths with a one-pixel offline fixture."""
import tempfile
import unittest

from backend.engine import Engine
from backend.media import MediaService
from backend.store import FlowError

PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='


class ImportReceipt(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory(dir='tests/work')
        self.addCleanup(root.cleanup)
        self.engine = Engine(root.name, seed=False)
        self.service = MediaService(self.engine)
        p = self.engine.create(dict(name='本地验收',source_kind='production_draft',dialogue_language='zh',
                                    source_text='第1集\n1-1 客厅 日 内\n▲门开了。\n小华：你好。\n'))
        self.pid = p['id']
        with self.engine.store.project_write(self.pid):
            draft = self.engine.store.project(self.pid)
            draft['assets'] = [dict(asset_id='LOC_001',name='客厅',asset_type='LOCATION',definition={})]
            self.engine.store.save()
        self.base = dict(request_id='single',compact_result=True,expected_version=p['version'],
                         expected_provider_mode='fixture')

    def test_display_first_then_review_and_import_again(self):
        service, pid = self.service, self.pid
        body = dict(self.base, filename='test.png', data_base64=PNG)
        receipt = service.upload_candidate(pid,'LOC_001',body)
        original = receipt['candidate']
        self.assertEqual(original['status'],'PENDING_REVIEW')
        self.assertEqual(original['url'],service._url(original['relative_path']))
        self.assertTrue((self.engine.store.root/original['relative_path']).is_file())
        self.assertEqual(service.upload_candidate(pid,'LOC_001',body)['candidate']['id'],original['id'])
        review = service.review(pid,'LOC_001',original['id'],
                                dict(self.base,expected_version=receipt['version'],request_id='review',action='approve'))
        group = dict(self.base,request_id='batch',expected_version=review['version'],
                     images=[dict(asset_id='LOC_001',client_id=cid,filename=cid+'.png',data_base64=data)
                             for cid,data in [('first',PNG),('broken','aaaa'),('last',PNG)]])
        reply = service.upload_candidate_batch(pid,group)
        self.assertEqual([c['client_id'] for c in reply['failed']],['broken'])
        self.assertEqual([c['id'] for c in reply['candidates']],[row['candidate_id'] for row in reply['imported']])
        self.assertEqual(len(reply['candidates']),2)
        for item in reply['candidates']:
            self.assertEqual(item['url'],service._url(item['relative_path']))
            self.assertEqual(item['status'],'PENDING_REVIEW')
        repeat = service.upload_candidate_batch(pid,group)
        self.assertTrue(repeat['replayed'])
        self.assertEqual(repeat['candidates'],reply['candidates'])
        listing=service.library(pid,compact=True)
        row=listing['assets'][0]
        self.assertEqual(listing['version'],reply['version'])
        self.assertEqual(row['selected_candidate_id'],original['id'])
        self.assertEqual([i['url'] for i in row['candidates']], [original['url']]+[c['url'] for c in reply['candidates']])

    def test_lookup_names_follow_the_owner_id_without_renaming_the_asset(self):
        with self.engine.store.project_write(self.pid):
            p=self.engine.store.project(self.pid)
            p['assets'] += [dict(asset_id='CHR_007',name='林律师',asset_type='CHARACTER',definition={}),
                dict(asset_id='LOOK_007_A',asset_type='LOOK',name='墨蓝律所通勤装',
                     parent_asset_id='CHR_007',definition={'character_name':'旧称呼'})]
            self.engine.store.save()
        for compact in (True,False):
            items={a['asset_id']:a for a in self.service.library(self.pid,compact=compact)['assets']}
            look=items['LOOK_007_A']
            self.assertEqual((look['owner_name'],look['name']),('林律师','墨蓝律所通勤装'))
            self.assertNotIn('owner_name',items['LOC_001'])
        self.assertNotIn('owner_name',self.engine.store.project(self.pid)['assets'][-1])

    def test_unaccepted_import_does_not_create_gallery_item(self):
        bad=dict(self.base,images=[dict(asset_id='LOC_001',client_id='broken',filename='bad.png',data_base64='AAAA')])
        reply=self.service.upload_candidate_batch(self.pid,bad)
        self.assertEqual(reply['candidates'],[])
        self.assertEqual(reply['imported'],[])
        self.assertEqual(reply['version'],self.base['expected_version'])
        with self.assertRaises(FlowError):
            self.service.upload_candidate_batch(self.pid, dict(bad,request_id='stale',expected_version=-1))
        self.assertEqual(self.service.library(self.pid,compact=True)['assets'][0]['candidates'],[])

