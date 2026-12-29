import unittest
from backend import storyboard_expansion as sp
from backend.source_content import bind_listeners

class ListenerAndScopeTests(unittest.TestCase):
    def normalize(self, value, *, visible=False, marker='OFFSCREEN(CHR_B)'):
        shot={'director_plan':marker,'visible_characters':[{'binding_ref':'BIND_B'}] if visible else []}
        return sp._normalize_nonvisual(value,shot,{'BIND_B':'CHR_B','BIND_C':'CHR_C'})

    def test_unseen_group_is_the_same_audio_source(self):
        line='Six members of BIND_B are heard gasping from the offscreen activity area.'
        self.assertEqual(self.normalize(line),(line.replace('BIND_B','OFFSCREEN(CHR_B)'),['BIND_B']))
        self.assertEqual(self.normalize("BIND_B is heard speaking off-camera.")[1],['BIND_B'])

    def test_audio_does_not_grant_a_new_identity(self):
        line='BIND_B can be heard laughing offscreen.'
        for marker in ('', 'OFFSCREEN(CHR_C)', 'OFFSCREEN(CHR_B) OFFSCREEN(BIND_B)'):
            self.assertEqual(self.normalize(line,marker=marker),(line,[]))
        self.assertEqual(self.normalize(line,visible=True),(line,[]))

    def test_partial_visibility_and_entrance_survive(self):
        for suffix in (' before she enters.', ', but her hand remains visible.', ' and walks in.', ' and appears.'):
            line='BIND_B is heard shouting from offscreen'+suffix
            self.assertEqual(self.normalize(line),(line,[]))

    def case(self, wider=False):
        units=[{'paragraph_id':t,'text':'对白'} for t in ('P','Q')]
        turns=[dict(turn_ref=t,source_turn_index=n,speaker_ref=s,source_paragraph_id=t,
                    text='Are you sure?',voice_mode='spoken') for n,(t,s) in enumerate([('P','CHR_B'),('Q','CHR_A')],1)]
        people=['CHR_A','CHR_B']+(['CHR_C'] if wider else [])
        visible=['BIND_A']+([] if wider else ['BIND_B'])
        scene=dict(scene_id='S',source_paragraph_ids=['P','Q'],people=[dict(person_ref=a) for a in people])
        payload=dict(required_dialogue=turns,source_units=units,
            formal_scene_relationships={'episode':{'scenes':[scene]}},
            visual_binding_directory=[dict(person_ref=x,binding_ref='BIND_'+x[-1]) for x in people])
        line=dict(turn_ref='Q',part_start=0,part_end=len(turns[1]['text']),delivery='source',addressee_ref='CHR_A')
        shot=dict(director_plan='OFFSCREEN(CHR_B)说完，他随后反问。' if wider else '两人对话，随后反问。',
                  visible_characters=[dict(binding_ref=b) for b in visible],source_paragraph_ids=['Q'],dialogue=[line])
        return dict(segments=[{'segment':{'shots':[shot]}}]),payload,shot,line

    def test_two_person_or_unique_preceding_offscreen_reply(self):
        for wider in (True,False):
            o,p,s,d=self.case(wider)
            self.assertEqual(bind_listeners(o,p)[0]['reason'],'direct_exchange')
            self.assertEqual(d['addressee_ref'],'CHR_B')
            self.assertEqual(d['turn_ref'],'Q')
            self.assertEqual(bind_listeners(o,p),[])

    def test_no_guess_on_mixed_group_or_unrelated_voice(self):
        for plan in ('随后反问。','OFFSCREEN(CHR_C)随后反问。','OFFSCREEN(CHR_B) OFFSCREEN(CHR_C)随后反问。'):
            o,p,s,d=self.case(True)
            s['director_plan']=plan
            self.assertEqual(bind_listeners(o,p),[])
            self.assertEqual(d['addressee_ref'],'CHR_A')

    def test_own_thoughts_calls_and_delivery_do_not_change(self):
        for word in ('对自己','录音','自语','电话','内心','旁白'):
            o,p,s,d=self.case()
            s['director_plan']+=word
            self.assertEqual(bind_listeners(o,p),[])
        o,p,s,d=self.case()
        d['delivery']='off_screen'
        self.assertEqual(bind_listeners(o,p),[])

    def test_no_inference_from_another_scene(self):
        o,p,s,d=self.case()
        p['formal_scene_relationships']['episode']['scenes'][0]['source_paragraph_ids']=['Q']
        self.assertEqual(bind_listeners(o,p),[])
