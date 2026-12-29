import unittest
from backend import source_content as sc, storyboard_speech_choices as choice, storyboard_retry as retry
from backend.shot_identity import normalize_roster_names
from backend.storyboard_locked_pacing import _repair_windows

class StoryboardCapacityAndIdentity(unittest.TestCase):
    def test_capacity_conversation(self):
        rows=[dict(turn_ref=ref,text='word '*15) for ref in ['A','B']]
        table={t['turn_ref']:(t['turn_ref'],0,len(t['text'])) for t in rows}
        turns={t['turn_ref']:t for t in rows}
        parts=[dict(turn_ref=r,part_start=a,part_end=b) for r,a,b in table.values()]
        wins=choice.windows({'payload':{'required_dialogue':rows}},table,{r:[a,b] for r,a,b in table.values()})
        self.assertEqual([w['speech_refs'] for w in wins],[['A'],['B']])
        self.assertEqual(len(_repair_windows(parts,turns,{})),2)
        self.assertTrue(all(w['rough_spoken_seconds']<=w['natural_seconds']<=10 for w in wins))

    def payload(self,text='Stop! Amy, are you there?'):
        return dict(required_dialogue=[dict(text=text,voice_mode='spoken',speaker_ref='P2',source_paragraph_id='P1',turn_ref='T')],
                    person_roster=[dict(person_ref='P1',name='艾米·白',names_and_aliases=['艾米'])],
                    formal_scene_relationships={'episode':{'scenes':[dict(source_paragraph_ids=['P1'],people=[dict(person_ref='P1',presence_type='visible')])]}})
    def test_address_after_unbound(self):
        p=self.payload()
        sc.prepare_final_addresses(p,'艾米：女主，艾米·白（Amy White）')
        t=p['required_dialogue'][0]
        self.assertEqual(sc.source_listener_changes(t,p['person_roster']),{6:'P1'})
        self.assertTrue(sc.advance_listener({'T':None},t,dict(turn_ref='T',part_start=6,part_end=len(t['text']),addressee_ref='P1'),p['person_roster'],p))
        self.assertEqual(t['speaker_ref'],'P2')

    def test_mentions_not_addressed(self):
        for txt in ["Stop! It's Amy's fault.",'Stop! “Amy, wait!”','Stop! Amy talked to you.']:
            p=self.payload(txt)
            sc.prepare_final_addresses(p,'艾米：女主，艾米·白（Amy White）')
            self.assertFalse(sc.source_listener_changes(p['required_dialogue'][0],p['person_roster']))

    def test_collision_and_different_scene(self):
        for which in ('same','elsewhere','inner'):
            p=self.payload()
            if which=='same':
                p['person_roster'].append(dict(person_ref='P5',name='Amy'))
            if which=='elsewhere':
                p['formal_scene_relationships']['episode']['scenes']=[]
            if which=='inner':
                p['required_dialogue'][0]['voice_mode']='internal'
            sc.prepare_final_addresses(p,'艾米：女主，艾米·白（Amy White）')
            self.assertFalse(sc.source_listener_changes(p['required_dialogue'][0],p['person_roster']))

    def test_shorthand_only_local_visible_speaker(self):
        p={'person_roster':[dict(person_ref='P1',name='男助理'),dict(person_ref='P2',name='助理')]}
        def resolve(scope,speaking):
            return normalize_roster_names('助理走上前。',p,scene_scope=scope,visible={'P1'},speaking_people=speaking)
        self.assertEqual(resolve({'P1'},{'P1'}),'PERSON(P1)走上前。')
        self.assertNotIn('PERSON(P1)',resolve({'P1','P2'},{'P1'}))

    def test_unreadable_keeps_primary_reason(self):
        j=dict(kind='storyboard',stage='response_format',status='FAILED',raw='{"bad": 5',
               request=dict(payload={},storyboard_ordered_speech=True),error='第2段第1镜对白过密')
        self.assertIn('第2段第1镜',retry.correction(j))


    def test_real_turn_must_point_to_previous_speaker_in_same_scene(self):
        t=dict(turn_ref='T',speaker_ref='A',text='Please! You told me!',voice_mode='spoken',source_paragraph_id='C')
        p={'source_units':[dict(paragraph_id='A',kind='dialogue'),dict(paragraph_id='B',kind='action',text='他回头喊。'),
                           dict(paragraph_id='C',kind='dialogue',text='男子（回头）：Please! You told me!')],
           'required_dialogue':[dict(speaker_ref='B',source_paragraph_id='A',voice_mode='spoken'),t],
           'formal_scene_relationships':{'episode':{'scenes':[dict(source_paragraph_ids=['A','B','C'],
             people=[dict(person_ref=r,presence_type='visible') for r in 'ABC'])]}}}
        def follows(target):
            return sc.advance_listener({'T':None},t,dict(turn_ref='T',part_start=8,part_end=len(t['text']),addressee_ref=target),[],p)
        self.assertTrue(follows('B'))
        self.assertFalse(follows('C'))
        p['source_units'][1]['text']='他没有回头。'
        self.assertFalse(follows('B'))
