"""Production regressions. Only temporary data; no model or GPU access."""
import copy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from backend import native
from backend.daily_wardrobe_stages import defaults
from backend.dialogue_binding import legacy_photo_context, materialize, photo_redirects, render_segment, speaker_numbers
from backend.relationship_look_continuity import apply
from backend.scene_look_integrity import resolve_locked_looks
from backend.shot_identity import POLICY
from backend.store import Store
from backend.wardrobe_carryover import retain
from storyboard_v4_wire import _scene_scoped_speaker


def look(ref, owner='A', stage=None, start=None, **fields):
    if stage:
        fields['daily_story_stage'] = stage
    if start:
        fields['daily_phase_start_episode'] = start
    return dict(asset_type='LOOK', asset_id=ref, parent_asset_id=owner, definition=fields)


def person(ref, *looks, rule=''):
    return dict(person_ref=ref, presence_type='visible', presence_rule=rule, look_refs=list(looks))


class Continuity(unittest.TestCase):
    def setUp(self):
        self.catalog = [dict(asset_type='CHARACTER', asset_id=k, name=v)
                        for k,v in [('A','林晓'), ('B','苏倩')]]
        self.catalog.extend([look('early','A','EARLY','EP001'),look('middle','A','MIDDLE','EP010'),
                             look('late','A','LATE','EP020'),look('party','A',look_slot='SPECIAL_BANQUET'),
                             look('blue','B'),look('green','B')])

    def test_different_stage_starts_for_each_actor_and_no_special_as_default(self):
        self.catalog.extend([look('other','B','EARLY','EP003'),look('lateB','B','LATE','EP017'),
                             look('wedding','B','MIDDLE','EP015',look_slot='SPECIAL_WEDDING')])
        self.assertEqual(defaults(self.catalog, ['EP009','EP010','EP017','EP022']), {
            'EP009': {'A':'early','B':'other'},'EP010':{'A':'middle','B':'other'},
            'EP017': {'A':'middle','B':'lateB'},'EP022':{'A':'late','B':'lateB'}})

    def test_unknown_or_conflicting_stage_cannot_revive_old_boundary(self):
        a,b,c=self.catalog[2:5]
        b['definition'].update(daily_phase_start_episode=None,usage_rules={'start_event':'EP009:P000002'})
        self.assertEqual(defaults(self.catalog,['EP012','EP020']),{'EP020':{'A':'late'}})
        b['definition']['daily_phase_start_episode']='EP020'
        self.assertEqual(defaults(self.catalog,['EP021']),{})

    def test_sparse_legacy_usage_is_not_an_open_ended_phase(self):
        self.assertEqual(defaults([look('a','A','LATE',usage_rules={'episode_ids':['EP019','EP021']})],
                                  ['EP019','EP020','EP021','EP042']),
                         {'EP019':{'A':'a'},'EP021':{'A':'a'}})

    def run_event(self, text, heading='10-1 酒店 日 内（续）', previous='early', current='middle'):
        sources=[]; episodes={}
        for eid, header, action, a, b in [('EP009','9-1 酒店 日 内','林晓递出茶杯。','party' if previous=='party' else 'early','blue'),
                                           ('EP010',heading,text,current,'green')]:
            blocks=[dict(kind='scene',id='P1',text=header),dict(kind='action',id='P2',text=action)]
            sources.append(dict(episode_id=eid,draft=dict(blocks=blocks)))
            sc=dict(scene_id=eid+'_S1',location_refs=['H'],place='酒店',time_layer='PRESENT',
                    source_paragraph_ids=['P1','P2'], people=[person('A',a),person('B',b)])
            episodes[eid]={'scenes':[sc]}
        reasons=apply({'episodes':episodes},sources,self.catalog)
        return [p['look_refs'] for p in sc['people']],reasons

    def test_same_action_beats_episode_phase_even_if_someone_else_changes(self):
        refs,_=self.run_event('苏倩穿着破烂的吊带裙，林晓转过身。')
        self.assertEqual(refs,[['early'],['green']])

    def test_continuation_special_kept_but_new_day_uses_current_phase(self):
        self.assertEqual(self.run_event('林晓回头。',previous='party')[0][0],['party'])
        self.assertEqual(self.run_event('次日，林晓回头。','10-1 酒店 日 内','party','early')[0][0],['middle'])
        self.assertEqual(self.run_event('林晓回头。','10-1 酒店 日 内','early','party')[0][0],['party'])

    def test_removing_outer_layer_does_not_change_underlying_look(self):
        self.assertEqual(self.run_event('林晓脱下外套。')[0][0],['early'])
        self.assertEqual(self.run_event('林晓脱下外套又换上新裙子。')[0][0],['middle'])
        self.assertEqual(self.run_event('林晓变成了狼。')[0][0],['middle'])
        self.assertEqual(self.run_event('闪回，林晓进门。')[0][0],['middle'])

    def test_numbered_resume_only_exposes_the_known_outfit(self):
        e={'id':'EP001','text':'第1集\n1-1 日/内 酒店\n△林晓起身。\n1-2 日/内 酒店\n△承接1-1，林晓转头。'}
        blocks=native.scene_header_projection(native.structure(e['text'],None))['blocks']
        scenes=[]
        for block in blocks:
            if block['kind']=='scene':
                scenes.append(dict(scene_id=str(len(scenes)),source_paragraph_ids=[],time_layer='PRESENT',
                                   people=[person('A','middle' if scenes else 'early')],location_refs=['L']))
            if scenes:scenes[-1]['source_paragraph_ids'].append(block['id'])
        self.assertEqual(len(scenes),2)
        result=retain({'episodes':[e]},{'episodes':{'EP001':{'scenes':scenes}}},self.catalog)
        self.assertEqual(scenes[-1]['people'][0]['look_refs'],['early'])
        self.assertEqual(result[0]['original_look_refs'],['middle'])

    def test_old_camera_token_fixed_without_touching_dialogue(self):
        shot=dict(visible_characters=[{'binding_ref':'BIND_x'}],director_plan='BIND_x turns. BIND_xx stays.',
                  dialogue=[dict(text='BIND_x')],source_paragraph_ids=['P'])
        scene=dict(scene_id='S',people=[dict(person('A','early'),binding_refs=['BIND_y'])],source_paragraph_ids=['P'])
        payload=dict(shot_identity_policy=POLICY,formal_scene_relationships={'episode':{'scenes':[scene]}},
                     visual_binding_directory=[dict(binding_ref=k,person_ref='A',look_ref=l)
                                               for k,l in [('BIND_x','middle'),('BIND_y','early')]])
        changes=resolve_locked_looks({'segments':[{'shots':[shot]}]}, {'payload':payload})
        self.assertEqual(len(changes),1)
        self.assertEqual(shot['director_plan'],'BIND_y turns. BIND_xx stays.')
        self.assertEqual(shot['dialogue'][0]['text'],'BIND_x')


class SpeakerBinding(unittest.TestCase):
    def setUp(self):
        self.people={ref:dict(character_id=ref,names_and_aliases=['叶舟']) for ref in ('A','C')}
        self.turn=dict(source_paragraph_id='P',speaker='叶舟',voice_mode='spoken',turn_ref='T')
        self.scene=dict(scene_id='S',time_layer='PRESENT',source_paragraph_ids=['P'],
                        people=[person('A','ADULT'),person('C','CHILD',rule='仅在旧照片上与哥哥同框')],
                        catalog_review_bindings=[dict(asset_ids=['C'],resolution='visual_person',
                                                      source_name='叶舟',source_paragraph_ids=['P'])])
        self.context={'_speaker_scene_relationships':{'scenes':[self.scene]}}
        self.part=dict(turn_ref='T',part_start=0,part_end=3,delivery='off_screen')

    def test_same_named_photo_character_cannot_speak_live_line(self):
        who=_scene_scoped_speaker(self.context,self.turn,set(self.people),self.people)
        self.assertEqual(who,'A')
        turns={'T':dict(self.turn,speaker_ref=who)}
        fixes=photo_redirects([self.scene],turns)
        shot=dict(visible_characters=[{'binding_ref':'B'}],dialogue=[self.part])
        segment={'shots':[shot,dict(shot, visible_characters=[])]}
        copy_before=copy.deepcopy(segment)
        new=render_segment(segment,turns,{'B':{'person_ref':who}}, fixes)
        self.assertEqual([s['dialogue'][0]['delivery'] for s in new['shots']],['source','off_screen'])
        self.assertEqual(segment,copy_before)

    def test_explicit_recording_and_internal_voice_not_redirected(self):
        for mode in ('voice_over','internal','off_screen'):
            line=dict(self.turn,voice_mode=mode)
            self.assertEqual(_scene_scoped_speaker(self.context,line,set(self.people),self.people),'C')
        self.scene['catalog_review_bindings'][0]['resolution']='voice_only'
        self.assertEqual(_scene_scoped_speaker(self.context,self.turn,set(self.people),self.people),'C')

    def test_only_unchanged_picture_directions_eligible_for_legacy_fingerprint(self):
        active = dict(self.turn, speaker_ref='A', text='原台词')
        ctx = {'dialogue':[active], 'plan':{'shots':[{'dialogue':[self.part]}]}}
        for bad in ('Keep lips closed', 'An off-screen voice speaks', 'CHR_075 and C are narrating'):
            self.assertIsNone(legacy_photo_context(ctx,[self.scene],{'direction':bad}))
        old=legacy_photo_context(ctx,[self.scene],{'direction':'She looks to her off-camera brother.'})
        self.assertEqual(old['dialogue'][0],dict(active,speaker_ref='C'))
        self.assertEqual(ctx['dialogue'][0]['speaker_ref'],'A')
        self.assertEqual(ctx['plan'],old['plan'])

    def test_suffix_match_cannot_steal_exact_name(self):
        self.scene['catalog_review_bindings']=[]
        self.people['C']['names_and_aliases']=['乔安娜']
        self.people['A']['names_and_aliases']=['安娜']
        self.assertEqual(_scene_scoped_speaker(self.context,dict(self.turn,speaker='安娜'),{'A'},self.people),'A')
        self.people['C']['names_and_aliases']=['酒店保安']
        self.people['A']['names_and_aliases']=['保安']
        self.assertTrue(_scene_scoped_speaker(self.context,dict(self.turn,speaker='保安'),{'A'},self.people).startswith('SPK_'))

    def test_lock_overrides_stale_voice_and_owner_without_touching_words(self):
        part=dict(self.part,speaker_ref='B',speaker_choice='B',_resolved_speaker_ref='B',
                  voice_mode='spoken',voice_gender='female',voice_evidence_ref='B')
        turn=dict(self.turn,speaker_ref='A',voice_mode='internal',voice_gender='male')
        merged=materialize(turn,part,'说给你听',0,3)
        self.assertEqual((merged['text'],merged['speaker_ref'],merged['voice_mode'],merged['voice_gender']),
                         ('说给你','A','internal','male'))
        self.assertNotIn('_resolved_speaker_ref',merged)
        self.assertEqual(part['speaker_ref'],'B')

    def test_only_issued_recording_choice_is_allowed(self):
        turn=dict(self.turn,speaker_ref='A',ambiguous_visual=True,allowed_speaker_choices=['B'])
        for choice, who in [('C','A'),('B','B')]:
            line=materialize(turn,dict(self.part,speaker_choice=choice),'Hello',0,5)
            self.assertEqual(line['speaker_ref'],who)
        self.assertEqual(speaker_numbers([dict(speaker_ref='silent',delivery='visual_only'),
                                          dict(speaker_ref='B'),dict(speaker_ref='A'),dict(speaker_ref='B')]),
                         {'B':1,'A':2})


class ProjectionStartup(unittest.TestCase):
    def test_restart_only_fills_missing_rows(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as folder:
            store=Store(folder)
            db=sqlite3.connect(store.path)
            try:
                with db:
                    db.execute("insert into projects values('P',1,?)",(json.dumps({'name':'Test','episodes':[]}),))
                    for key in ('J1','J2'):
                        db.execute("insert into jobs(id,project_id,kind,status,document) values(?,'P','media_video','QUEUED',?)",
                                   (key,json.dumps(dict(id=key,request={'private':1},status='QUEUED'))))
                    db.execute("delete from job_search_projection where job_id='J1'")
                    db.execute("update job_search_projection set revision=11 where job_id='J2'")
                    db.execute("delete from project_cards where project_id='P'")
                    db.execute("delete from project_video_counts where project_id='P'")
                Store(folder)
                self.assertEqual(db.execute('select name from project_cards').fetchone()[0],'Test')
                self.assertEqual(db.execute('select count(*) from project_video_counts').fetchone()[0],1)
                data=db.execute('select job_id,public_document,revision from job_search_projection order by job_id').fetchall()
                self.assertEqual([r[0] for r in data],['J1','J2'])
                self.assertNotIn('request',json.loads(data[0][1]))
                self.assertEqual(data[1][2],11)
            finally:
                db.close()

