"""Offline checks for the isolated director build. No model or user data is needed."""
import copy
import unittest

from backend import director_blocking as blocking, director_coaching as coach
from backend import director_brief, source_content, storyboard_prompt_contract


class DirectorActions(unittest.TestCase):
    def test_single_cause_multiple_views(self):
        text = '她彻底崩溃，扬起手一把抓住他的衣服，两人踉跄着向后一同跌倒在地，直播间弹幕瞬间刷爆！'
        parts = blocking.action_clauses(text)
        self.assertEqual(''.join(parts), text)
        self.assertEqual(4, len(parts))
        shots = [
            dict(director_plan='她闭口，彻底崩溃。'),
            dict(director_plan='她抓住他的衣服，两人踉跄着向后跌倒在地。'),
            dict(director_plan='两人仍在地面。直播间弹幕刷爆。'),
        ]
        self.assertEqual([0, 1, 1, 2], blocking.shot_targets(parts, list(range(3)), {}, shots))

    def test_mixed_language_locks(self):
        text = 'Dr. Allen signs for 1,200.50 dollars. She reads “Wait! Do not go. Come back.”'
        self.assertEqual(blocking.action_clauses(text), ['Dr. Allen signs for 1,200.50 dollars.', 'She reads “Wait! Do not go. Come back.”'])
        text = '他打开通知（内容是“明天，早上八点。”），她接过通知。'
        self.assertEqual(blocking.action_clauses(text), ['他打开通知（内容是“明天，早上八点。”），', '她接过通知。'])

    def test_newly_prepared_only(self):
        p = dict(required_dialogue=[dict(source_paragraph_id='P000002',turn_ref='TURN_2',text='雨停了。')],source_units=[
            dict(paragraph_id='P000001',kind='action',text='▲她推开门。门外亮起灯。'),
            dict(paragraph_id='P000002',kind='action',text='雨停了。'),
            dict(paragraph_id='P000003',kind='action',analysis_only=True,text='假设他来到门外。'),
            dict(paragraph_id='P000004',kind='scene',text='4-1 日 外')])
        before=copy.deepcopy(p)
        request={'system':'','payload':p}
        source_content.prepare_actions(request)
        self.assertEqual(p['required_action_clauses'], {'P000001':['她推开门。','门外亮起灯。']})
        self.assertTrue(all(p[k]==v for k,v in before.items()))
        self.assertEqual(director_brief.render(p).count(blocking.CUE_RULE),1)
        self.assertEqual(request['system'].count(blocking.CUE_RULE),1)

    def test_cross_cut_clauses_once(self):
        parts = ['他接过手表。', '她转身。', '表盘开始发光。']
        req={'required_action_clauses':{'P000006':parts}}
        def sh(t):
            return {'source_paragraph_ids':['P000006'],'director_plan':t,'dialogue':[]}
        obj={'segments':[{'segment':{'shots':[sh('他接过手表。')]}},
                         {'segment':{'shots':[sh('手表已经在他手里。她转身。'), sh('表盘开始发光。')]}}]}
        orig=copy.deepcopy(obj)
        assigned={}
        self.assertEqual(source_content.action_issues(obj,req,assignment=assigned),[])
        self.assertEqual(assigned,{'1':{'1':parts[:1]},'2':{'1':parts[1:2],'2':parts[2:]}})
        self.assertEqual(obj,orig)

    def test_partial_anchor_and_nonlinear_explicit(self):
        marks=['she stands','he waves','he leaves']
        shots=[{'director_plan':'She stands'}, {'director_plan':'He waves'},{'director_plan':'He leaves'}]
        result=blocking.shot_targets(marks,[0,1,2],{1:2},shots)
        self.assertEqual(result,[0,2,2])
        self.assertEqual(blocking.shot_targets(marks,[0,1,2],{0:2,2:0},shots)[::2],[2,0])

    def test_historical_ids_and_duplicate_detection(self):
        old={'required_action_clauses':{'P000004':['他抬起手臂，她从椅子上站起来。','她转身。']}}
        shot={'director_plan':'[ACTION P000004.2]','source_paragraph_ids':['P000004']}
        obj={'segments':[{'shots':[dict(shot,director_plan='他举手。'),shot]}]}
        a={}
        self.assertEqual(source_content.action_issues(obj,old,assignment=a),[])
        self.assertEqual(a['1']['2'],['她转身。'])
        obj['segments'][0]['shots'].append(copy.deepcopy(shot))
        self.assertEqual(source_content.action_issues(obj,old)[0]['code'],'INVALID_ACTION_REF')
        obj['segments'][0]['shots'].pop()
        source_content.expand_action_refs(obj,old)
        self.assertEqual(shot['director_plan'],'她转身。')

    def test_no_evidence_does_not_invent_or_drop_actions(self):
        marks=list('abcdefg')
        candidates=[{'director_plan':'中景'}]*3
        owners=blocking.shot_targets(marks,[0,1,2],{},candidates)
        self.assertEqual(len(owners),len(marks))
        self.assertEqual(sorted(owners),owners)
        self.assertEqual(set(owners),{0,1,2})

    def test_case_selection_does_not_trigger_from_speech(self):
        p={'required_dialogue':[{'text':'他们追逐扭打了吗？'}]}
        self.assertIn('对话',coach.example(p))
        self.assertNotIn('冲突戏',coach.example(p))
        cases={'他们在扭打。':'冲突戏','她把项链交给他。':'接稳','玻璃杯滑落。':'连锁','He rushes outside.':'地标','手机显示。':'原载体'}
        for action,note in cases.items():
            self.assertIn(note,coach.example({'required_action_clauses':{'P1':[action]}}))
        self.assertEqual(coach.example({}),'')
    
    def test_repair_coaching_idempotent(self):
        render=storyboard_prompt_contract.current_framing_rules
        self.assertEqual(render(render('BASE')).count(coach.ACTION_PLANNING),1)
        self.assertNotIn('冲突戏',render('BASE'))
