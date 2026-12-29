import copy
import unittest
from backend import storyboard_repair as rep, storyboard_retry as retry
from backend.storyboard_speech_choices import menu, windows
from backend.storyboard_locked_pacing import _repair_windows
from backend.storyboard_source_bindings import normalize_voice_evidence
from backend.dialogue_boundaries import prepare
from backend.director_brief import render


def line(ref, a, b, delivery='source'):
    return dict(turn_ref=ref, part_start=a, part_end=b, delivery=delivery)


def clip(*shots):
    return dict(segments=[dict(segment=dict(duration=10, shots=list(shots)))])


def shot(start,end,*items):
    return dict(start=start, end=end, dialogue=list(items))


class NaturalPacing(unittest.TestCase):
    def test_full_length_initial_and_repair(self):
        turns=[dict(turn_ref=str(i), text='甲'*27) for i in range(2)]
        p=dict(required_dialogue=turns)
        prepare(p)
        q=dict(payload=p)
        table,_,points=menu(q,planning=True)
        w=windows(q,table,points)
        self.assertEqual(len(w),1)
        self.assertGreater(w[0]['rough_spoken_seconds'],8.5)
        locked=[line(str(i),0,27) for i in range(2)]
        r=_repair_windows(locked,{t['turn_ref']:t for t in turns},{})
        self.assertEqual(len(r),1)
        self.assertEqual(r[0]['rough_spoken_seconds'],w[0]['rough_spoken_seconds'])
        system=render(p)
        self.assertIn('8.5秒仅作规划参考',system)
        self.assertIn('two to four purposeful shots',system)
        self.assertNotIn('半秒收音',system)
        self.assertNotIn('每一镜必须容纳',system)

    def test_complete_english_turn_uses_remaining_time(self):
        text=('This was the last time we ever got to see each other. '
              'When my father learned what he did, '
              'he gave up everything to make sure we could finally be safe.')
        self.assertTrue(8.5<rep.speech_seconds(text)<=10)
        q=dict(payload=dict(required_dialogue=[dict(text=text,turn_ref='T')]))
        prepare(q['payload'])
        table,_,points=menu(q,planning=True)
        w=windows(q,table,points)
        # At ordinary conversational pace this 31-word line needs two groups.
        self.assertEqual(len(w),2)
        self.assertTrue(all(r['natural_seconds']<=10 for r in w))
        self.assertEqual(''.join(text[table[k][1]:table[k][2]] for r in w for k in r['speech_refs']),text)
        # An explicit brisk cue leaves room for the full sentence, with no fixed silence.
        q['payload']['required_dialogue'][0]['source_pace']='brisk'
        table,_,points=menu(q,planning=True)
        w=windows(q,table,points)
        self.assertEqual([table[k] for r in w for k in r['speech_refs']],[('T',0,len(text))])

    def test_sentences_first(self):
        for a,b,c in [('早'*30+'。','晚'*18+'，','你'*20+'。'),
                      ('This was the last time we ever got to see each other. ',
                       'When my father learned what he did, ',
                       'he gave up everything to make sure all of us could finally be safe together at home.')]:
            t=dict(text=a+b+c,turn_ref='T')
            p=dict(required_dialogue=[t])
            prepare(p)
            q=dict(payload=p)
            table,_,points=menu(q,planning=True)
            w=windows(q,table,points)
            self.assertEqual(table[w[0]['speech_refs'][0]][2],len(a))
            self.assertEqual(''.join(t['text'][i:j] for r in w for _,i,j in map(table.get,r['speech_refs'])),t['text'])

    def test_voice_over_reaction_keeps_cut(self):
        t=dict(turn_ref='T',text='甲'*40+'，'+'乙'*12,char_length=53,speaker_ref='P')
        obj=clip(shot(0,4,line('T',0,41)),shot(4,10,line('T',41,53,'off_screen')))
        old=copy.deepcopy(obj)
        self.assertEqual(rep.rebalance_dialogue_cuts(obj,[t]),[])
        self.assertEqual(obj,old)
        self.assertFalse(rep.dialogue_timing_issues(obj,[t],ordered_speech=True))
        a={}
        retry.record_pacing(a,obj,[t])
        self.assertEqual(a['storyboard_pacing_issues'],[])
        self.assertTrue(a['dialogue_continuation'][0]['complete'])

    def test_no_borrowing_unrelated_time(self):
        t=[dict(turn_ref=r,text='甲'*64) for r in ('T','U')]
        for shots in [
                [shot(0,3,line('T',0,30)),shot(3,10,line('U',0,7))],
                [shot(0,3,line('T',0,30)),shot(3,8),shot(8,10,line('T',30,40))],
                [shot(0,3,line('T',0,30)),shot(3,10,line('T',31,41))],
                [shot(0,3,line('T',0,30)),shot(3,10,line('T',30,41,'visual_only'))],
                [shot(0,3,line('T',0,30)),shot(3,10,line('T',30,64))],
                [shot(0,3,line('U',0,29),line('T',0,1)),shot(3,10,line('T',1,10))]]:
            self.assertTrue(rep.dialogue_timing_issues(clip(*shots),t,ordered_speech=True))

    def test_patch_dedup_keeps_one_in_sufficient_shot(self):
        t=dict(turn_ref='T',text='甲'*30)
        obj=clip(shot(0,2,line('T',0,30)),shot(2,10,line('T',0,30)))
        result,audit=rep._keep_unique_untimed_dialogue(obj['segments'],[t])
        self.assertEqual(len(audit),1)
        self.assertEqual([len(s['dialogue']) for s in result[0]['segment']['shots']],[0,1])

    def test_same_original_voice_across_segments(self):
        q=dict(require_visible_evidence=True,storyboard_ordered_speech=True,
               payload=dict(required_dialogue=[dict(turn_ref='T',speaker_ref='C',source_paragraph_id='P1')]))
        a=dict(line('T',0,25),voice_stage='adult',voice_gender='male',voice_evidence_ref='P1')
        b=dict(line('T',25,50,'off_screen'),voice_stage='unknown',voice_gender='unknown',voice_evidence_ref='')
        c=dict(line('T',50,60,'visual_only'),voice_stage='unknown',voice_gender='unknown',voice_evidence_ref='')
        obj=clip(shot(0,5),shot(5,10,a))
        obj['segments']+=clip(shot(0,5,b),shot(5,10,c))['segments']
        normalize_voice_evidence(obj,q)
        self.assertEqual(b['voice_gender'],'male')
        self.assertEqual(b['voice_stage'],'adult')
        self.assertEqual(b['delivery'],'off_screen')
        self.assertEqual(c['voice_gender'],'unknown')

    def test_one_shot_retry(self):
        note=retry.correction(dict(kind='storyboard',stage='response_format',status='FAILED',request={},
                              error='镜头切换点无效：第8段有1镜，切点数不对。'))
        self.assertIn('第8段',note)
        self.assertIn('following_shots',note)

