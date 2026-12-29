"""Publication, targeted scene repair and the downstream director read the same facts."""
import copy
import unittest

from backend import native, scene_cast_facts as cast, scene_prop_facts as props, scene_prop_repair
from backend.planning_followup import limit_patch_fields, merge_scene_patch
from backend.response_schemas import relationships
from backend.wardrobe_scene_slots import _projection


def sources(*pairs):
    return [{'episode_id': 'EP001', 'draft': {'blocks': [
        {'kind': k, 'text': t, 'id': 'P%06d' % i} for i,(k,t) in enumerate(pairs,1)]}}]


def prop(key, name, *anchors):
    return dict(asset_id=key, asset_type='PROP', name=name,
                definition=dict(independent_image_required=True,source_name=name,
                                usage_rules={'evidence_paragraph_ids':list(anchors)}))


def person(who,look,note=''):
    return dict(person_ref=who,look_refs=[look],presence_type='visible',
                location_refs=['ROOM'],presence_rule=note)


def scene(num,refs):
    return dict(scene_id='S'+str(num),place='大厅',location_refs=['ROOM'],time_layer='PRESENT',
                source_paragraph_ids=refs,source_end_id=refs[-1],source_evidence_ids=[refs[0]],
                people=[person('C1','L1'),person('C2','L2')],prop_refs=[])


def plan(*scenes):
    assets=[]
    for n,name in enumerate(['埃尔','安娜'],1):
        assets.append(dict(asset_id='C'+str(n),asset_type='CHARACTER',name=name,definition={}))
        assets.append(dict(asset_id='L'+str(n),asset_type='LOOK',name=name+'日常装',
                           parent_asset_id='C'+str(n),definition=dict(look_slot='LOOK_A')))
    assets.append(dict(asset_id='SPECIAL',asset_type='LOOK',name='披风',parent_asset_id='C1',
                       definition={'look_slot':'SOURCE_SCENE'}))
    return dict(assets=assets,relationships={'episodes':{'EP001':dict(scenes=list(scenes),unresolved=[])}})


class Continuity(unittest.TestCase):
    def test_keep_owner_and_borrower_until_actual_change(self):
        src=sources(('scene','1-1 大厅 夜 内'),('action','埃尔顺势脱下黑色大衣，轻轻披在安娜肩上。'),
                    ('scene','1-2 大厅 夜 内'),('action','安娜把杯子递给埃尔。'),
                    ('scene','1-3 大厅 夜 内'),('action','安娜把大衣还给埃尔，埃尔穿回大衣。'))
        first,second,third=[scene(k+1,['P%06d'%(k*2+1),'P%06d'%(k*2+2)]) for k in range(3)]
        p=plan(first,second,third)
        cast.reconcile(p,src)
        self.assertIn('已脱下大衣',second['people'][0]['presence_rule'])
        self.assertIn('肩上披着大衣',second['people'][1]['presence_rule'])
        self.assertFalse(any(x['presence_rule'] for x in third['people']))
        self.assertFalse(cast.reconcile(p,src))

    def test_no_inferred_transfer_or_shared_return(self):
        names={'A':{'王明'},'B':{'张华'},'C':{'小李'},'D':{'小李'}}
        self.assertEqual(cast._layers(['王明没有脱下大衣。王明帮张华脱下外套。'],names),{})
        self.assertEqual(cast._layers(['王明脱下大衣披在小李肩上。'],names),{'A':('大衣','off')})
        row=person('A','L','随张华重新进入大厅。')
        self.assertFalse(cast._limit_return(row,'A',names,['两人被带出大厅。王明和张华重新进入。']))
        self.assertTrue(cast._limit_return(row,'A',names,['保安将两人带出大厅。张华重新进入大厅。']))
        self.assertIn('带出大厅',row['presence_rule'])
        self.assertNotIn('重新进入',row['presence_rule'])

    def test_continuous_default_does_not_change_to_future_event(self):
        for text,expected in [('埃尔继续看着安娜。','L1'),('次日，埃尔换上披风。','SPECIAL')]:
            src=sources(('scene','1-1 大厅 夜 内'),('action','埃尔回头。'),
                        ('scene','1-2 大厅 夜 内'),('action',text))
            a,b=scene(1,['P000001','P000002']),scene(2,['P000003','P000004'])
            b['people'][0]['look_refs']=['SPECIAL']
            cast.reconcile(plan(a,b),src)
            self.assertEqual(b['people'][0]['look_refs'],[expected])

    def test_look_repair_cannot_change_props_people_or_boundaries(self):
        base=scene(1,['P000001'])
        base['prop_refs']=['P_A']
        entry=dict(scenes=[base],unresolved=[])
        scope={'EP001':{'retained_entry':entry,'scenes':[base]}}
        choice=dict(kind='MISSING_LOOK',scene_id='S1',episode_id='EP001',outcome='reuse',target_ref='C1')
        limit_patch_fields(scope,{'episodes':[{'episode_id':'EP001','verified_gap_results':[choice]}]})
        item=relationships(['EP001'],scene_patch=scope)['properties']['relationships']['properties']['episodes']['properties']['EP001']['properties']['scenes']['items']
        self.assertEqual(item['properties']['prop_refs']['items']['enum'],['P_A'])
        dirty=copy.deepcopy(base)
        dirty.update(prop_refs=['P_B'],people=[person('C1','OTHER','改动作'),person('C3','L3')],place='别处')
        out=merge_scene_patch(plan(dirty),scope)['relationships']['episodes']['EP001']['scenes'][0]
        expected=copy.deepcopy(base);expected['people'][0]['look_refs']=['OTHER']
        self.assertEqual(out,expected)
        self.assertEqual(base['people'][0]['look_refs'],['L1'])
        dirty['source_end_id']='P000002'
        with self.assertRaises(ValueError):merge_scene_patch(plan(dirty),scope)

    def test_visual_action_not_remembered_speech(self):
        src=sources(('action','安娜没有说话，从口袋抽出一把雪茄剪。'),
                    ('action','埃尔伸手拉起安娜的手。'),('dialogue','埃尔（回想着往事）：你递给我雪茄剪的时候。'))
        a,b=scene(1,['P000001']),scene(2,['P000002','P000003'])
        b['prop_refs']=['X']
        p=plan(a,b);p['assets'].append(prop('X','雪茄剪','EP001:P000002','EP001:P000003'))
        self.assertEqual(props.hints(p['assets'],src,['X']),{'X':['EP001:P000001']})
        self.assertFalse(props.hints(p['assets'],src,[]))
        props.reconcile(p,src)
        self.assertEqual([a['prop_refs'],b['prop_refs']],[['X'],[]])
        self.assertEqual(props.reconcile(p,src),[])
        payload=dict(episode_id='EP001',asset_roster=p['assets'],
                     source_units=[dict(x,paragraph_id=x['id']) for x in src[0]['draft']['blocks']],
                     formal_scene_relationships={'episode':{'scenes':[b]}})
        self.assertEqual(scene_prop_repair.source_additions({'payload':payload},selected_ids={'X'}),[])
        scene_prop_repair.project_bound_assets(payload,{'X'})
        self.assertNotIn('X',{a['asset_id'] for a in payload['asset_roster']})

    def test_different_devices_and_shared_evidence(self):
        src=sources(('action','她举起手里那部手机。'))
        first=prop('A','录音手机','EP001:P000001')
        second=prop('B','监控手机','EP001:P000001')
        self.assertEqual(props.hints([first,second],src,['A','B']),{})
        self.assertEqual(props.hints([first,second],src,['A']),{'A':['EP001:P000001']})
        src[0]['draft']['blocks'][0]['text']='她举起录音手机。'
        self.assertEqual(props.hints([first,second],src,['A','B']),{'A':['EP001:P000001']})

    def test_wardrobe_projection_retains_original_evidence(self):
        src=sources(('scene','1-1 大厅 夜 内'),('action','她走向礼台。'),('blank',' '),
                    ('dialogue','张华：你好。'),('dialogue','张华：Did you change your dress?'),
                    ('dialogue','张华：Stop.'),('dialogue','张华：Last one.'))
        data=dict(confirmed_sources=src,lead_characters=[{'evidence':['EP001:P000006']}])
        out=_projection(data,{'C1':{'cues':{'EP001:P000007':{}}}})
        self.assertEqual(list(out[0]['paragraphs']),['P000001','P000002','P000005','P000006','P000007'])
        self.assertEqual(len(src[0]['draft']['blocks']),7)
