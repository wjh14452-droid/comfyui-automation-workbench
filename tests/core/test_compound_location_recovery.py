"""A composite title may reuse separate, explicitly established places."""
from copy import deepcopy
from unittest import TestCase

from backend import native  # Load the workbench's bundled script modules.
from backend.catalog_repair import _refresh_location_obligations
from backend.catalog_scope_evidence import (_heading_places, location_scope_targets,
    initial_location_authority, shared_heading_targets)
from backend.catalog_task_contract import _locations_without_reuse, replaces_catalog_rerun, rerun_feedback
from backend.missing_look import _source_blocks
from backend.source_content import bind_source_places, catalog_gaps


def source(*places):
    return [dict(episode_id='EP001',locked_version='v1',draft={'blocks':[
        dict(id=f'P{i:06}',kind='scene',text=f'1-{i} {name}') for i,name in enumerate(places,1)]})]


def location(n,name):
    return dict(asset_id=f'LOC_{n:03}',asset_type='LOCATION',name=name,
                definition=dict(source_name=name,usage_rules=dict(episode_ids=['EP001'])),
                evidence=[f'EP001:P{n:06}'])


class SharedHeadings(TestCase):
    def setUp(self):
        self.src=source('CLINIC CORRIDOR 黎明前 内','CLINIC COLD ROOM 黎明前 内',
                        'CLINIC CORRIDOR / COLD ROOM 黎明前 内')
        self.both=[location(1,'CLINIC CORRIDOR'),location(2,'CLINIC COLD ROOM')]
        self.ref='EP001:P000003'
        self.obligation=dict(code='MISSING_LOCATION_SCOPE',source_name='CLINIC CORRIDOR / COLD ROOM（内）',
                             source_evidence_ids=[self.ref],episode_ids=['EP001'])

    def test_same_scope_shorthand_keeps_original_and_both_places(self):
        old=deepcopy(self.src)
        targets=location_scope_targets(self.both,self.src)
        self.assertEqual([r['source_evidence_ids'] for r in targets],
            [['EP001:P000001',self.ref],['EP001:P000002',self.ref]])
        self.assertEqual([r['reusable_asset_ids'] for r in targets],[['LOC_001'],['LOC_002']])
        self.assertEqual(catalog_gaps(self.both,self.src),[])
        self.assertEqual(self.src,old)
        rows=old[0]['draft']['blocks']
        rows[-1]['location']='CLINIC CORRIDOR / COLD ROOM'
        self.assertEqual(location_scope_targets(self.both,old),targets)

    def test_repair_names_only_actual_missing_location(self):
        old=[self.obligation]
        for i in (0,1):
            have=[self.both[i]]
            candidate=dict(new_assets=[],existing_updates=[])
            gaps=_refresh_location_obligations(old,candidate,have,self.src)
            self.assertEqual(len(gaps),1)
            self.assertEqual(gaps[0]['source_name'],self.both[1-i]['name']+'（内）')
            self.assertEqual(gaps[0]['source_evidence_ids'],[self.ref])
            targets=location_scope_targets(have,self.src)
            payload=dict(source_asset_targets=gaps,location_scope_targets=targets,
                         location_write_evidence=initial_location_authority(have,self.src,targets))
            self.assertEqual(_locations_without_reuse(payload),gaps)
            candidate['new_assets'].append(self.both[1-i])
            self.assertEqual(_refresh_location_obligations(old,candidate,have,self.src),[])

    def test_english_and_chinese_titles_keep_separate_spatial_references(self):
        src=source('主楼·走廊 日 内','主楼·库房 日 内','主楼·走廊／库房 日 内')
        catalog=[location(1,'主楼·走廊'),location(2,'主楼·库房')]
        hints=shared_heading_targets(catalog,_source_blocks(src))
        self.assertEqual([r['location_refs'] for r in hints[self.ref]],[['LOC_001'],['LOC_002']])
        people=[dict(person_ref='CHR_A',location_refs=['LOC_002']),dict(person_ref='CHR_B',location_refs=['LOC_001'])]
        scene=dict(scene_id='S3',source_paragraph_ids=['P000003'],location_refs=['LOC_001'],people=deepcopy(people))
        relationships={'episodes':{'EP001':{'scenes':[scene]}}}
        bind_source_places(relationships,src,catalog)
        self.assertEqual(scene['location_refs'],['LOC_001','LOC_002'])
        self.assertEqual(scene['people'],people)
        self.assertEqual(bind_source_places(relationships,src,catalog),[])

    def test_no_cross_episode_guess_or_unproven_expansion(self):
        for names in [('A 日 内','B 日 外','A / B 日 内'),('A 日 内','B 日 内','A / B 日 外/内'),
                      ('A 日 内','B 日 内','A / C 日 内'),('A 日 内','B 日 内','A / A 日 内'),
                      ('WEST CORRIDOR 日 内','EAST LAB 日 内','WEST CORRIDOR / LAB 日 内'),
                      ('A / B 日 内','B 日 内','A 日 内')]:
            src=source(*names)
            self.assertFalse(shared_heading_targets([], _source_blocks(src)),names)
        for flag in ('analysis_only','uncertain'):
            src=deepcopy(self.src)
            src[0]['draft']['blocks'][1][flag]=True
            self.assertFalse(shared_heading_targets([],_source_blocks(src)))
        later=source('CLINIC CORRIDOR / COLD ROOM 黎明前 内')[0]
        later['episode_id']='EP002'
        self.assertNotIn('EP002:P000001',shared_heading_targets(self.both,_source_blocks(self.src+[later])))

    def test_scope_and_numbered_metadata_are_not_location_separators(self):
        src=source('庄园车道 日 外/内','日 内 书房','日 外 庭院')
        rows=src[0]['draft']['blocks']
        self.assertEqual(_heading_places(rows[0],rows),['庄园车道（外/内）'])
        self.assertEqual(_heading_places(rows[1],rows),['书房（内）'])
        self.assertFalse(shared_heading_targets([],_source_blocks(src)))

    def test_rerun_explains_two_places_without_demanding_a_composite_asset(self):
        job=dict(project_id='P',kind='plan_catalog',batch_episode_ids=['EP001'],
                 catalog_validation=dict(issues=[self.obligation]))
        payload=dict(confirmed_sources=self.src,location_scope_targets=location_scope_targets([],self.src))
        rerun_feedback(job,'P',['EP001'],payload)
        self.assertEqual(payload['catalog_scope_review'][0]['places'],
                         ['CLINIC CORRIDOR（内）','CLINIC COLD ROOM（内）'])

    def test_only_direct_failed_batch_retry_can_rejoin_source(self):
        flow=dict(id='F',project_id='P',job_id='J2',stage='plan',plan_phase='catalog',status='PAUSED')
        parent=dict(id='J1',project_id='P',kind='plan_catalog',batch_episode_ids=['EP001'],
                    input_snapshot={'draft':self.src},status='FAILED',stage='response_format')
        current=dict(parent,id='J2',request_id='auto:F:catalog-batch-rerun:J1',
                     request={'catalog_full_batch_rerun':True})
        self.assertTrue(replaces_catalog_rerun(flow,current,parent))
        for change in (dict(request_id='auto:F:catalog-batch-rerun:OTHER'),dict(status='RUNNING'),
                       dict(batch_episode_ids=['EP002']),dict(project_id='Q'),dict(published=True),
                       dict(input_snapshot={'draft':self.src,'planning_staging':{'different':True}}),
                       dict(input_snapshot={'draft':None}),dict(request={}),dict(catalog_reconcile=True)):
            self.assertFalse(replaces_catalog_rerun(flow,dict(current,**change),parent),change)
        self.assertFalse(replaces_catalog_rerun(dict(flow,job_ids=['parallel']),current,parent))
