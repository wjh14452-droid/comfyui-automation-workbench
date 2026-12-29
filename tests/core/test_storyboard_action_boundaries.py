import copy
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from backend import (director_brief, director_blocking, source_content, storyboard_coverage,
                     storyboard_transitions as edges, storyboard_retry, text_atomic)


def shot(ids, plan='', loc='L', **kw):
    return dict(source_paragraph_ids=ids, director_plan=plan, scene_ref=loc, **kw)


def board(*shots):
    return dict(segments=[dict(segment=dict(shots=[s])) for s in shots])


class Boundaries(unittest.TestCase):
    def setUp(self):
        self.payload=dict(source_units=[
            dict(paragraph_id=f'P{i}',kind='action',text=s) for i,s in enumerate(
                ['▲闪回开始。','他回头。','▲闪回结束。','闪回结束，她开门。'])])
        self.req=dict(payload=self.payload,source_action_coverage=storyboard_coverage.MARKER,system='')

    def test_compile_without_rewriting_input_or_hiding_missing_content(self):
        orig=self.payload['source_units']
        obj=board(shot(['P1']),shot(['P1']),shot(['P3']))
        self.assertFalse(storyboard_coverage.missing_actions(obj,self.req))
        source_content.prepare_actions(self.req)
        self.assertEqual(set(self.payload['required_action_clauses']),{'P1','P3'})
        self.assertIn(edges.RULE,director_brief.render(self.payload))
        for _ in range(2):edges.link(obj,self.payload,apply=True)
        self.assertEqual([s['segment']['shots'][0]['source_paragraph_ids'] for s in obj['segments']],
                         [['P0','P1'],['P1','P2'],['P3']])
        self.assertIn('P1',storyboard_coverage.missing_actions(board(shot(['P0','P2','P3'])),self.req))
        self.assertIn('P3',storyboard_coverage.missing_actions(board(shot(['P1'])),self.req))
        self.assertEqual(orig[0]['kind'],'action')

    def test_archived_transition_tags_stay_out_of_performance(self):
        obj=board(shot(['P1'],'[ACTION P0.1]他回头。[ACTION P2.1]'),shot(['P3']))
        edges.link(obj,edges.classify(self.payload),apply=True)
        self.assertEqual(obj['segments'][0]['segment']['shots'][0]['director_plan'],'他回头。')
        self.assertTrue(source_content.action_issues(board(shot(['P1'],'[ACTION P1.1]他回头。')),{}))

    def test_motion_finishes_then_speech_starts(self):
        p=dict(required_action_clauses={'P1':['他看了她一眼，扭头冲来人吼。']})
        obj=board(shot(['P1'],'[ACTION P1.1]看了她一眼，转头到位。'),
                  shot(['P1'],'[ACTION P1.2]从刚转头的姿态接起，把这句话说完。',dialogue=[{'turn_ref':'T'}]))
        assigned={}
        self.assertFalse(source_content.action_issues(obj,p,assignment=assigned))
        self.assertEqual(assigned,{'1':{'1':['他看了她一眼，扭头']},'2':{'1':['冲来人吼。']}})

    def test_only_matched_standalone_boundaries(self):
        for text in ['闪回开始，母亲进屋。','“闪回开始。”','闪回结束。']:
            self.payload['source_units'][0]['text']=text
            self.assertIs(edges.classify(self.payload),self.payload)
        self.payload['source_units'][0].update(text='闪回开始',kind='dialogue')
        self.assertIs(edges.classify(self.payload),self.payload)

    def test_end_tracks_final_spoken_fragment_not_present(self):
        self.payload['source_units'][1]['kind']='dialogue'
        self.payload.update(required_dialogue=[dict(turn_ref='T',source_paragraph_id='P1')])
        obj=board(shot(['P1'],dialogue=[{'turn_ref':'T'}]),shot(['P1'],dialogue=[{'turn_ref':'T'}]),shot(['P3']))
        self.assertEqual(edges.link(obj,self.payload)['P2']['segment'],2)
        self.payload['formal_scene_relationships']=dict(episode=dict(scenes=[
            dict(source_paragraph_ids=['P0','P1','P2'],location_refs=['other'])]))
        self.assertFalse(edges.link(obj,self.payload))

    def test_compound_continuation_preserves_original_verbs_once(self):
        payload=dict(required_action_clauses={'P1':['她低头看了两秒，抬手，','把照片放下。']})
        obj=board(shot(['P1'],'[ACTION P1.1]低头看照片。'),
                  shot(['P1'],'[ACTION P1.1]承接上镜，抬手。[ACTION P1.2]放下。'))
        assignment={}
        self.assertFalse(source_content.action_issues(obj,payload,assignment=assignment))
        self.assertEqual(assignment,{'1':{'1':['她低头看了两秒，']},'2':{'1':['抬手，','把照片放下。']}})
        source_content.expand_action_refs(obj,payload)
        self.assertNotIn('抬手',obj['segments'][0]['segment']['shots'][0]['director_plan'])
        self.assertNotIn('低头',obj['segments'][1]['segment']['shots'][0]['director_plan'])
        self.assertEqual(len(director_blocking.action_clauses('大卫挤过人群，他先去看她，扭头冲安娜吼。')),3)

    def test_invalid_tags_and_true_repeats_still_fail(self):
        p=dict(required_action_clauses={'P1':['他站起。']})
        start=shot(['P1'],'[ACTION P1.1]他站起。')
        follow=shot(['P1'],'[ACTION P1.2]承接站到一半的姿势，挺直身体。')
        self.assertFalse(source_content.action_issues(board(start,follow),p))
        for obj in (board(start,start),board(start,shot(['P1'],'[ACTION P1.1]接前镜再次站起。')),
                    board(start,shot(['P1'],'[ACTION P1.3]承接上镜动作。')),
                    board(start,dict(follow,scene_ref='other')),board(start,shot(['P2']),follow),
                    board(start,dict(follow,source_paragraph_ids=['P2'])),board(follow)):
            self.assertEqual(source_content.action_issues(obj,p)[0]['code'],'INVALID_ACTION_REF')

    def test_retry_once_only_uses_owned_coordinates(self):
        req=dict(system='original',payload=dict(required_action_clauses={'P1':['a','b']}))
        j=dict(id='A',project_id='p',kind='storyboard',episode_id='EP001',status='FAILED',
               stage='response_format',request=copy.deepcopy(req),error='第4段第3镜本镜动作编号无效或重复：[ACTION P1.3] BAD',
               raw=json.dumps(dict(private='sensitive')))
        state=dict(jobs={'A':j},requests={})
        auto=SimpleNamespace(store=SimpleNamespace(state=state,root=None))
        flow=dict(id='f',job_ids=['A'])
        with patch('backend.text_atomic._eligible',return_value=True),patch('backend.maintenance.require_writable'):
            self.assertTrue(text_atomic.advance(auto,flow,{'id':'p'},['A']))
        retry=state['jobs'][flow['job_ids'][0]]
        note=retry['request']['system']
        self.assertIn('第4段第3镜',note)
        self.assertIn('1 至 2',note)
        self.assertNotIn('sensitive',note)
        self.assertNotIn('BAD',note)
        self.assertEqual(req,j['request'])
        self.assertEqual(req['payload'],retry['request']['payload'])
        self.assertFalse(storyboard_retry.correction(dict(j,status='UNKNOWN')))
        retry.update(status='FAILED',stage='response_format')
        text_atomic.advance(auto,flow,{'id':'p','version':1},flow['job_ids'])
        self.assertEqual((flow['status'],len(state['jobs'])),('PAUSED',2))
