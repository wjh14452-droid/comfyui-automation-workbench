import copy
import json
import unittest
from unittest.mock import patch
from backend import dialogue_boundaries as b
from backend.engine import Engine
from backend import storyboard_repair as repair


def sample(text, offset):
    payload={'required_dialogue':[{'turn_ref':'T','text':text,'char_length':len(text)}]}
    b.prepare(payload)
    parts=[(0,offset),(offset,len(text))] if offset else [(0,len(text))]
    obj={'episode_id':'EP001','done':True,'segments':[
        {'segment':{'shots':[{'start':0,'end':10,'dialogue':[
            {'turn_ref':'T','part_start':a,'part_end':z,'start':0,'end':9,'delivery':'source'}]}]}}
        for a,z in parts]}
    return payload,obj


class DialogueBoundariesTests(unittest.TestCase):
    def test_one_english_delivery_rule_reaches_planning_and_full_repair(self):
        from backend.storyboard_prompt_contract import apply
        source='2. IMMUTABLE ORDERED SOURCE TURNS. old rule\n3. NEXT SECTION.\n'
        request={'system':source,'payload':{},'response_format':{'json_schema':{'schema':{}}}}
        planning=apply(source,{},request['response_format'])
        repaired=repair.build_full_dialogue(request,{'segments':[]},[])['system']
        scoped=repair._scoped_directing_rules(request)
        for system in (planning,repaired,scoped):
            self.assertEqual(system.count('articles with nouns'),1)
            for rule in ('natural pause after a complete clause', 'Keep its speaker, voice and consecutive words continuous across cuts',
                         'listener’s silent reaction', 'medium-to-close view',
                         'only the visible ordinary speaker lip-syncs', 'listeners, off-screen speech, narration and internal thoughts have no speaking mouth movement',
                         'Preserve an explicitly scripted nonverbal mouth action without depicting speech',
                         'prefer the end of a complete sentence', 'clause, sense group or list item',
                         '“want to take me out”', '“didn’t mean to leave”',
                         '“没听清楚”', '“把话说清楚”', 'numbers with their units',
                         'dependent particles such as 的、了、呢、吧、吗',
                         '“我当时没多想，｜后来才发现不对。”',
                         'Complete the last word naturally without a fixed silent tail', 'Resume at the exact next word',
                         'the same bound voice reference when available',
                         'Do not require a cut for every line'):
                self.assertIn(rule,system)
        for system in (planning,repaired):
            self.assertIn('day/night and spatial axis',system)

    def test_three_real_failure_patterns(self):
        for word,cut in [('live',3),('fugitive',1),('collateral',4)]:
            payload,obj=sample(word,cut)
            before=copy.deepcopy(obj)
            found=b.issues(obj,payload)
            self.assertEqual(len(found),2)  # Both sides of the same unsafe seam.
            self.assertEqual({x['word'] for x in found},{word})
            with self.assertRaisesRegex(ValueError,'对白在单词内部断句'):
                Engine._reference_check(None,obj,{'request':{'payload':payload}})
            self.assertEqual(obj,before)

    def test_whole_words_whitespace_and_chinese(self):
        for text,cut in [('Run away.',3),('Run away.',4),('live—and fight',5),('你好，继续。',3),('🙂 Stay here.',7)]:
            payload,obj=sample(text,cut)
            self.assertEqual(b.issues(obj,payload),[],(text,cut))
            Engine._reference_check(None,obj,{'request':{'payload':payload}})

    def test_contractions_hyphens_and_unicode_accents(self):
        for text,cut in [("don't",3),('well-known',5),('cafe\u0301',4),('élève',2)]:
            payload,obj=sample(text,cut)
            self.assertTrue(b.issues(obj,payload),(text,cut))
            self.assertNotIn(cut,payload['required_dialogue'][0]['safe_split_offsets'])

    def test_whole_turn_has_no_added_output_fields(self):
        payload,obj=sample('I will live.',0)
        self.assertEqual(b.issues(obj,payload),[])
        self.assertIn(7,payload['required_dialogue'][0]['safe_split_offsets'])
        self.assertEqual(obj['segments'][0]['segment']['shots'][0]['dialogue'][0]['part_end'],12)

    def test_historical_requests_are_not_revalidated_under_new_policy(self):
        payload,obj=sample('fugitive',1)
        payload.pop('dialogue_boundary_policy')
        self.assertEqual(b.issues(obj,payload),[])

    def test_word_error_routes_to_whole_episode_repair_with_all_locations(self):
        payload,obj=sample('fugitive',1)
        request={'payload':payload,'system':b.INSTRUCTION,'response_format':{'json_schema':{'schema':{}}}}
        with patch('storyboard_v4_wire._check'):
            result=repair.build(request,json.dumps(obj),'对白在单词内部断句')
        self.assertEqual(result['patch_contract'],repair.FULL_DIALOGUE_CONTRACT)
        found=result['payload']['technical_issues']
        self.assertEqual(len([x for x in found if x['code']=='DIALOGUE_WORD_BOUNDARY']),2)
        self.assertEqual(result['payload']['candidate'],obj)
        self.assertIn(b.POLICY,result['system'])


if __name__=='__main__':unittest.main()
