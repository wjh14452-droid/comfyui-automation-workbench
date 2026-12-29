"""Cross-scene role collisions must not add a character, binding or voice."""
import unittest
from backend import shot_identity as si, director_brief as brief
from backend.shot_role_contract import EXTRA_RULE


def book(title='侍卫', here=(), action=None, crowd=True):
    roster = [dict(person_ref=r, name=title+'（'+r+'）', names_and_aliases=[title]) for r in ('OTHER1','OTHER2')]
    roster.extend(dict(person_ref=r,name=name) for r,name in here)
    people = [dict(person_ref=r, presence_type='visible') for r in ['LEAD'] + [r for r,_ in here]]
    units = [dict(kind='action', paragraph_id='P', text=action or '▲'+title+'上前接住来人。')]
    scene = dict(scene_id='S',source_paragraph_ids=['P'],people=people)
    assets = [dict(asset_id='OTHER1',asset_type='CHARACTER',definition=dict(crowd_reference=True))] if crowd else []
    return dict(person_roster=roster,asset_roster=assets,source_units=units,
                formal_scene_relationships=dict(episode=dict(scenes=[scene])))


def normalize(text, p, **overrides):
    opts = dict(scene_scope=si._scene_alias_scopes(p)[1]['S'], visible={'LEAD'},
                source_actions=[u['text'] for u in p['source_units'] if u['kind']=='action'])
    return si.normalize_roster_names(text, p, **{**opts,**overrides})


class Extras(unittest.TestCase):
    def test_first_pass_and_repair_share_one_rule(self):
        for instr in (si.INSTRUCTION, si.CAST_ALIGNMENT_RULE, brief._CAST):
            self.assertEqual(instr.count(EXTRA_RULE),1)

    def test_unquantified_action_projects_only_in_its_scene(self):
        p=book()
        self.assertEqual(si.source_visual_groups(p),
                         {'S':[dict(role='侍卫',source_paragraph_id='P',count='未指定')]})
        for description in ('几名无对白侍卫从右侧门边上前，仅手臂和下半身入画。',
                            '几名无对白的临时背景侍卫从右侧门边上前。',
                            '原文未定数的侍卫中安排两名无对白侍卫从门边进入，只见背部与手臂。'):
            text='PERSON(LEAD)倒地。'+description
            self.assertEqual(normalize(text,p), text)

    def test_unrelated_professions_and_anonymous_occupations(self):
        for role in ('宫人','随行翻译','引座员','搬运工','检票员','侍从'):
            with self.subTest(role=role):
                p=book(role,action='△三名'+role+'快步走进房间。')
                text='三名无台词的'+role+'走进房间，只见背影。'
                self.assertEqual(si.source_visual_groups(p)['S'][0]['count'],'三')
                self.assertEqual(normalize(text,p),text)
        self.assertEqual(normalize('不具名护士上前，仅见手势。',book('护士',crowd=False)),
                         '不具名护士上前，仅见手势。')

    def test_one_offscene_homonym_cannot_steal_the_action(self):
        p=book()
        p['person_roster'].pop()
        self.assertEqual(normalize('无对白侍卫上前。',p),'无对白侍卫上前。')
        with self.assertRaisesRegex(ValueError,'本场未分配'):
            normalize('侍卫开口。',p)

    def test_no_reuse_of_other_paragraph_dialogue_or_instructions(self):
        for action in ('▲来人提到侍卫上前一事。','▲请侍卫上前。','▲墙上写着“侍卫上前”。',
                       '▲侍卫甲上前。','▲侍卫没有上前。','▲来人离开。','▲侍卫喊道。'):
            p=book(action=action)
            p['source_visual_groups_by_scene']={'S':[dict(role='侍卫',source_paragraph_id='P')]}
            self.assertFalse(si.source_visual_groups(p))
            with self.subTest(action=action),self.assertRaises(ValueError):
                normalize('几名无对白侍卫上前。',p)
        p=book()
        p['source_units'][0]['kind']='dialogue'
        self.assertFalse(si.source_visual_groups(p))
        with self.assertRaises(ValueError):
            normalize('无对白侍卫上前。',p)

    def test_no_unissued_speech_or_unmarked_addition(self):
        for text in ('侍卫上前。','无对白侍卫开口。','无对白侍卫的声音响起。','无对白侍卫忽然喊道。',
                     '原文未定数的侍卫回答。','无对白侍卫甲上前。','无对白侍卫：快！'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                normalize(text,book())

    def test_real_ambiguity_and_numbered_members_stay_locked(self):
        for suffix in ('','甲乙'):
            here=[(ref,'侍卫'+end) for ref,end in zip(('A','B'),suffix or ('',''))]
            p=book(here=here)
            self.assertFalse(si.source_visual_groups(p))
            with self.assertRaises(ValueError):
                normalize('无对白侍卫上前。',p)
        self.assertEqual(normalize('侍卫上前。',book(here=[('A','侍卫')]),visible={'A'}),'PERSON(A)上前。')

    def test_missing_scene_competing_speaker_or_source_identity(self):
        for kw in (dict(scene_scope=None),dict(speaking_people={'OTHER1'}),
                   dict(source_people={'OTHER2'}),dict(visible={'OTHER1'})):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                normalize('几名无对白侍卫上前。',book(),**kw)

    def test_names_are_not_anonymous_extras(self):
        p=book('小梁',crowd=False)
        self.assertFalse(si.source_visual_groups(p))
        with self.assertRaises(ValueError):
            normalize('无对白小梁上前。',p)

    def test_counted_group_and_quoted_label_are_preserved(self):
        p=book(action='▲两名侍卫上前。')
        self.assertEqual(si.source_visual_groups(p)['S'],[dict(role='侍卫',source_paragraph_id='P',count='两')])
        self.assertEqual(normalize('牌上写着“侍卫”。',p),'牌上写着“侍卫”。')

    def test_counted_action_after_a_position_and_plural_alias(self):
        p=book('员工',action='▲门口的两名员工站在外侧。',crowd=False)
        self.assertEqual(si.source_visual_groups(p)['S'][0]['count'],'两')
        self.assertEqual(normalize('无对白的两名员工站在外侧。',p),'无对白的两名员工站在外侧。')
        p=book(action='▲侍卫们上前。')
        for row in p['person_roster']:
            row['names_and_aliases'].append('侍卫们')
        self.assertEqual(normalize('几名无对白侍卫们上前。',p),'几名无对白侍卫们上前。')

    def test_reprepared_request_discards_stale_hints(self):
        req=dict(payload=book(),system='')
        si.prepare(req)
        self.assertIn('source_visual_groups_by_scene',req['payload'])
        req['payload']['source_units'][0]['text']='▲来人离开。'
        req['payload']['scene_shared_role_options']={'S':{'侍卫':['OTHER1']}}
        si.prepare(req)
        self.assertNotIn('source_visual_groups_by_scene',req['payload'])
        self.assertNotIn('scene_shared_role_options',req['payload'])
        self.assertEqual(req['system'].count(EXTRA_RULE),1)
