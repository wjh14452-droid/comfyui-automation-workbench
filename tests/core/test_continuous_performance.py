"""New director jobs remain independent of prior frames and old job snapshots."""
import copy, json, re, unittest
from unittest.mock import patch
from backend import timed_script as timing, video_six_fields as fields
from backend import video_model_prompt as model
from backend.director_coaching import CADENCE, DIRECTION_POLICY
from backend.storyboard_prompt_contract import current_spatial_rules
from backend.video_tail_continuity import compatible_cut
import test_directing_release_contract as fixtures


class ContinuousPerformance(unittest.TestCase):
    def test_camera_rule_refresh_is_single_and_bidirectional(self):
        text = current_spatial_rules("STORYBOARD_FRAMING: legacy")
        self.assertEqual(text, current_spatial_rules(text))
        for phrase in ("cut in to the face", "cut out to a two-shot", "own emotional intensity",
                       "STORYBOARD_FRAMING:", "A reverse view does not transfer a smile"):
            self.assertEqual(text.count(phrase), 1)
        self.assertNotIn("Favor wider-to-tighter",text)

    def test_four_distinct_actions_can_each_have_a_shot(self):
        beats=[(str(i),"hall",None,12,24) for i in range(4)]
        scopes=[dict(scope_ref="hall",source_paragraph_ids=[str(i) for i in range(4)])]
        with patch.object(timing,'_beats',return_value=beats), patch.object(timing,'scopes',return_value=scopes), \
             patch.object(timing,'issued_menu',return_value=({},)), \
             patch("backend.scene_continuity.boundaries",return_value={}), \
             patch("backend.shot_form_contract.transitions",return_value=[]):
            groups=timing.compile_episode({'payload':{'required_dialogue':[]}})
        self.assertEqual(len(groups),1)
        rows=list(groups['S001'].values())
        self.assertEqual([s['paragraph_ids'] for s in rows],[[str(i)] for i in range(4)])
        self.assertEqual([s['end'] for s in rows],[2.5,5,7.5,10])

    def test_preexisting_frame_mode_is_not_disabled(self):
        shot=dict(shot_scale='medium',visible_characters=[],scene_ref='L',prop_refs=[],director_plan='Day')
        old=dict(shots=[shot],opening_frame_mode='previous_tail')
        self.assertTrue(compatible_cut(old,old))
        self.assertFalse(compatible_cut(old,{**old,'opening_frame_mode':'independent'}))

    def test_chinese_dialogue_stays_verbatim_over_reverse_and_recompile(self):
        wire=fixtures.DirectingReleaseTests().wire()
        base=fields.render_fields(fields.compile_fields(wire))
        new=copy.deepcopy(wire)
        new['segment']['video_prompt_fields']['direction_policy']=DIRECTION_POLICY
        rendered=fields.compile_fields(new)
        text=fields.render_fields(rendered)
        self.assertLess(len(text),len(base))
        self.assertNotIn(CADENCE,base)
        for expression in (r'<d>.*?</d>', r'^Execution:.*$', r'^Visible references:.*$',r'^\[Shot .*$',r'^Location sound:.*$'):
            self.assertEqual(re.findall(expression,text,re.M),re.findall(expression,base,re.M))
        self.assertIn('every visible person keeps lips closed',text)
        request=dict(prompt=text,prompt_assembly=dict(model_language_policy='EN',
                     raw_prompt=json.dumps(new),final_fields=rendered))
        for _ in range(2):model.apply_queued_speech_cadence(request)
        self.assertEqual(request['prompt'].count(CADENCE),1)
        self.assertNotIn(fields.SPEECH_CADENCE,request['prompt'])
        self.assertEqual(base,fields.render_fields(fields.compile_fields(wire)))
