from copy import deepcopy
import json
import unittest

from backend import native
from backend.catalog_contract import COMPACT_CONTRACT, COMPACT_SCHEMA, encode_catalog
from backend.catalog_gap_closure import active_page, attach, targets
from backend.engine import Engine
from backend.planning_batches import freeze_catalog


def hint(kind, target, *refs):
    return dict(kind=kind,target_ref=target,description=target,source_evidence_ids=list(refs))


def scene(sid, refs, owner=None):
    return dict(scene_id=sid,source_end_id=refs[-1],source_paragraph_ids=refs,location_refs=[],
                people=[dict(person_ref=owner,presence_type='visible',look_refs=[])] if owner else [])


def prepare(catalog, blocks, scenes, hints):
    src=dict(episode_id='EP001',locked_version='v1',draft={'blocks':blocks})
    entry=dict(scenes=scenes,unresolved=hints)
    st=dict(frozen=freeze_catalog(catalog,[src]),batches=[dict(source_versions={'EP001':'v1'},
            relationships={'episodes':{'EP001':entry}})])
    return dict(assets=catalog,planning_staging=st,draft={'confirmed_version':'v1'}),src,entry


def job(p,source):
    req={'catalog_wire_contract':COMPACT_CONTRACT,'system':'','payload':{'confirmed_sources':[source]},
         'response_format':{'json_schema':{'schema':deepcopy(COMPACT_SCHEMA)}}}
    attach(req,p['planning_staging'],['EP001'])
    return dict(kind='plan_catalog',catalog_reconcile=True,batch_episode_ids=['EP001'],request=req,input_snapshot=p)


def wire(j, outcomes, additions=()):
    delta=encode_catalog({'new_assets':list(additions),'existing_updates':[]},COMPACT_CONTRACT)
    rows={}
    for t in j['request']['payload']['gap_targets']:
        status,ids=outcomes.get(t['gap_id'],('not_required',[]))
        rows[t['gap_id']]=dict(outcome=status,asset_ids=ids,reason='依据本项原文',
                               evidence=[dict(source_ref=t['source_evidence_ids'][0])])
    return {**delta,'gap_results':rows}


def parse(j, data):
    return Engine.__new__(Engine)._parse_result(j,json.dumps(data,ensure_ascii=False))


def block(pid, text, **fields):
    return dict(id=pid,kind='action',text=text,**fields)


class GapRecoveryConsistencyTests(unittest.TestCase):
    def make_shared(self):
        person=dict(asset_type='CHARACTER',asset_id='CHR_A',name='陈安')
        new=dict(asset_type='LOOK',asset_id='LOOK_A',name='登山外套',parent_asset_id='CHR_A',
                 evidence=['EP001:P2','EP001:P4'])
        blocks=[block('P1','陈安仍穿着登山外套。'),block('P2','陈安穿上登山外套。'),
                block('P3','围观的人散开。'),block('P4','陈安穿着登山外套。')]
        scenes=[scene('S1',['P1'],'CHR_A'),scene('S2',['P2','P3'],'CHR_A'),scene('S3',['P4'],'CHR_A')]
        hints=[hint('MISSING_LOOK','CHR_A',pid) for pid in ('P1','P2','P4')]
        hints.append(hint('MISSING_GROUP','围观的人','P3'))
        p,src,_=prepare([person],blocks,scenes,hints)
        j=job(p,src)
        choices={'P1':('reuse',['LOOK_A']),'P2':('added',['LOOK_A']),'P3':('unresolved',[]),
                 'P4':('added',['LOOK_A'])}
        outcomes={t['gap_id']:choices[t['source_evidence_ids'][0].split(':')[1]]
                  for t in j['request']['payload']['gap_targets']}
        return j,outcomes,new

    def test_independent_creator_and_earlier_consumer_survive_bad_creator(self):
        j,outcomes,new=self.make_shared()
        result=parse(j,wire(j,outcomes,[new]))
        proof=result['catalog_gap_resolution']
        self.assertEqual(set(proof['ready_scenes']['EP001']),{'S1','S3'})
        self.assertEqual(proof['accepted_new_ids'],['LOOK_A'])
        self.assertEqual(sum(a['asset_id']=='LOOK_A' for a in result['frozen']['catalog']),1)
        self.assertEqual({r['scene_id'] for r in proof['rejected']},{'S2'})

    def test_no_independent_evidence_or_conflicting_designs(self):
        j,outcomes,new=self.make_shared()
        invalid={**new,'evidence':['EP001:P2']}
        with self.assertRaises(ValueError):parse(j,wire(j,outcomes,[invalid]))
        with self.assertRaises(ValueError):parse(j,wire(j,outcomes,[new,{**new,'name':'另一套长裙'}]))
        self.assertNotIn('catalog_gap_decisions',j['input_snapshot']['planning_staging'])

    def make_pages(self):
        catalog=[dict(asset_type='CHARACTER',asset_id='CHR_'+c,name=n) for c,n in [('A','甲'),('B','乙')]]
        n=19
        blocks=[block('P'+str(i),'几位乘客陆续走过。') for i in range(n)]
        hints=[hint('MISSING_CHARACTER','乘客'+str(i),b['id']) for i,b in enumerate(blocks)]
        return prepare(catalog,blocks,[scene('S',[b['id'] for b in blocks])],hints)

    def test_new_and_historical_pages_reissue_only_changed_evidence(self):
        for legacy in (False,True):
            with self.subTest(legacy=legacy):
                p,src,entry=self.make_pages()
                st=p['planning_staging']
                first=job(p,src)
                staged=first['request']['payload']['gap_targets']
                changed=staged[0]
                gid=changed['gap_id']
                result=parse(first,wire(first,{gid:('reuse',['CHR_B'])}))
                Engine.__new__(Engine)._publish(p,first,result)
                if legacy:st['catalog_gap_page'].pop('binding_context')
                kept={t['gap_id'] for t in staged[1:]}
                self.assertEqual(len(targets(st,['EP001'],remaining=True)),7)
                entry['scenes'][0]['catalog_review_bindings']=[dict(source_name=changed['target_ref'],
                    source_paragraph_ids=[changed['source_evidence_ids'][0].split(':')[1]],
                    resolution='visual_person',asset_ids=['CHR_A'])]
                second=job(p,src)
                issued={t['gap_id'] for t in second['request']['payload']['gap_targets']}
                self.assertIn(gid,issued)
                self.assertEqual(len(issued),8)
                self.assertFalse(issued & kept)
                with self.assertRaisesRegex(ValueError,'归属'):parse(second,wire(second,{gid:('reuse',['CHR_B'])}))
                final=parse(second,wire(second,{gid:('reuse',['CHR_A'])}))['catalog_gap_resolution']
                self.assertEqual(final['ready_scenes'],{'EP001':['S']})
                self.assertEqual(len(final['decisions']),19)

    def test_legacy_page_with_matching_frozen_speaker_keeps_work(self):
        p,src,entry=self.make_pages()
        first=job(p,src)
        t=first['request']['payload']['gap_targets'][0]
        result=parse(first,wire(first,{t['gap_id']:('reuse',['CHR_A'])}))
        Engine.__new__(Engine)._publish(p,first,result)
        st=p['planning_staging']
        st['catalog_gap_page'].pop('binding_context')
        entry['scenes'][0]['catalog_review_bindings']=[dict(source_name=t['target_ref'],
            source_paragraph_ids=[t['source_evidence_ids'][0].split(':')[1]],resolution='visual_person',asset_ids=['CHR_A'])]
        self.assertEqual(len(targets(st,['EP001'],remaining=True)),7)

    def test_new_evidence_quarantines_rows_that_depended_on_the_staged_new_asset(self):
        p,src,_=self.make_pages()
        st=p['planning_staging']
        first=job(p,src)
        selected=first['request']['payload']['gap_targets']
        a,b,c=[t['gap_id'] for t in selected[:3]]
        # Independently checked cache rows can reference an earlier new asset.
        previous=wire(first,{a:('added',['CHR_NEW']),b:('reuse',['CHR_NEW']),c:('reuse',['CHR_A'])})
        previous['new_assets']=[dict(asset_id='CHR_NEW',parent_asset_id=None)]
        st['catalog_gap_page']={**first['request']['catalog_gap_window'],'wire':previous}
        all_targets=targets(st,['EP001'])
        all_targets[a]['verified_speaker_ref']='CHR_A'
        kept=active_page(st,all_targets)['wire']
        self.assertNotIn(a,kept['gap_results'])
        self.assertNotIn(b,kept['gap_results'])
        self.assertIn(c,kept['gap_results'])
        self.assertFalse(kept['new_assets'])
        fresh=targets(st,['EP001'])
        fresh[b]['verified_speaker_ref']='CHR_A'
        consumer_changed=active_page(st,fresh)['wire']
        self.assertIn(a,consumer_changed['gap_results'])
        self.assertNotIn(b,consumer_changed['gap_results'])
        self.assertEqual(consumer_changed['new_assets'],previous['new_assets'])

    def test_collective_cheer_is_background_individual_turn_still_requires_review(self):
        group=dict(asset_type='CHARACTER',asset_id='CHR_G',name='旧群体',definition={'crowd_reference':True})
        for speaker,allowed in [('全场宾客',True),('宾客甲',False),('',False)]:
            with self.subTest(speaker=speaker):
                p,src,_=prepare([group],[block('P1','全场宾客一齐鼓掌。'),
                    dict(id='P2',kind='dialogue',speaker=speaker,text=speaker+'：好！')],
                    [scene('S',['P1','P2'],'CHR_G')],[hint('MISSING_LOOK','CHR_G','P1','P2')])
                j=job(p,src)
                if allowed:
                    proof=parse(j,wire(j,{}))['catalog_gap_resolution']
                    self.assertEqual(next(iter(proof['decisions'].values()))['text_background_person_refs'],['CHR_G'])
                else:
                    with self.assertRaisesRegex(ValueError,'本场仍需要'):parse(j,wire(j,{}))
