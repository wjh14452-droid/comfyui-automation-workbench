"""Same source facts must survive the first request, recovery, and revalidation."""
import copy
from types import SimpleNamespace
from unittest import TestCase

from backend import native
from backend.catalog_wardrobe import check_wardrobe, staged_bases, _event_people
from backend.catalog_task_contract import rerun_feedback
from backend.missing_look import _source_blocks, catalog_coverage_issues
from backend.planning_batches import catalog_request
from backend.relationship_identity_scope import preceding_speaker_facts, retain_preceding_turns
from backend.source_content import catalog_gaps, collective_speech


def source(n, text):
    return dict(episode_id='EP%03d'%n, locked_version='locked', draft=native.structure(text))


def actor(code, name, refs=(), **values):
    return dict(asset_id=code, asset_type='CHARACTER', name=name, evidence=list(refs),
                definition=dict(source_name=name, role_tier='ORDINARY',
                                usage_rules=dict(episode_ids=sorted({ref.split(':')[0] for ref in refs})), **values))


class ContinuityFixture:

    def setUp(self):
        self.prev=source(1,'1-1 医院走廊 夜 内\n医生：可以醒来。\n小雨：还有多久？')
        self.next=source(2,'2-1 医院走廊 夜 内\n小雨：请直说。\n医生：还不确定。')
        self.project=dict(planning_staging=dict(frozen=dict(source_versions={'EP001':'locked'})),
                          episodes=[{'id':'EP001'},{'id':'EP002'}])
        self.engine=SimpleNamespace(catalog_review_sources=lambda *args:[self.prev])
        self.catalog=[actor('DOC','医生',['EP001:P000002']),actor('X','小雨',['EP001:P000003'])]
        self.request={'payload':{'writable_existing_asset_ids':['DOC']}}
        self.ref='EP002:P000003'

    def apply(self, result):
        return retain_preceding_turns(self.engine,self.project,self.catalog,result,[self.next],self.request)

class SourceContinuityTests(ContinuityFixture,TestCase):
    def test_unique_profession_gets_same_verified_turn_at_save(self):
        x=copy.deepcopy(self.catalog)
        self.assertTrue(preceding_speaker_facts(self.engine,self.project,self.catalog,[self.next],['DOC']))
        self.assertEqual([a['source_ref'] for a in self.apply(x)],[self.ref])
        self.assertFalse([g for g in catalog_gaps(x,[self.next]) if g['code']=='UNLINKED_SOURCE_SPEAKER'])
        self.assertEqual(self.apply(x),[])
        self.assertEqual(x[0]['evidence'],['EP001:P000002',self.ref])
        self.assertNotIn(self.ref,self.catalog[0]['evidence'])

    def test_explicit_different_identity_or_missing_permission_wins(self):
        self.assertFalse(self.apply([*copy.deepcopy(self.catalog),actor('B','医生',[self.ref])]))
        self.assertFalse(self.apply([*copy.deepcopy(self.catalog),actor('B','医生',['EP002:P000002'])]))
        self.request['payload']['writable_existing_asset_ids']=[]
        self.assertFalse(self.apply(copy.deepcopy(self.catalog)))

    def test_no_carry_by_name_alone(self):
        for hint in ('另一位医生走来。','次日，医生走来。','换班。','新上任的医生接过病历。'):
            with self.subTest(hint=hint):
                self.next=source(2,'2-1 医院走廊 夜 内\n▲'+hint+'\n小雨：怎么了？\n医生：不确定。')
                self.assertFalse(self.apply(copy.deepcopy(self.catalog)))
        self.next=source(2,'2-1 医院走廊 夜 内\n医生：不确定。')
        self.assertFalse(self.apply(copy.deepcopy(self.catalog)))

    def test_reject_stale_or_changed_source(self):
        self.prev['locked_version']='earlier'
        self.assertFalse(self.apply(copy.deepcopy(self.catalog)))
        self.prev['locked_version']='locked'
        self.next=source(2,'2-1 住院大厅 日 内\n小雨：请直说。\n医生：准备。')
        self.assertFalse(self.apply(copy.deepcopy(self.catalog)))


class GroupCatalogTests(TestCase):
    def test_explicit_collective_in_preceding_action_excludes_individual(self):
        rows=[source(1,'1-1 礼堂 日 内\n▲三大评委（评委甲、评委丙、评委丁）走进会场。\n'
                     '▲三位资深专家齐声开口。\n三大评委：通过。\n评委甲：同意。')]
        self.assertEqual(collective_speech([],_source_blocks(rows)),{'EP001:P000004'})
        req=catalog_request(rows,[])
        self.assertEqual([g['source_name'] for g in req['payload']['source_asset_targets']
                          if g['code']=='UNLINKED_SOURCE_SPEAKER'],['评委甲'])
        self.assertEqual(req['payload']['collective_turns'][0]['source_ref'],'EP001:P000004')
        prior={'project_id':'P','kind':'plan_catalog','batch_episode_ids':['EP001'],'catalog_validation':
               {'issues':[dict(code='UNLINKED_SOURCE_SPEAKER',source_evidence_ids=['EP001:P000004','EP001:P000005'])]}}
        rerun_feedback(prior,'P',['EP001'],req['payload'])
        self.assertEqual(req['payload']['speaker_scope_review'],{'评委甲':['EP001:P000005']})

    def test_adjacent_action_not_an_unrelated_person(self):
        for label in ('保安','保安甲','三小姐','二头目','三大爷','三大首脑代表'):
            with self.subTest(label=label):
                src=source(1,'▲三名保安齐声开口。\n'+label+'：我来。')
                self.assertFalse(collective_speech([],_source_blocks([src])))
        for action in ('三名评委看向她。','三位专家没有齐声开口。','两名专家齐声开口。','三人齐声开口。\n1-2 门口 夜 外'):
            src=source(1,'▲'+action+'\n三大评委：同意。')
            self.assertFalse(collective_speech([],_source_blocks([src])),action)

    def test_crowd_reference_is_not_individual_wardrobe(self):
        rows=[source(1,'1-1 宴会厅 日 内\n▲身穿礼服的宾客在长桌两边站定。')]
        for title in ('婚礼宾客礼服','黑色正式礼服','庆功宴宾客服装'):
            refs=['EP001:P000002']
            c=actor('G','宾客',refs,crowd_reference=True,visual_reference_required=True)
            l=dict(asset_id='G1',asset_type='LOOK',parent_asset_id='G',name=title,evidence=refs,
                   definition=dict(crowd_reference=True,look_slot='LOOK_A',wardrobe_base=title,
                                   usage_rules={'episode_ids':['EP001']}))
            kept,audit=staged_bases([c,l],set(),rows)
            self.assertEqual(kept,[c,l])
            self.assertEqual(catalog_coverage_issues(kept,rows,look_only=True),[])
            self.assertFalse(check_wardrobe([],kept,rows,base_only=True))
            self.assertFalse(_event_people(kept,[]))
            self.assertTrue(catalog_coverage_issues([c],rows,look_only=True))
            c['definition'].pop('crowd_reference')
            l['definition'].pop('crowd_reference')
            self.assertEqual(staged_bases([c,l],set(),rows)[0],[c])


class AlternateReadingsTests(ContinuityFixture,TestCase):
    def test_personnel_change_in_cast_or_action_is_not_a_continuation(self):
        for s in ('人物：新来的医生、小雨','▲前一位医生离开，第二位医生上前。','▲另一个年轻医生走来。','▲接班的医生到岗。'):
            with self.subTest(s=s):
                self.next=source(2,'2-1 医院走廊 夜 内\n'+s+'\n小雨：请直说。\n医生：还不确定。')
                self.assertFalse(self.apply(copy.deepcopy(self.catalog)))

    def test_strictly_later_competitor_same_episode(self):
        self.next=source(2,'2-1 医院走廊 夜 内\n小雨：请直说。\n医生：还不确定。\n'
                           '2-2 诊室 日 内\n▲另一位医生在诊室接诊。\n医生：笑一下。')
        second='EP002:P000006'
        req=catalog_request([self.next],self.catalog,preceding_source=self.prev)
        unresolved=[t for t in req['payload']['source_asset_targets'] if t['code']=='UNLINKED_SOURCE_SPEAKER' and t['source_name']=='医生']
        self.assertEqual([t['source_evidence_ids'] for t in unresolved],[[second]])
        x=[*copy.deepcopy(self.catalog),actor('B','医生',[second])]
        self.assertEqual([a['source_ref'] for a in self.apply(x)],[self.ref])
        self.assertFalse([i for i in catalog_gaps(x,[self.next]) if i['code']=='UNLINKED_SOURCE_SPEAKER'])
        self.assertEqual(x[-1]['evidence'],[second])

    def test_conflict_does_not_hide_required_confirmation_on_rerun(self):
        req=catalog_request([self.next],self.catalog,preceding_source=self.prev)
        self.assertIn(self.ref,[r['source_ref'] for r in req['payload']['continuing_speakers']])
        prior=dict(kind='plan_catalog',batch_episode_ids=['EP002'],project_id='P',
                   catalog_validation={'issues':[dict(code='UNLINKED_SOURCE_SPEAKER',source_evidence_ids=[self.ref])]})
        rerun_feedback(prior,'P',['EP002'],req['payload'])
        self.assertEqual(req['payload']['speaker_scope_review'],{'医生':[self.ref]})
        self.assertEqual([r['source_name'] for r in req['payload'].get('continuing_speakers',())],['小雨'])

class UnisonBoundariesTests(TestCase):
    def test_unison_blocked_or_one_representative(self):
        for action,label in [('三名评委齐声开口。',label) for label in ('三大评委之首','三大评委（单独）','三大评委（未齐声）','三名评委代表','三位评委之一')]+[
                ('三名评委原本打算齐声开口，却被制止。','三大评委'),
                ('三名评委齐声开口，随后由一名代表回答。','三大评委'),
                ('三名记者齐声开口。','三大评委')]:
            with self.subTest(label=label,action=action):
                rows=[source(1,'▲'+action+'\n'+label+'：我来。')]
                self.assertFalse(collective_speech([],_source_blocks(rows)))
                self.assertTrue(catalog_gaps([],rows))

    def test_frozen_crowd_base_does_not_trigger_duplicate_next_batch(self):
        records=[source(1,'1-1 婚宴 日 内\n▲一群宾客抵达。')]
        c=actor('G','宾客',['EP001:P000002'],crowd_reference=True,visual_reference_required=True)
        def look(aid,title):
            return dict(asset_id=aid,asset_type='LOOK',parent_asset_id='G',name=title,evidence=['EP001:P000002'],
                        definition=dict(look_slot='LOOK_A',crowd_reference=True,wardrobe_base=title,
                                        usage_rules={'episode_ids':['EP001']}))
        existing=look('A','婚礼宾客礼服')
        rows,_=staged_bases([c,existing,look('B','银灰大衣')],{'G','A'},records)
        self.assertEqual([r['asset_id'] for r in rows],['G','A'])
        self.assertEqual(existing['name'],'婚礼宾客礼服')

    def test_chorus_needs_unique_visible_members_and_spoken_delivery(self):
        from backend.storyboard_expansion import _visible_chorus
        from backend.video_six_fields import compile_fields,render_fields,compile_manual_prompt
        group={'T':['A','C','D']}
        bindings=[dict(binding_ref='BIND_'+k,person_ref=k,look_ref='LOOK_'+k) for k in 'ACDL']
        visible=[{'binding_ref':b['binding_ref']} for b in bindings]
        line=dict(turn_ref='T',speaker_ref='SPK_group',voice_mode='spoken',text='All together.',start=1,end=4,delivery='source',addressee_ref='L')
        shot=dict(start=0,end=5,director_plan='BIND_A, BIND_C and BIND_D face BIND_L.',scene_ref='LOC',
                  dialogue=[dict(turn_ref='T',delivery='source',addressee_ref='L')],visible_characters=visible)
        def assigned(shots):
            return _visible_chorus({'plan':{'shots':shots},'bindings':bindings},group)
        self.assertEqual(assigned([shot]),group)
        for blocked in (dict(shot,visible_characters=visible[1:]),dict(shot,visible_characters=visible+visible[:1]),
                        dict(shot,dialogue=[dict(turn_ref='T',delivery='off_screen')]),
                        dict(shot,dialogue=[dict(turn_ref='T',delivery='source',addressee_ref='D')])):
            self.assertEqual(assigned([shot,blocked]),{})
        wire={'segment':{'shots':[shot,dict(shot,start=5,end=10,dialogue=[])],
                         'video_prompt_fields':{'performance':{'visible_chorus':assigned([shot])}}},
              'dialogue':[line],'visual_binding_directory':bindings,
              'person_directory':[dict(person_ref=k,name='Person '+k) for k in 'ACDL'],
              'dialogue_voice_directory':[dict(turn_ref='T',speaker_ref='SPK_group',stage_id='adult')],
              'image_directory':[dict(asset_id=b['look_ref'],asset_type='LOOK',tag=f'<Picture {i+1}>',
                                      matching_binding_refs=[b['binding_ref']]) for i,b in enumerate(bindings)]+[
                                      dict(asset_id='LOC',asset_type='LOCATION',tag='<Picture 5>')]}
        spoken={}
        fields=compile_fields(wire,spoken)
        prompt=render_fields(fields)
        for text in (prompt,compile_manual_prompt(prompt,wire,fields,spoken)):
            self.assertEqual(text.count(line['text']),1)
            self.assertIn('<Subject 1> and <Subject 2> and <Subject 3> (S1) speak in unison',text)
            self.assertIn('<Subject 4> react with lips closed',text)
