import copy
import json
import os
import sqlite3
import unittest
from pathlib import Path

from backend import native
from backend.planning_batches import _ground_group_labels


class GroupSourceLabelTests(unittest.TestCase):
    def project(self,target,action,*,kind='action',heading='校门口正中央（外）',evidence=None,writable=None):
        blocks={'P1':{'id':'P1','kind':'scene','text':heading,'location':heading},
                'P2':{'id':'P2','kind':kind,'text':action},
                'P3':{'id':'P3','kind':'action','text':'众人下车。'}}
        hint={'kind':'MISSING_GROUP','target_ref':target,'source_evidence_ids':evidence or ['P2']}
        entry={'scenes':[{'scene_id':'S1','source_paragraph_ids':['P1','P2']},
                         {'scene_id':'S2','source_paragraph_ids':['P3']}],'unresolved':[hint]}
        proof=_ground_group_labels('EP001',entry,blocks,writable)
        if proof:
            self.assertEqual(proof[0]['original'],target)
            self.assertIn(hint['target_ref'],action)
        return hint['target_ref'],proof

    def test_supported_surface_forms(self):
        for target,action,expected in (
                ('校门口围观家长','▲灯光亮起，围观家长纷纷拍照。','围观家长'),
                ('其余七个赛道的家长','其他七个赛道的家长远远甩在身后。','其他七个赛道的家长'),
                ('海外媒体记者群','十几个扛着长枪短炮的海外媒体记者立刻冲进大厅。','十几个扛着长枪短炮的海外媒体记者'),
                ('十几个海外媒体记者','十几个扛着长枪短炮的海外媒体记者立刻冲进大厅。','十几个扛着长枪短炮的海外媒体记者')):
            with self.subTest(target=target):
                self.assertEqual(self.project(target,action)[0],expected)

    def test_different_or_unsupported_groups_and_out_of_scope_are_preserved(self):
        for target,action,options in (
                ('校门口围观家长','▲邻校围观家长纷纷拍照。',{}),
                ('车库围观家长','▲围观家长纷纷拍照。',{}),
                ('八名海外记者','十八名扛着相机的海外记者冲进大厅。',{}),
                ('海外记者群','▲两名海外记者走。三名海外记者站着。',{}),
                ('记者群','五名记者站起来。',{'kind':'dialogue'}),
                ('记者群','▲没有五名记者站在那里。',{}),
                ('记者群','▲八名记者会工作人员离开。',{}),
                ('记者群','▲八名记者站定。',{'writable':{'S2'}}),
                ('记者群','▲八名记者站定。',{'evidence':['P2','P3']}),
                ('海外记者群','▲海外记者们纷纷入场。',{}),
                ('三名警察','▲三名警察走出房间。',{})):
            with self.subTest(target=target,action=action):
                self.assertEqual(self.project(target,action,**options),(target,[]))

    @unittest.skipUnless(os.environ.get('R52_REPAIR_HISTORY_DB'),'requires read-only receipts')
    def test_full_recovery_including_publication_validation(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from backend.engine import Engine
        dbpath=Path(os.environ['R52_REPAIR_HISTORY_DB']).resolve()
        with sqlite3.connect(dbpath.as_uri()+'?mode=ro',uri=True) as conn:
            conn.execute('pragma query_only=on')
            en=Engine.__new__(Engine)
            en.provider=SimpleNamespace(execution_policy='managed')
            lock=nullcontext();lock.local=SimpleNamespace()
            en.store=SimpleNamespace(connection=conn,root=dbpath.parent,state={'jobs':{},'projects':{},'workbench':{}},lock=lock)
            for prefix,episode in [('224c526','EP012'),('ff4b361','EP038'),('2eab195','EP045'),('bb2b486','EP045')]:
                row=conn.execute('select document from jobs where id glob ?',('JOB_'+prefix+'*',)).fetchone()
                if not row:self.skipTest('project receipt unavailable')
                j=json.loads(row[0])
                r=en._parse_result(j,j['raw'],allow_partial_prompts=True)
                self.assertIn(episode,r['relationship_coverage']['recovered_episode_ids'])
                self.assertTrue(any(p['operation']=='ground_group_label_in_source' and p['episode_id']==episode
                                    for p in r['relationship_shape_projection']))
                if prefix=='ff4b361':
                    self.assertIn('EP033',r['relationship_coverage']['missing_episode_ids'])
