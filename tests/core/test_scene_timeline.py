"""Source, casting, image, timing and publication must agree about the same event."""
import copy
import unittest
from unittest.mock import patch

from backend import native,scene_timeline as timeline,scene_continuity,scene_look_integrity
from backend import storyboard_input_projection as projection,storyboard_scene_scope as scopes
from backend import timed_script,shot_identity
from production_source_projection import VISUAL_ROLES_POLICY


def actor(ref,name='白芷',**definition):
    return dict(asset_type='CHARACTER',asset_id=ref,name=name,definition={'source_name':name,**definition})


def look(ref,owner,name,slot='LOOK_A'):
    return dict(asset_type='LOOK',asset_id=ref,name=name,parent_asset_id=owner,definition={'look_slot':slot})


def member(who,ref,rule='',where='hall',presence='visible'):
    return dict(person_ref=who,presence_type=presence,location_refs=[where],look_refs=[ref] if ref else [],presence_rule=rule)


def row(sid,ids,*people,loc='hall',time='PRESENT',back=None):
    pids=[f'P{i:06}' for i in ids]
    return dict(scene_id=sid,place=loc,time_layer=time,return_to=back,location_refs=[loc],prop_refs=[],
                source_paragraph_ids=pids,source_evidence_ids=pids[:1],source_end_id=pids[-1],people=list(people))


def project(lines,scenes,assets):
    locations=[dict(asset_type='LOCATION',asset_id='hall',name='大厅',definition={}),
               dict(asset_type='LOCATION',asset_id='memory',name='闪回背景',definition={})]
    episode={'id':'EP001','text':'\n'.join(lines)+'\n'}
    return dict(episodes=[episode],source_projection_policy=VISUAL_ROLES_POLICY,assets=[*assets,*locations],
                relationships={'episodes':{'EP001':dict(scenes=scenes,unresolved=[])}})


def request(p):
    catalog={a['asset_id']:a for a in p['assets']}
    table=native.bound_table(p)
    rows=table['episodes']['EP001']['scenes']
    bindings=[dict(binding_ref='BIND_'+a['asset_id'],person_ref=a['parent_asset_id'],character_id=a['parent_asset_id'],
                   look_ref=a['asset_id']) for a in p['assets'] if a['asset_type']=='LOOK']
    payload=dict(formal_scene_relationships={'episode':table['episodes']['EP001']},locked_scene_cast_ids=[r['scene_id'] for r in rows],
                 shot_identity_policy=shot_identity.POLICY,visual_binding_directory=bindings,
                 source_units=[dict(kind='action',paragraph_id=k) for s in rows for k in s['source_paragraph_ids']],
                 asset_roster=list(catalog.values()),required_dialogue=[])
    projection.attach_scene_reference_plan(payload,p,'EP001')
    return {'payload':payload,scopes.KEY:scopes.CONTRACT}


def disguise(reveal='白芷露出真容。',early='白芷乔装成管家走进大厅。'):
    return project(['第1集','1-1 大厅 日 内','▲'+early,'▲白芷的指尖变色。','▲'+reveal,'▲白芷站稳。'],
               [row('S1',range(1,7),member('hero','mask'))],
               [actor('hero'),look('mask','hero','假扮管家','SOURCE_SCENE'),look('base','hero','普通服装')])


def forms(target='纸鹤',shift='白芷化为纸鹤。',same=True):
    human=member('person','normal')
    memory=member('person','normal',where='memory')
    bird=member('other','shape','P000004 变身开始，P000008 回归。')
    change=row('S2',[3,4],human)
    after=row('S5',[7,8,9],member('person','normal','P000008 恢复。'),back='S3')
    after['catalog_review_bindings']=[dict(source_name='白芷',resolution='visual_person',asset_ids=['person'],
                                           source_paragraph_ids=['P000007','P000009'])]
    return project(['第1集','1-1 大厅 日 内','▲白芷抬起头。','▲'+shift,'▲白芷展翅。','▲回忆里，白芷抬手。',
                    '▲白芷落下来。','▲白芷变回人形。','▲白芷站稳。'],
                   [row('S1',[1,2],member('person','normal')),change,row('S3',[5],bird),
                    row('S4',[6],memory,loc='memory',time='FLASHBACK'),after],
                   [actor('person',form_identity='role-A',visual_form='adult'),
                    actor('other',name='白芷（'+target+'形态）',source_name='白芷',form_identity='role-A' if same else 'role-B',visual_form=target),
                    look('normal','person','普通'),look('shape','other','形态图')])


class Timeline(unittest.TestCase):
    def test_disguise_and_return_use_the_same_issued_scope_in_all_readers(self):
        p=disguise()
        original=copy.deepcopy(p)
        changes=[]
        episodes=timeline.resolve(p,changes=changes)
        self.assertEqual(len(changes),1)
        m=episodes['EP001']['scenes'][0]['people'][0]
        self.assertEqual(m['look_refs'],['mask','base'])
        self.assertIn('换装界点[P000005]',m['presence_rule'])
        self.assertEqual(timeline.resolve(p,episodes),episodes)
        self.assertEqual(projection.scene_reference_index(p)['episodes']['EP001']['scenes'][0]['people'][0]['look_refs'],m['look_refs'])
        req=request(p)
        window=scopes.scopes(req)[0]['look_paragraphs']
        self.assertEqual(window['BIND_base'],['P000005','P000006'])
        self.assertIn('P000004',window['BIND_mask'])
        self.assertEqual(p,original)
        shot=dict(scene_ref='hall',source_paragraph_ids=['P000004'],director_plan='BIND_base 抬起手。',
                  visible_characters=[{'binding_ref':'BIND_base'}],dialogue=[])
        result={'segments':[{'shots':[shot]}]}
        changed=scene_look_integrity.resolve_locked_looks(result,req)
        self.assertEqual(changed[0]['after'],'BIND_mask')
        self.assertFalse(scene_look_integrity.issues(result,req))
        shot['source_paragraph_ids']=['P000004','P000005']
        self.assertTrue(scene_look_integrity.issues(result,req)[0]['crossed_look_boundary'])
        with patch.object(timed_script,'issued_menu',return_value=({},None)):
            candidates=list(timed_script._options(req,[('P000004','S1',None,10,20),('P000005','S1',None,10,20)]))
        self.assertTrue(candidates)
        self.assertTrue(all(len(shot.paragraphs)==1 for _,shot in candidates))

    def test_intention_quotes_lookalike_and_partial_changes_do_not_change_a_person(self):
        for change in ('白芷还没有露出真容。','白芷的眼睛恢复颜色。','旁人说“白芷露出真容”。','顾禾露出真容。','白芷试图解除伪装。'):
            p=disguise(change)
            self.assertIs(timeline.resolve(p),p['relationships']['episodes'],change)
        p=disguise(early='白芷从门外走进大厅。')
        self.assertEqual(timeline.resolve(p),p['relationships']['episodes'])
        p=disguise()
        p['assets'][2]['parent_asset_id']='different'
        self.assertEqual(timeline.resolve(p),p['relationships']['episodes'])

    def test_separate_forms_share_one_actor_but_never_coexist(self):
        for target in ('纸鹤','机器人','银狐'):
            with self.subTest(target=target):
                p=forms(target,shift='白芷变成'+target+'。')
                relations=timeline.resolve(p)
                scenes=relations['EP001']['scenes']
                self.assertEqual(set(x['person_ref'] for x in scenes[1]['people']),{'person','other'})
                self.assertEqual(len(scenes[3]['people']),1)
                self.assertEqual([r['asset_ids'] for r in scenes[4]['catalog_review_bindings']],[['other'],['person']])
                self.assertEqual(timeline.resolve(p,relations),relations)
                req=request(p)
                windows=scene_continuity.boundaries(req['payload'])
                self.assertIsNone(windows['S5','person']['P000007'])
                self.assertEqual(windows['S5','person']['P000008'],'normal')
                self.assertEqual(windows['S5','other']['P000007'],'shape')
                self.assertIsNone(windows['S5','other']['P000008'])
                shot=dict(scene_ref='hall',source_paragraph_ids=['P000007'],
                          visible_characters=[{'binding_ref':'BIND_normal'}],dialogue=[])
                result={'segments':[{'shots':[shot]}]}
                self.assertTrue(scene_look_integrity.issues(result,req)[0]['outside_form_window'])
                self.assertFalse(scene_look_integrity.resolve_locked_looks(result,req))

    def test_no_unrelated_or_inferred_form(self):
        for shift in ('白芷尚未变成纸鹤。','白芷看着顾禾化为纸鹤。','白芷化为纸鹤的翅膀。','白芷计划好了。'):
            p=forms(shift=shift)
            self.assertEqual(len(timeline.resolve(p)['EP001']['scenes'][1]['people']),1,shift)
        p=forms(same=False)
        self.assertEqual(timeline.resolve(p),p['relationships']['episodes'])
        p=forms()
        p['relationships']['episodes']['EP001']['scenes'][2]['people'][0]['presence_type']='offscreen'
        self.assertEqual(timeline.resolve(p),p['relationships']['episodes'])

    def test_location_requires_unique_anchor_and_cast_agreement(self):
        s=row('S1',[1,2],member('hero','base',where='memory'),loc='memory',time='FLASHBACK')
        s['location_refs'].append('hall')
        s['location_evidence']=[dict(location_ref='memory',source_evidence_ids=['P000002'])]
        p=project(['第1集','▲回忆里，白芷低头。'],[s],[actor('hero'),look('base','hero','普通')])
        self.assertEqual(timeline.resolve(p)['EP001']['scenes'][0]['location_refs'],['memory'])
        self.assertEqual(s['location_refs'],['memory','hall'])
        s['location_evidence'].append(dict(location_ref='hall',source_evidence_ids=['P000001']))
        self.assertIs(timeline.resolve(p),p['relationships']['episodes'])

    def test_locked_legacy_scope_is_retained(self):
        p=disguise()
        p['storyboards']={'EP001':{'summary':{'segments':1}}}
        self.assertIs(timeline.resolve(p),p['relationships']['episodes'])

    def test_change_verbs_descriptions_and_partial_subjects(self):
        for shift in ('白芷变为纸鹤。','白芷化成了一只巨大的纸鹤。','白芷闭上眼睛，化为纸鹤，展开翅膀。'):
            self.assertTrue(timeline.resolve(forms(shift=shift))['EP001']['scenes'][1].get('source_form_windows'),shift)
        for shift in ('白芷的手指化为纸鹤。','白芷变为纸鹤？','白芷望着“白芷化成纸鹤”的字样。'):
            self.assertFalse(timeline.resolve(forms(shift=shift))['EP001']['scenes'][1].get('source_form_windows'),shift)

class ReturnWindowContract(unittest.TestCase):
    def build(self,change='白芷化形，冲了上去。',rule='P000007化为纸鹤，P000009恢复人形。'):
        p=forms()
        p['episodes'][0]['text']='\n'.join([
            '第1集','1-1 大厅 日 内','▲白芷望向门口。','▲闪回。',
            '▲她想起过去。','▲闪回结束。','▲'+change,'▲纸鹤飞起。',
            '▲白芷变回人形。','▲白芷推开门。'])+'\n'
        p['relationships']['episodes']['EP001']['scenes']=[
            row('ORIGIN',[1,2,3],member('person','normal'),member('other','shape',rule)),
            row('MEM',[4,5,6],member('person','normal',where='memory'),time='FLASHBACK',loc='memory'),
            row('RETURN',[7,8,9,10],member('person','normal','P000009恢复人形。'),back='ORIGIN')]
        return p

    def test_momentary_form_ends_within_return_and_is_idempotent(self):
        p=self.build()
        p['relationships']['episodes']['EP001']['scenes'][1]['source_paragraph_ids'].pop()
        p['relationships']['episodes']['EP001']['scenes'][2]['source_paragraph_ids'].insert(0,'P000006')
        original=copy.deepcopy(p)
        ret=timeline.resolve(p)
        scenes=ret['EP001']['scenes']
        win={r['person_ref']:r['source_paragraph_ids'] for r in scenes[2]['source_form_windows']}
        self.assertEqual(win,{'person':['P000006','P000009','P000010'],'other':['P000007','P000008']})
        self.assertEqual(scenes[:2],original['relationships']['episodes']['EP001']['scenes'][:2])
        self.assertEqual(timeline.resolve(p,ret),ret)
        self.assertEqual(p,original)

    def test_requires_real_action_same_location_and_indexed_evidence(self):
        for change,rule in [('白芷还没化形。',None),('白芷让青衣化形。',None),
                            ('白芷望着“白芷化形”的字样。',None),
                            ('白芷的手指化形。',None),('白芷化形？',None),
                            ('白芷化形。','P000008化为纸鹤。'),('白芷化形。','P000007变化。'),
                            ('白芷化形。','P000007化为飞龙。')]:
            p=self.build(change,rule) if rule else self.build(change)
            result=timeline.resolve(p)['EP001']['scenes'][2]
            self.assertNotIn('source_form_windows',result,(change,rule))
        for mismatch in ('place','actor','owner','hidden','offscreen','return'):
            p=self.build();sc=p['relationships']['episodes']['EP001']['scenes']
            if mismatch=='place':sc[0]['location_refs']=['other']
            if mismatch=='actor':p['assets'][1]['definition']['form_identity']='separate'
            if mismatch=='owner':p['assets'][3]['parent_asset_id']='unrelated'
            if mismatch=='hidden':sc[0]['people'][1]['presence_type']='mentioned'
            if mismatch=='offscreen':sc[-1]['people'].append(member('other','shape',presence='offscreen'))
            if mismatch=='return':sc[-1]['return_to']='INACCESSIBLE'
            self.assertNotIn('source_form_windows',timeline.resolve(p)['EP001']['scenes'][2],mismatch)

    def test_frozen_board_reuses_same_proof_and_keeps_old_payload(self):
        p=self.build()
        p['storyboards']={'EP001':{'summary':{'segments':1}}}
        self.assertIs(timeline.resolve(p),p['relationships']['episodes'])
        from backend.shot_form_contract import transitions
        actions=p['episodes'][0]['text'].splitlines()
        base=dict(formal_scene_relationships={'episode':p['relationships']['episodes']['EP001']},
            locked_scene_cast_ids=['ORIGIN','MEM','RETURN'],asset_roster=p['assets'],
            source_units=[dict(kind='action',paragraph_id=f'P{i:06}',text=t)for i,t in enumerate(actions,1)],
            visual_binding_directory=[dict(binding_ref='BIND_'+r,person_ref=r,look_ref=look)
                                      for r,look in [('person','normal'),('other','shape')]])
        original=copy.deepcopy(base)
        copy_payload=dict(base)
        timeline.legacy_return_scopes(copy_payload,p,'EP001')
        self.assertEqual(base,original)
        self.assertEqual(transitions(copy_payload),{('RETURN','P000009','other'):'person'})
        def ok(pid,binding):
            shot=dict(scene_ref='hall',source_paragraph_ids=[pid],dialogue=[],
                      visible_characters=[dict(binding_ref='BIND_'+binding)])
            return not scene_look_integrity.issues({'segments':[{'shots':[shot]}]},{'payload':copy_payload})
        self.assertTrue(ok('P000007','other'))
        self.assertFalse(ok('P000008','person'))
        self.assertTrue(ok('P000009','person'))
        self.assertFalse(ok('P000010','other'))
        self.assertFalse(ok('P000005','other'))
        for key in ('noimage','duplicate','hidden','uncertain','speech'):
            payload=copy.deepcopy(base)
            if key=='noimage':payload['visual_binding_directory'].pop()
            if key=='duplicate':payload['visual_binding_directory'].append(dict(payload['visual_binding_directory'][-1],binding_ref='other_picture'))
            if key=='hidden':payload['nonvisual_scene_people']=[dict(scene_id='RETURN',people=[member('other','shape',presence='offscreen')])]
            if key=='uncertain':payload['source_units'][6]['uncertain']=True
            if key=='speech':payload['source_units'][6]['kind']='dialogue'
            timeline.legacy_return_scopes(payload,p,'EP001')
            self.assertEqual(payload['formal_scene_relationships'],base['formal_scene_relationships'],key)

