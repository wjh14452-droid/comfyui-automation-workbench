import unittest
from types import SimpleNamespace
from unittest.mock import patch

from backend import storyboard_retry as retry, text_atomic
from backend.auto_workflow import AutoWorkflow
from backend.dialogue_continuation import ledger
from backend.storyboard_speech_choices import windows
from backend.storyboard_wire_ownership import CHOICE_RULE, PLAN_WINDOW_RULE


def failed(**kwargs):
    return dict(dict(id='B',project_id='p',kind='storyboard',episode_id='EP017',
                     stage='response_format',status='FAILED',raw='{}',request={'payload':{}},
                     error='片段2第1镜对白过密：至少约需5.7秒，该镜仅有5秒。',artifacts={}),**kwargs)


class StoryboardBatchFeedback(unittest.TestCase):
    def test_older_location_and_time(self):
        text=retry.correction(failed())
        self.assertIn('第2段第1镜',text)
        self.assertIn('5.7秒',text)
        self.assertIn('移动切点',text)

    def test_pressure_and_gaps_are_independent(self):
        t=[dict(turn_ref=str(i),text='甲'*38,char_length=38) for i in range(5)]
        def shot(i,lo,hi):
            return dict(start=lo,end=hi,dialogue=[dict(turn_ref=str(i),part_start=0,part_end=38)])
        candidate=dict(segments=[dict(segment=dict(shots=[shot(a,0,6),shot(b,6,10)]))
                                 for a,b in [(0,2),(2,4)]])
        j=failed()
        art=j['artifacts']
        art['dialogue_continuation']=ledger(candidate,t)
        retry.record_pacing(art,candidate,t)
        text=retry.correction(j)
        for part in ('第2句整句遗漏','第4句整句遗漏','第3句在','有重叠','第1段合计','第2段合计','分段'):
            self.assertIn(part,text)
        self.assertNotIn('第5句遗漏',text)
        self.assertNotIn('甲',text)

    def test_overlap_and_silent_text(self):
        art={}
        shot=dict(start=0,end=2,dialogue=[dict(turn_ref='x',part_start=0,part_end=36,delivery='visual_only')])
        retry.record_pacing(art,dict(segments=[dict(segment=dict(shots=[shot]))]),[dict(turn_ref='x',text='甲'*36)])
        self.assertEqual(art['storyboard_pacing_issues'],[])

    def test_no_crossing_action_run_in_suggestions(self):
        turns=[dict(turn_ref=str(i),text='Fine.',source_paragraph_id=str(i)) for i in range(3)]
        q=dict(payload=dict(required_dialogue=turns,source_units=[
            dict(paragraph_id=k,kind='action' if k.isalpha() else 'dialogue')
            for k in ('0','a','1','b','c','2')]))
        w=windows(q,{str(i):(str(i),0,5) for i in range(3)},{str(i):[0,5] for i in range(3)})
        self.assertEqual([r['speech_refs'] for r in w],[['0','1'],['2']])
        self.assertNotIn('speech_pacing_windows',CHOICE_RULE)
        self.assertIn('speech_pacing_windows',PLAN_WINDOW_RULE)

    def test_prior_exhaustion_does_not_block_parallel_first_retry(self):
        a=failed(batch_retry_of='A')
        b=failed(id='C',episode_id='EP018')
        state=dict(jobs={'B':a,'C':b},requests={})
        auto=SimpleNamespace(store=SimpleNamespace(state=state,root=None),
            _storyboard_job_applied=lambda p,j:False,engine=SimpleNamespace(_storyboard_publishable=lambda p,j:True))
        p=dict(id='p',version=2,episodes=[dict(id='EP017'),dict(id='EP018')])
        f=dict(id='f',batch_policy=text_atomic.POLICY,stage='storyboard',job_ids=['B','C'],status='ACTIVE')
        with patch('backend.text_atomic._eligible',side_effect=lambda _,p,j:not j.get('batch_retry_of')),patch('backend.maintenance.require_writable'):
            self.assertTrue(text_atomic.advance(auto,f,p,list(f['job_ids'])))
            self.assertEqual(f['status'],'ACTIVE')
            self.assertEqual(f['job_ids'][0],'B')
            new=state['jobs'][f['job_ids'][1]]
            self.assertEqual(new['batch_retry_of'],'C')
            self.assertFalse(text_atomic.advance(auto,f,p,list(f['job_ids'])))
            self.assertEqual(len(state['jobs']),3)
        for delta in ({'status':'UNKNOWN'},{'stage':'failed'},{'raw':''},{'kind':'plan_catalog'},
                      {'published':True},{'response_repair_blocked':True}):
            self.assertFalse(text_atomic.exhausted_board(f,{**a,**delta}))

    def test_parked_episode_cannot_enter_local_patch_or_prompt_phase(self):
        j=failed(batch_retry_of='A')
        store=SimpleNamespace(state=dict(jobs={'B':j}),save=lambda:None)
        eng=SimpleNamespace(store=store,storyboard_input_fingerprint=lambda p:'fixed',
                            storyboard_parallel_limit=lambda:2,validation=lambda p,e:{'ready':True})
        a=AutoWorkflow(eng)
        p=dict(id='p',version=3,episodes=[dict(id='EP017'),dict(id='EP018')])
        f=dict(id='f',batch_policy=text_atomic.POLICY,stage='storyboard',job_ids=['B'],status='ACTIVE',version=3)
        with patch('backend.text_completion.needs_board',return_value=True),patch.object(a,'_start_job',return_value=dict(project=p,job=dict(id='D',status='QUEUED'))) as start:
            a._storyboard_advance(f,p)
            self.assertEqual(start.call_args[0][1]['episode_id'],'EP018')
            self.assertNotIn('auto_repair_of_job_id',start.call_args[0][1])
            self.assertEqual(f['job_ids'],['B','D'])
        f['job_ids']=['B']
        with patch('backend.text_completion.needs_board',side_effect=lambda p,e:e=='EP017'):
            a._storyboard_advance(f,p)
        self.assertEqual((f['stage'],f['status'],f['batch_stopped_job_id']),('storyboard','PAUSED','B'))

