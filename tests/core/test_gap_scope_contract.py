import copy
import unittest

from backend.catalog_gap_closure import apply, canonical_id, resolve_retry_id, targets
from backend.planning_followup import catalog_followups, merge_scene_patch, scene_patch_request


EP = 'EP001'


def hint(*refs, target='路人', description='远处经过的人', kind='MISSING_GROUP', **extra):
    return dict(kind=kind, target_ref=target, description=description, source_evidence_ids=list(refs), **extra)


def fixture(*claims):
    scenes = [dict(scene_id='S'+str(n), source_end_id=pid, source_paragraph_ids=[pid],
                   people=[], location_refs=[]) for n, pid in enumerate(('P1', 'P2', 'P3'), 1)]
    entry = dict(scenes=scenes, unresolved=list(claims))
    catalog = [dict(asset_type=kind, asset_id=ident, name=name) for kind, ident, name in (
        ('LOCATION','LOC_A','外厅'), ('LOCATION','LOC_B','内厅'),
        ('CHARACTER','CHR_A','陈安'), ('CHARACTER','CHR_B','林宁'))]
    staging = dict(frozen=dict(catalog=catalog), batches=[
        dict(source_versions={EP:'v'}, relationships=dict(episodes={EP:entry}))])
    return entry, staging


class GapScopeContractTests(unittest.TestCase):
    def test_reworded_exact_object_does_not_block_other_scene(self):
        entry, staging = fixture(hint('P1'), hint(EP+':P1', description='过路人'),
                                 hint('P1', target='记者'), hint('P2'))
        original = copy.deepcopy(entry)
        rows = targets(staging, [EP])
        self.assertEqual([(r['scene_id'],r['target_ref']) for r in rows.values()],
                         [('S1','路人'),('S1','记者'),('S2','路人')])
        self.assertEqual(next(iter(rows.values()))['description'], '远处经过的人\n过路人')
        self.assertEqual(entry, original)
        entry['unresolved'][0].pop('target_ref')
        entry['unresolved'][1].pop('target_ref')
        with self.assertRaisesRegex(ValueError,'区分'): targets(staging,[EP])
        entry['unresolved']=[hint('P1'),hint('P1','P2')]
        with self.assertRaisesRegex(ValueError,'区分'): targets(staging,[EP])

    def test_source_range_rebinds_only_one_scene_and_preserves_unaffected_part(self):
        for ref, expected in [('P1-P3','P2'), (EP+':P1-P3',EP+':P2')]:
            with self.subTest(ref=ref):
                entry, staging = fixture(hint(ref))
                wanted = targets(staging, [EP])
                self.assertEqual([t['source_evidence_ids'] for t in wanted.values()],
                                 [[EP+':P1'],[EP+':P2'],[EP+':P3']])
                source = dict(episode_id=EP,locked_version='v',draft=dict(blocks=[
                    dict(id=pid) for pid in ('P1','P2','P3')]))
                followups = catalog_followups(staging, staging['frozen'], [EP], ready_scenes={EP:['S1','S3']})
                sources, scope = scene_patch_request([source],followups)
                self.assertEqual([b['id'] for b in sources[0]['draft']['blocks']], ['P1','P3'])
                rows = scope[EP]['scenes']
                data = {'relationships':{'episodes':{EP:dict(scenes=rows,unresolved=[])}}}
                merged = merge_scene_patch(data,scope)['relationships']['episodes'][EP]
                self.assertEqual(merged['unresolved'][0]['source_evidence_ids'],[expected])
                self.assertEqual(merged['scenes'][1],entry['scenes'][1])
                data['relationships']['episodes'][EP]['unresolved']=[hint(ref)]
                with self.assertRaisesRegex(ValueError,'超出'):
                    merge_scene_patch(data,scope)

    def test_location_retry_preserves_scoped_id_and_old_receipt(self):
        def location(place=None):
            other = {'unconfirmed_location_ref':place} if place else {}
            return hint('P1',kind='MISSING_LOCATION',target='大厅',**other)
        entry, staging = fixture(location('LOC_A'),location('LOC_B'),location())
        pending=targets(staging,[EP])
        a, b, unscoped=pending.values()
        self.assertEqual(len({canonical_id(row) for row in (a,b,unscoped)}),3)
        old = {k:v for k,v in a.items() if k!='unconfirmed_location_ref'}
        for issued in (a,old):self.assertEqual(resolve_retry_id(pending,issued),a['gap_id'])
        entry['unresolved'].pop(0)
        self.assertNotIn(resolve_retry_id(targets(staging,[EP]),old),targets(staging,[EP]))
        staging['catalog_gap_decisions']={a['gap_id']:{**a,'outcome':'not_required',
            'target_source_evidence_ids':a['source_evidence_ids']}}
        self.assertEqual(set(targets(staging,[EP],remaining=True)),{b['gap_id'],unscoped['gap_id']})

    def test_frozen_single_speaker_rejects_contradictory_person_only(self):
        entry, staging = fixture(hint('P1',target='陈安',kind='MISSING_CHARACTER'))
        bindings=entry['scenes'][0]['catalog_review_bindings']=[
            dict(source_name='陈安',source_paragraph_ids=['P1'],asset_ids=['CHR_A'],resolution='visual_person')]
        def dispatch():
            t,=targets(staging,[EP]).values()
            req=dict(payload=dict(gap_targets=[t],confirmed_sources=[
                dict(episode_id=EP,draft=dict(blocks=[dict(id='P1',kind='dialogue',speaker='陈安',text='陈安：快走。')]))]))
            answer=dict(gap_id=t['gap_id'],outcome='reuse',asset_ids=['CHR_B'],
                        evidence=[dict(source_ref=EP+':P1')],reason='核对原文')
            return apply(req,[answer],dict(new_assets=[],existing_updates=[]),staging['frozen']['catalog'],staging)
        with self.assertRaisesRegex(ValueError,'归属'):dispatch()
        bindings.append({**bindings[0],'asset_ids':['CHR_B']})
        self.assertNotIn('verified_speaker_ref',next(iter(targets(staging,[EP]).values())))
        bindings.clear()
        self.assertNotIn('verified_speaker_ref',next(iter(targets(staging,[EP]).values())))

    def test_only_an_unambiguous_contradictory_wearer_rejects_event_or_scene_look(self):
        from backend.catalog_wardrobe import check_wardrobe

        def person(aid,name):
            return dict(asset_id=aid,asset_type='CHARACTER',name=name,
                        definition={'source_name':name,'role_tier':'IMPORTANT'})
        people=[person('CHR_A','陈宁'),person('CHR_B','林浩')]
        base=dict(asset_id='LOOK_BASE',parent_asset_id='CHR_B',asset_type='LOOK',name='西装',
                  definition={'look_slot':'LOOK_A','wardrobe_base':'深蓝西装'},evidence=['EP001:P1'])
        def check(slot, name, text, owner='CHR_B', cast=people):
            look=dict(asset_id='LOOK_NEW',asset_type='LOOK',parent_asset_id=owner,name=name,
                      definition={'look_slot':slot,'wardrobe_base':name},evidence=['EP001:P1'])
            docs=[dict(episode_id='EP001',draft={'blocks':[dict(id='P1',kind='action',text=text)]})]
            check_wardrobe([*cast,base],[*cast,base,look],docs,scene_repair=True)
        text='陈宁穿着病号服，林浩推门走进病房。'
        for slot in ('SPECIAL_HOSPITAL','SOURCE_SCENE'):
            with self.subTest(slot=slot):
                with self.assertRaisesRegex(ValueError,'CHR_A'):check(slot,'病号服',text)
                check(slot,'病号服',text,owner='CHR_A')
                check(slot,'病号服','陈宁穿着病号服，林浩也是。')
                check(slot,'病号服','陈宁穿着病号服，林浩也穿着病号服。')
                check(slot,'病号服','他穿着病号服，两个人都看向窗外。')
                check(slot,'病号服',text,cast=[*people,person('CHR_C','陈宁')])
        with self.assertRaisesRegex(ValueError,'CHR_A'):
            check('SOURCE_SCENE','橙色潜水服','陈宁穿着橙色潜水服，林浩推开仓门。')
