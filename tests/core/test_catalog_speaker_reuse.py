import unittest
from backend.catalog_task_contract import rerun_feedback
from backend.source_content import _speaker_catalog_index, _scoped_speaker_options, speaker_source_index


class SpeakerEvidenceTests(unittest.TestCase):
    def test_view_qualifier_does_not_steal_thoughts_but_preserves_direct_evidence(self):
        blocks={'EP001':{'P000001':{'kind':'action'},'P000002':{'kind':'dialogue'}}}
        base={'asset_type':'CHARACTER','name':'Clara','definition':{}}
        screen=dict(base,asset_id='VIS',name='Clara（监控画面）',evidence=['EP001:P000001'])
        catalog=[dict(base,asset_id='MAIN'),screen]
        idx=_speaker_catalog_index(catalog,blocks)
        options=lambda label:_scoped_speaker_options(idx,label,'EP001','P000002')
        self.assertEqual(options('Clara（OS）'),['MAIN'])
        self.assertEqual(options('Clara（监控画面）'),['VIS'])
        screen['evidence'].append('EP001:P000002')
        idx=_speaker_catalog_index(catalog,blocks)
        self.assertEqual(options('Clara（OS）'),['VIS'])

    def test_retry_uses_only_current_source_labels_and_exact_valid_turns(self):
        rows=[{'kind':'dialogue','id':pid,'speaker':'保镖A（画外音）'} for pid in ['P1','P2']]
        rows.append({'kind':'action','id':'P3','speaker':'被提及的人'})
        sources=[{'episode_id':'EP001','draft':{'blocks':rows}}]
        self.assertEqual(speaker_source_index(sources),{'保镖A（画外音）':['EP001:P1']})
        old=dict(project_id='a',batch_episode_ids=['EP001'],kind='plan_catalog',
                 catalog_validation={'issues':[dict(code='UNLINKED_SOURCE_SPEAKER',source_name='stale',
                    source_evidence_ids=['EP001:P2','EP001:P3','EP001:P99','EP002:P1'])]})
        payload={'confirmed_sources':sources}
        self.assertFalse(rerun_feedback(old,'b',['EP001'],payload))
        self.assertNotIn('speaker_scope_review',payload)
        self.assertIn('speaker_scope_review',rerun_feedback(old,'a',['EP001'],payload))
        self.assertEqual(payload['speaker_scope_review'],{'保镖A（画外音）':['EP001:P2']})

    def test_existing_speaker_and_new_person_share_the_evidence_field(self):
        from backend.planning_batches import catalog_request
        sources=[{'episode_id':'EP001','draft':{'blocks':[{'id':'P1','kind':'dialogue','speaker':'保镖A（画外音）','text':'收到。'}]}}]
        person={'asset_id':'CHR_001','asset_type':'CHARACTER','name':'保镖A','definition':{}}
        request=catalog_request(sources,[person])
        system=request['system']
        self.assertIn('existing_updates中填写人物的evidence',system)
        self.assertNotIn('既有人物用source_evidence_ids',system)
        props=request['response_format']['json_schema']['schema']['properties']
        updates=props['existing_updates']['items']
        regular=next(item for item in updates.get('anyOf',[updates]) if 'asset_id' in item.get('properties',{}))
        self.assertIn('evidence',regular['properties'])
        self.assertNotIn('source_evidence_ids',regular['properties'])
