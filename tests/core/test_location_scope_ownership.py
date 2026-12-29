"""Scope permissions, replay and scene projection share the same physical evidence."""
from copy import deepcopy
from unittest import TestCase

from backend import native
from backend.catalog_scope_evidence import (constrain_catalog_updates, grounded_location_scopes,
    initial_location_authority, location_scope_targets)
from backend.missing_look import _source_blocks
from backend.planning_batches import catalog_request
from backend.source_content import catalog_gaps


def page(place='HOTEL HALLWAY',action='走廊尽头的木门打开。'):
    return [dict(episode_id='EP002',locked_version='v1',draft={'blocks':[
        dict(id='P000001',kind='scene',text='2-1 '+place+' 夜 内'),
        dict(id='P000002',kind='action',text='▲'+action)]})]


def asset(name='走廊尽头',aid='LOC_001'):
    return dict(asset_id=aid,asset_type='LOCATION',name=name,evidence=['EP001:P000001'],
                definition=dict(source_name=name,usage_rules=dict(episode_ids=['EP001'],
                    evidence_paragraph_ids=['EP001:P000001'])))


def authority(assets,sources):
    targets=location_scope_targets(assets,sources)
    return initial_location_authority(assets,sources,targets)


class LocationOwnership(TestCase):
    def test_unqualified_action_is_not_a_cross_set_permission(self):
        for place,action in [('走廊尽头','走廊尽头是一扇门。'),
                             ('楼梯口','她朝楼梯口走。'),
                             ('END OF THE HALLWAY','At the end of the hallway she pauses.')]:
            with self.subTest(place=place):
                rows=[asset(place)]
                inputs=page(action=action)
                self.assertEqual(authority(rows,inputs),{})
                r=catalog_request(inputs,rows)
                self.assertNotIn('LOC_001',r['payload']['writable_existing_asset_ids'])
                self.assertNotIn('LOC_001',r['payload']['location_write_evidence'])
                self.assertNotIn('逐项覆盖source_asset_targets',str(r['response_format']))

    def test_primary_explicit_and_qualified_proof_survive(self):
        self.assertEqual(authority([asset()],page('走廊尽头'))['LOC_001'],
                         ['EP002:P000001','EP002:P000002'])
        a=asset()
        a['evidence'].append('EP002:P000002')
        self.assertEqual(authority([a],page())['LOC_001'],['EP002:P000002'])
        a=asset()
        a['definition']['aliases']=['东楼走廊尽头']
        self.assertEqual(authority([a],page(action='切回东楼走廊尽头。'))['LOC_001'],['EP002:P000002'])
        self.assertIn('LOC_001',authority([asset('石拱桥')],page(action='回忆中，石拱桥外亮起灯光。')))

    def test_historical_scope_cleanup_is_idempotent_and_never_changes_primary(self):
        a=asset()
        u=a['definition']['usage_rules']
        u['episode_ids'].append('EP002')
        u['evidence_paragraph_ids'].append('EP002:P000002')
        original=deepcopy(a)
        rows,notes=grounded_location_scopes([a],_source_blocks(page()))
        self.assertEqual(a,original)
        self.assertEqual(rows,[asset()])
        self.assertEqual(notes[0]['source_evidence_ids'],['EP002:P000002'])
        self.assertEqual(grounded_location_scopes(rows,_source_blocks(page())),(rows,[]))
        a['evidence'].append('EP002:P000002')
        self.assertEqual(grounded_location_scopes([a],_source_blocks(page())),([a],[]))

    def test_authenticated_replay_discards_only_obsolete_relative_permission(self):
        a=asset()
        req=catalog_request(page(),[a])
        payload=req['payload']
        payload['writable_existing_asset_ids']=['LOC_001']
        payload['location_write_evidence']={'LOC_001':['EP002:P000002']}
        update=dict(asset_id='LOC_001',evidence_paragraph_ids=['EP002:P000002'])
        delta=dict(new_assets=[],existing_updates=[update])
        cleaned,audit=constrain_catalog_updates(req,delta,[a],page())
        self.assertEqual(cleaned['existing_updates'],[])
        self.assertTrue(audit)
        payload['location_write_evidence']['LOC_001'].append('EP002:P000001')
        with self.assertRaisesRegex(ValueError,'地点许可'):
            constrain_catalog_updates(req,delta,[a],page())

    def test_duplicate_alias_does_not_orphan_an_existing_action_anchor(self):
        src=page('WEST WING ROOM','她坐在房里。')
        a=asset('WEST WING ROOM')
        a['evidence'].append('EP002:P000002')
        b=asset('南楼房间','LOC_002')
        b['definition']['aliases']=['WEST WING ROOM']
        rows=[a,b]
        self.assertFalse(catalog_gaps(rows,src))
        self.assertEqual(location_scope_targets(rows,src)[0]['reusable_asset_ids'],['LOC_001'])
        b['evidence'].append('EP002:P000002')
        self.assertTrue(catalog_gaps(rows,src))
        self.assertEqual(location_scope_targets(rows,src)[0]['reusable_asset_ids'],['LOC_001','LOC_002'])

    def test_name_in_dialogue_and_scope_update_are_not_original_visual_proof(self):
        a=asset('WEST WING ROOM')
        b=asset('WEST WING ROOM','LOC_002')
        a['definition']['usage_rules']['evidence_paragraph_ids'].append('EP002:P000002')
        src=page('WEST WING ROOM')
        self.assertTrue(catalog_gaps([a,b],src))
        a['evidence'].append('EP002:P000002')
        src[0]['draft']['blocks'][1].update(kind='dialogue',speaker='speaker')
        self.assertTrue(any(g['code']=='MISSING_LOCATION_SCOPE' for g in catalog_gaps([a,b],src)))
