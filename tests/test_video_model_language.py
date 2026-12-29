import copy
import hashlib
import json
import unittest

from backend.video_prompt_language import POLICY, identity_labels, validate_prompt, verify_request


def sample(lang='zh'):
    line={'speaker_ref':'person-a','text':'小花，关门。' if lang=='zh' else 'Shut the door, Flora.'}
    return {'segment':{'shots':[{'dialogue':[line]}, {'dialogue':[]}],
                       'video_prompt_fields':{'shot_text_directory':{'2':[{'id':'TEXT_1','text':'请关门','carrier':'physical sign or document'}]}}},
            'dialogue_language':lang,'dialogue':[line]}


def rendered(wire):
    language = 'Chinese' if wire['dialogue_language']=='zh' else 'English'
    return '[Shot 1]\nThe visitor (S1) says: <d>['+language+'] '+wire['dialogue'][0]['text']+'</d>.\n[Shot 2]\nOn the physical physical sign or document only, display the exact original lettering “请关门”.'


class FinalVideoLanguage(unittest.TestCase):
    def test_languages_and_exact_sign(self):
        for lang in ('en','zh'):
            wire=sample(lang)
            validate_prompt(rendered(wire),wire)
            validate_prompt(rendered(wire).replace('On the physical physical sign or document only, display the exact original lettering “请关门”.','Camera passes “请关门” (visible only on the physical physical sign or document).'),wire)

    def test_body_not_exempted_by_quote_dialogue_or_other_shot(self):
        wire=sample()
        prompt=rendered(wire)
        cases=[prompt+'\nThe visitor says “小花，关门。”',prompt.replace('The visitor', '路人'),prompt.replace('(S1)','(S2)'),
               prompt.replace('小花，关门。','小花，开门。'),prompt.replace('“请关门”','“关门”'),
               prompt.replace('[Shot 2]','[Shot 3]'),prompt+'\n<d>[Chinese] 新增台词。</d>',
               prompt+'\nカメラ',prompt+'\nКамера',prompt+'\n카메라',prompt+'\n“请关门”',
               prompt+'\n执行说明：请关门',prompt.replace('physical sign or document only','phone only')]
        for invalid in cases:
            with self.subTest(invalid=invalid[-90:]),self.assertRaises(ValueError):
                validate_prompt(invalid,wire)

    def test_scope_approved_legacy_and_provider_hash(self):
        wire=sample('en'); prompt=rendered(wire)
        request={'prompt':prompt,'prompt_assembly':{'model_language_policy':POLICY,'raw_prompt':json.dumps(wire),
                 'final_prompt':prompt,'final_prompt_sha256':hashlib.sha256(prompt.encode()).hexdigest()}}
        verify_request(request)
        with self.assertRaises(ValueError):
            verify_request({**request,'prompt':prompt.replace('visitor','crowd')})
        legacy=copy.deepcopy(request); del legacy['prompt_assembly']['model_language_policy']
        before=copy.deepcopy(legacy);verify_request(legacy);self.assertEqual(legacy,before)

    def test_different_same_role_actors_are_distinct(self):
        labels=identity_labels(['a','b','c','d'],{'a':'瞭望哨','b':'EP002瞭望哨','c':'岛民们','d':'Xavier'})
        self.assertEqual(len(set(labels.values())),4)
        self.assertEqual(labels['d'],'Xavier')
        self.assertIn('islanders',labels['c'])
        self.assertTrue(all(v.isascii() for v in labels.values()))


if __name__ == '__main__':
    unittest.main()
