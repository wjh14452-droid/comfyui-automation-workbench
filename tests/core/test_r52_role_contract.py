"""Regression tests for the handoff from source turns to shot permits."""
import unittest

from backend import shot_identity as si, director_brief as brief
from backend import shot_role_contract as roles, shot_form_contract as forms
from backend import scene_look_integrity as looks, scene_timeline as timeline


def roster(title='医生'):
    return {'person_roster':[
        {'person_ref':'A','name':'甲','names_and_aliases':[title]},
        {'person_ref':'B','name':'乙','names_and_aliases':[title]},
        {'person_ref':'C','name':'丙','names_and_aliases':['来访者']}]}


class TestRoleIdentity(unittest.TestCase):
    def clean(self,text,title='医生',speakers=('A',),scope=('A','B','C'),visible=('B',)):
        return si.normalize_roster_names(text,roster(title),scene_scope=set(scope),
                    visible=set(visible),speaking_people=set(speakers),dialogue_people=set(speakers)|{'C'})

    def test_actor_and_matching_title_are_one_mention(self):
        for title in ('值班护士','医生','使者','侍从','Captain','Doctor'):
            for cue in ('以锁定{}声源惊呼','用既定的{}的声音回答','沿用{}音色开口'):
                text='画外的PERSON(A)'+cue.format(title)+'。'
                self.assertEqual(self.clean(text,title),text.replace(title,''),text)

    def test_apposition_is_local_to_one_actor(self):
        for raw in ('PERSON(A)（医生）','医生（PERSON(A)）','医生PERSON(A)'):
            self.assertEqual(self.clean(raw+'进门。'),'PERSON(A)进门。')
        self.assertEqual(self.clean('PERSON(A)（医生）朝PERSON(B)（医生）点头。'),
                         'PERSON(A)朝PERSON(B)点头。')

    def test_mismatched_voice_or_unissued_scope_is_refused(self):
        for value,opts in [('PERSON(B)以锁定医生声源惊呼。',{}),
                           ('PERSON(A)以锁定医生声源惊呼。',dict(scope={'B','C'})),
                           ('PERSON(A)以锁定医生声源惊呼。',dict(speakers=set())),
                           ('PERSON(C)（医生）回头。',{}),
                           ('PERSON(C)用医生的声音说话。',{})]:
            with self.subTest(value=value,opts=opts),self.assertRaises(ValueError):
                self.clean(value,**opts)

    def test_voice_does_not_make_a_bystander_visible(self):
        self.assertEqual(self.clean('画外的医生惊呼，PERSON(B)闭口听。'),
                         '画外的PERSON(A)惊呼，PERSON(B)闭口听。')
        self.assertEqual(self.clean('PERSON(C)听到医生的声音响起。',speakers={'A'},scope={'A','C'},visible=()),
                         'PERSON(C)听到PERSON(A)的声音响起。')
        for text in ('PERSON(A)转身看向医生。','另一名医生回答。','医生走到门口。'):
            with self.assertRaises(ValueError):
                self.clean(text)
        with self.assertRaises(ValueError):
            self.clean('画外的医生惊呼。',speakers={'A','B'},visible=())

    def test_two_locked_speakers_and_literal_text(self):
        value='“PERSON(B)以锁定医生声源惊呼”。PERSON(A)以锁定医生声源回答，PERSON(B)以锁定医生声源惊呼。'
        self.assertEqual(self.clean(value,speakers={'A','B'}),
                         '“PERSON(B)以锁定医生声源惊呼”。PERSON(A)以锁定声源回答，PERSON(B)以锁定声源惊呼。')

    def test_primary_and_repair_instructions_share_contract(self):
        for msg in (si.INSTRUCTION,si.CAST_ALIGNMENT_RULE,brief._CAST):
            self.assertEqual(msg.count(roles.ROLE_RULE),1)


class TestPhysicalSwitch(unittest.TestCase):
    def setUp(self):
        refs=('PERSON_H','PERSON_T')
        scene=dict(scene_id='X',location_refs=['L'],source_paragraph_ids=['P1','P2','P3'],
                   source_form_windows=[dict(person_ref=refs[0],source_paragraph_ids=['P1']),
                                        dict(person_ref=refs[1],source_paragraph_ids=['P2','P3'])],
                   people=[dict(person_ref=k,look_refs=['LOOK_'+k],location_refs=['L'],
                                binding_refs=['BIND_'+k],presence_type='visible') for k in refs])
        self.payload=dict(formal_scene_relationships={'episode':dict(scenes=[scene])},
                    source_units=[dict(kind='action',paragraph_id='P'+str(i+1),text=t) for i,t in
                        enumerate(('云歌站定。','云歌化为一只纸鹤。','纸鹤飞走。'))],
                    asset_roster=[dict(asset_type='CHARACTER',asset_id=k,name=n,
                                definition=dict(source_name='云歌',form_identity='same',visual_form=f))
                                for k,n,f in zip(refs,('云歌','云歌（银灰纸鹤形态）'),('human','crane'))],
                    visual_binding_directory=[dict(binding_ref='BIND_'+k,look_ref='LOOK_'+k,person_ref=k,
                                                   character_id=k) for k in refs])
    def issues(self,ids,forms_in_shot):
        shot=dict(visible_characters=[dict(binding_ref='BIND_PERSON_'+c) for c in forms_in_shot],
                  source_paragraph_ids=ids,scene_ref='L',dialogue=[])
        return looks.issues({'segments':[{'shots':[shot]}]},{'payload':self.payload})

    def test_visual_overlap_only_on_transition_action(self):
        self.assertEqual(forms.transitions(self.payload),{('X','P2','PERSON_H'):'PERSON_T'})
        self.assertFalse(self.issues(['P1'],'H'))
        self.assertFalse(self.issues(['P2'],'HT'))
        self.assertFalse(self.issues(['P2'],'T'))
        self.assertFalse(self.issues(['P3'],'T'))
        for ids,cast in ((['P1'],'T'),(['P2'],'H'),(['P3'],'HT'),(['P2','P3'],'HT')):
            self.assertTrue(self.issues(ids,cast))

    def test_wrong_actor_or_speculation_cannot_extend_a_window(self):
        for text in ('云歌没有化为纸鹤。','云歌的手臂化为纸鹤。','云歌看见小青化为纸鹤。','云歌想要化为纸鹤。'):
            self.payload['source_units'][1]['text']=text
            self.assertFalse(forms.transitions(self.payload))
            self.assertTrue(self.issues(['P2'],'HT'))

    def test_catalog_color_is_optional_only_for_an_exact_form(self):
        vocabulary={row['asset_id']:timeline._form_vocabulary(row) for row in self.payload['asset_roster']}
        for word in ('纸鹤','银灰纸鹤'):
            self.assertEqual(list(timeline._changes('云歌化为一只'+word+'。','云歌',vocabulary,())),['PERSON_T'])
        self.assertFalse(list(timeline._changes('云歌化为一只鹤。','云歌',vocabulary,())))

if __name__=='__main__':
    unittest.main()
