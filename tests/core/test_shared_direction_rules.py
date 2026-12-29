"""Identical facts across shot preparation, speaker resolution and receipt normalization."""
import unittest
from backend import native, storyboard_reply_shape as shape, source_content, scene_timeline
import test_storyboard_receipt_isolation as isolation
from test_scene_timeline import forms
import storyboard_v4_wire as wire


class DirectionRules(unittest.TestCase):
    def parts(self, one, two, *, mode='spoken', end=8, plan='', anchor='P1'):
        turn=dict(turn_ref='T',speaker_ref='A',text='Stay now',char_length=8,source_paragraph_id='P1',voice_mode=mode)
        roles=[dict(person_ref=k,name=name) for k,name in zip('ABC',('June','Henry','Erin'))]
        scene=dict(scene_id='LOC',source_paragraph_ids=['P1'],people=roles)
        payload=dict(required_dialogue=[turn],person_roster=roles,formal_scene_relationships=dict(episode=dict(scenes=[scene])))
        lines=[dict(turn_ref='T',delivery='source',part_start=0,part_end=5,addressee_ref=one),
               dict(turn_ref='T',delivery='source',part_start=5,part_end=end,addressee_ref=two)]
        shots=[dict(dialogue=[line],director_plan=plan,source_paragraph_ids=[pid]) for line,pid in zip(lines,('P1',anchor))]
        obj={'segments':[dict(shots=shots)]}
        changes=source_content.bind_listeners(obj,payload)
        return [line['addressee_ref'] for line in lines],changes

    def test_complete_continuous_recipient_in_either_direction(self):
        for left,right in [('B',None),(None,'B')]:
            refs,changes=self.parts(left,right)
            self.assertEqual(refs,['B','B'])
            self.assertEqual(changes[0]['reason'],'continuous_utterance')

    def test_distinct_unknown_or_incomplete_addresses_remain_for_repair(self):
        for left,right,extra in [('B','C',{}),(None,None,{}),(None,'Z',{}),(None,'B',dict(mode='os')),
                                 (None,'B',dict(plan='转向另一个人')),(None,'B',dict(end=7)),(None,'B',dict(anchor='P2'))]:
            self.assertEqual(self.parts(left,right,**extra)[0],[left,right])

    def test_timeline_scopes_resolve_the_same_voice_even_without_review_rows(self):
        episode=scene_timeline.resolve(forms())['EP001']
        people={k:dict(character_id=k,names_and_aliases=['白芷']) for k in ('person','other')}
        for reviewed in (True,False):
            if not reviewed:
                for row in episode['scenes']:row.pop('catalog_review_bindings',None)
            for n,expected in [(3,'person'),(4,'other'),(7,'other'),(8,'person'),(9,'person')]:
                line=dict(source_paragraph_id='P%06d'%n,speaker='白芷')
                self.assertEqual(wire._scene_scoped_speaker(dict(_speaker_scene_relationships=episode),line,list(people),people),expected)

    def test_empty_prop_state_only_for_an_issued_scope_whose_props_are_empty(self):
        for ref,empty in [('S/L',True),('R/N',False),('unknown',False)]:
            req,obj,state,_=isolation.BoardReceiptIsolation()._local_prop()
            payload=req['payload']
            payload.update(locked_scene_cast_ids=['S','R'],asset_roster=[dict(asset_id='X',asset_type='PROP')],
                           source_units=[dict(paragraph_id='P1'),dict(paragraph_id='P2')])
            rows=payload['formal_scene_relationships']['episode']['scenes']
            rows[0].update(source_paragraph_ids=['P1'])
            rows.append(dict(scene_id='R',location_refs=['N'],prop_refs=['X'],source_paragraph_ids=['P2']))
            seg=obj['segments'][0]['segment']
            for shot in [seg['first_shot'],*seg['following_shots']]:
                shot['shot_references'].update(scope_ref=ref,source_paragraph_ids=['P1' if ref=='S/L' else 'P2'])
            self.assertEqual('empty_prop_states' in shape.normalize(obj,req),empty,ref)
            self.assertEqual('prop_states' in state,empty)
            self.assertFalse(shape.normalize(obj,req))

    def test_project_frame_matches_director_timed_wire_and_prompts(self):
        from types import SimpleNamespace
        from pathlib import Path
        import tempfile
        from unittest.mock import patch
        from backend.auto_workflow import AutoWorkflow
        from backend.worker import Worker
        from backend.engine import Engine
        from test_timed_text_contract import TimedTransport,production_draft
        for target,opposite in [('9:16','16:9'),('16:9','9:16')]:
            wire=TimedTransport()
            provider=SimpleNamespace(profile=wire.profile,dispatch=wire.dispatch)
            with self.subTest(aspect=target),tempfile.TemporaryDirectory(dir='tests/work') as tmp, \
                    patch('backend.video_format.NEW_PROJECT_ASPECT',target), \
                    patch('socket.socket.connect',side_effect=AssertionError('network disabled')):
                engine=Engine(Path(tmp),provider=provider,seed=False)
                pid=engine.create(dict(name='不同画幅',source_kind='production_draft',source_text=production_draft(),
                                       start_text_analysis=True))['id']
                with Worker(engine,provider=provider) as w:
                    for _ in range(46):
                        w.run_once()
                        flow=AutoWorkflow(engine).for_project(pid)
                        if flow['status']!='ACTIVE':break
                self.assertEqual(flow['status'],'COMPLETED',flow.get('error'))
                self.assertFalse(wire.errors)
                issued=[]
                for name,request,system,payload,schema in wire.records:
                    if name not in ('timed_script_v2','locked_video_prompts_by_id'):continue
                    issued.append(name)
                    self.assertIn(target,request['system'])
                    self.assertIn(target,system)
                    self.assertNotIn(opposite,system)
                    if name=='locked_video_prompts_by_id':
                        self.assertNotIn('Return exactly ',system)
                        self.assertNotIn('Each segment contains segment_id',system)
                    else:
                        self.assertIn('竖屏' if target=='9:16' else '横屏',system)
                self.assertEqual(len(issued),6)
