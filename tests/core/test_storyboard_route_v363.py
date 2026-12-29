"""A single spoken route on the wire, scoped retry and same-run recovery."""
import copy
import unittest
from backend import storyboard_speech_choices as speech, text_atomic
from backend.shot_identity import normalize_roster_names
from backend.source_content import bind_listeners

class StoryboardRoute(unittest.TestCase):
    def test_unique_routes_and_historical_menu(self):
        words='Please leave the room at once. I will talk to the children after dinner. Do you understand what I just said to you and why I have asked you to leave the room immediately?'
        breaks=[i+1 for i,c in enumerate(words) if c==' ']
        turn={'turn_ref':'T','text':words,'safe_split_offsets':breaks,
              'pause_candidate_offsets':[words.index('I will'),words.index('Do you')]}
        old={'ordered_phrase_menu':True,'payload':{'required_dialogue':[turn]}}
        first=speech.issued_menu(old)
        req={**old,'single_speech_route':True}
        table,issued,windows=speech.issued_menu(req)
        sequence=[r['speech_ref'] for r in issued['T']]
        self.assertEqual(list(table),sequence)
        self.assertEqual([k for w in windows for k in w['speech_refs']],sequence)
        self.assertGreaterEqual(len(windows),2)
        self.assertEqual(''.join(row['exact_words'] for row in issued['T']),words)
        self.assertEqual([c for _,lo,hi in table.values() for c in range(lo,hi)],list(range(len(words))))
        self.assertTrue(all(w['natural_seconds']<=10 for w in windows))
        self.assertTrue(all('split_pair' not in row for row in issued['T']))
        self.assertEqual(first,speech.issued_menu(old))

    def test_screen_only_has_no_spoken_window(self):
        turn={'turn_ref':'V','text':'UNREAD','allowed_delivery':['visual_only']}
        table,issued,groups=speech.issued_menu(dict(ordered_phrase_menu=True,single_speech_route=True,
                                                    payload={'required_dialogue':[turn]}))
        self.assertEqual(groups,[])
        self.assertEqual(list(table.values()),[('V',0,6)])

    def test_unique_doctor_keeps_offscreen_identity(self):
        roster=[dict(person_ref=x,name='医生',names_and_aliases=['医生']) for x in ('CHR_A','CHR_B')]
        q={'scene_scope':{'CHR_A','CHR_B'},'dialogue_people':{'CHR_A'}}
        payload={'person_roster':roster}
        original='医生（PERSON(CHR_A)）在画外。她不看医生，医生不入镜。屏幕上写“医生”。'
        resolved=normalize_roster_names(original,payload,**q)
        self.assertEqual(resolved,'PERSON(CHR_A)在画外。她不看PERSON(CHR_A)，PERSON(CHR_A)不入镜。屏幕上写“医生”。')
        with self.assertRaises(ValueError):
            normalize_roster_names('医生（PERSON(CHR_A)）在画外。医生（PERSON(CHR_B)）在画外。医生不入镜。',payload,**q)
        with self.assertRaises(ValueError):
            normalize_roster_names('医生（PERSON(CHR_A)）在画外，医生不入镜。',payload,scene_scope={'CHR_B'})
        with self.assertRaises(ValueError):
            normalize_roster_names('医生走近。',payload,scene_scope=q['scene_scope'])

    def test_reciprocal_answers_ignore_monologues(self):
        turns=[dict(turn_ref=t,speaker_ref=t,text='test',source_paragraph_id=t,
                    source_turn_index=i,voice_mode='spoken') for i,t in enumerate('ab')]
        p={'required_dialogue':turns,'source_units':[dict(paragraph_id=k,text=k) for k in 'ab'],
           'visual_binding_directory':[dict(binding_ref=k,person_ref=k) for k in 'ab']}
        sh={'visible_characters':[{'binding_ref':k} for k in 'ab'],'director_plan':'一问一答，立即回应。',
            'source_paragraph_ids':['a','b'],'dialogue':[dict(turn_ref=k,part_start=0,part_end=4,
                                            delivery='source',addressee_ref=k) for k in 'ab']}
        for suffix,expected in [('',list('ba')),('原稿为自言自语。',list('ab'))]:
            q=copy.deepcopy(sh);q['director_plan']+=suffix
            bind_listeners({'segments':[{'shots':[q]}]},p)
            self.assertEqual([d['addressee_ref'] for d in q['dialogue']],expected)
            self.assertEqual([d['turn_ref'] for d in q['dialogue']],list('ab'))

    def test_restart_gap_preserves_ledger_without_reviving_prior_runs(self):
        from unittest.mock import patch
        p=dict(episodes=[{'id':k} for k in 'abcde'],storyboards={'b':{}})
        f=dict(id='current',project_id='P',status='PAUSED',stage='storyboard',
               batch_policy=text_atomic.POLICY,batch_stopped_job_id='a',job_ids=['a'],
               whole_batch_retries={k:k for k in 'abcde'})
        jobs={k:dict(id=k,project_id='P',kind='storyboard',episode_id=k,status='FAILED',
                     stage='response_format',raw='{}',batch_retry_of='src'+k,request_id='auto:current:repeat-batch:'+k)
                     for k in 'abcde'}
        jobs['d']['request_id']='auto:older:repeat-batch:d'
        jobs['e']['project_id']='another'
        with patch('backend.text_completion.needs_board',side_effect=lambda p,e:e not in p['storyboards']):
            self.assertEqual(text_atomic.restore_stopped_boards(f,p,jobs),['c'])
            self.assertEqual(text_atomic.restore_stopped_boards(f,p,jobs),[])
            self.assertEqual(f['job_ids'],['a','c'])
            self.assertEqual(f['storyboard_stopped_episodes']['c'],'c')

    def test_confirmation_is_consumed_by_one_job_only(self):
        f={'id':'flow','retry_authorizations':[dict(episode_id='x',kind='storyboard',
            one_dispatch=True,created_at=1,source_job_id='s')]}
        a=dict(kind='storyboard',episode_id='x',created_at=2,id='first',request_id='auto:flow:storyboard:1')
        b={**a,'id':'second'}
        text_atomic._consume_confirmation(f,a)
        text_atomic._consume_confirmation(f,b)
        self.assertEqual(a['batch_retry_of'],'s')
        self.assertNotIn('batch_retry_of',b)
