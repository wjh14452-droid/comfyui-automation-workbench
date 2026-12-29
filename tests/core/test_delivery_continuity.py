"""Source-owned continuity regressions from full episode replays."""
from copy import deepcopy
from unittest import TestCase
from backend import shot_identity, shot_text_literals, dialogue_continuation as continuity
from backend import storyboard_repair, storyboard_expansion, speaker_voice_gender
from backend.relationship_look_continuity import _named_return, _base_for_transition
from backend.video_model_prompt import attach_costume_directions


class DeliveryAndCasting(TestCase):
    def test_collective_voice_id_is_not_a_missing_portrait(self):
        people=[dict(binding_ref='BIND_'+k,person_ref=k) for k in 'ABCL']
        group={'T':['A','B','C']}
        payload=dict(shot_identity_policy=shot_identity.POLICY,visual_binding_directory=people,
                     collective_speakers=group,required_dialogue=[dict(turn_ref='T',speaker_ref='SPK_all',
                     voice_mode='spoken',allowed_delivery=['source','off_screen'])])
        for active,listener,expected in [('ABCL','L','source'),('AB','L','off_screen'),('ABCL','C','off_screen')]:
            line=dict(turn_ref='T',delivery='off_screen',addressee_ref=listener)
            h=dict(director_plan='Day, the delegates face the guest.',dialogue=[line],visible_characters=[
                {'binding_ref':'BIND_'+k} for k in active],scene_ref='LOC')
            obj={'segments':[{'shots':[h]}]}
            shot_identity.compile_plan(obj,{'payload':payload})
            self.assertEqual(line['delivery'],expected)
            members=storyboard_expansion._visible_chorus({'bindings':people,'plan':obj['segments'][0]},group)
            self.assertEqual(members,group if expected=='source' else {})

    def test_advance_only_proven_continuation(self):
        def shot(start,end,note,visible,lines):
            return dict(start=start,end=end,scene_ref='LOC',source_paragraph_ids=['P1'],
                        visible_characters=[{'binding_ref':'B'}] if visible else [],
                        director_plan='夜晚，'+note,dialogue=lines)
        a=dict(turn_ref='T',part_start=0,part_end=5,delivery='source',addressee_ref='Y')
        b=dict(a,part_start=5,part_end=10,delivery='off_screen')
        inp=[{'shots':[shot(0,10,'向对方发问',True,[a])]},
             {'shots':[shot(0,5.8,'追问对方',True,[]),shot(5.8,10,'听者反应',False,[b])]}]
        def run(rows,mode='spoken'):
            return continuity.resume_at_opening(rows,{'T':dict(speaker_ref='X',voice_mode=mode,
                text='How? Why!?',source_paragraph_id='P1')},{'B':{'person_ref':'X'}})
        self.assertFalse(run(deepcopy(inp),'internal'))
        for key,value in [('scene_ref','NEW'),('visible_characters',[]),('source_paragraph_ids',[]),
                          ('director_plan','夜晚，沉默片刻后才继续追问')]:
            negative=deepcopy(inp)
            negative[1]['shots'][0][key]=value
            self.assertFalse(run(negative))
        self.assertEqual(len(run(inp)),1)
        self.assertEqual(inp[1]['shots'][0]['dialogue'],[dict(b,delivery='source')])
        self.assertEqual(inp[1]['shots'][1]['dialogue'],[])
        self.assertFalse(run(inp))

    def test_rounding_preserves_full_ten_seconds_and_reserved_reaction(self):
        rows=[{'start':0,'end':2.7},{'start':2.7,'end':8.65},{'start':8.65,'end':10}]
        estimate=[(0,8,2.36),(0,19,5.73),(0,0,0)]
        self.assertEqual(storyboard_repair.comfortable_cuts(rows,estimate),[2.67,9])
        self.assertFalse(storyboard_repair.comfortable_cuts(rows,estimate))
        rows[0]['dialogue']=[{'start':.1,'end':1.8}]
        self.assertFalse(storyboard_repair.comfortable_cuts(rows,[(0,10,2.94),(0,11,3.3),(0,0,0)]))

    def test_missing_casting_cannot_cross_speaker_or_age(self):
        voices=[dict(speaker_ref='CHR_22',stage_id='adult',gender='male'),
                dict(speaker_ref='CHR_22',stage_id='adult',gender='unknown'),
                dict(speaker_ref='CHR_22',stage_id='child',gender='female')]
        s=speaker_voice_gender.episode_cast([{'_voice_details':voices}])
        self.assertEqual(s,{'CHR_22:adult':'male','CHR_22:child':'female'})
        s=speaker_voice_gender.episode_cast([{'_voice_details':voices+[dict(voices[0],gender='female')]}])
        self.assertNotIn('CHR_22:adult',s)

    def test_real_lettering_not_dialogue(self):
        cases=[('纸页中段加粗的英文条款上：“BEFORE”与“AFTER”。',['BEFORE','AFTER']),
               ('倒计时跳到：“00:07”。',['00:07']),
               ('电子“滴答”声响，数字跳到“00:58”。',['00:58']),
               ('画面中他问：“Ready?”。',[]),
               ('屏幕旁边他低声说道：“Ready?”。',[]),
               ('在单子上工整地写下英文：“TUESDAY”，在底部签下英文名“Pat”。',['TUESDAY','Pat'])]
        for line,words in cases:
            self.assertEqual([r['text']for r in shot_text_literals._literals(line,'P1','EP001')],words)

    def test_scoped_clothing_does_not_leak(self):
        wire=dict(image_directory=[dict(asset_id='A',asset_type='LOOK',tag='<Picture 1>',
                parent_character_id='C',candidate_id='ID',matching_binding_refs=['B'])],
                execution_instructions=['exec'])
        project={'video_reference_directions':{'looks':{'A':dict(episode_ids=['EP005'],segment_ids=['SEG0001'],
                 sha256='same',person_ref='C',direction='Wears a black suit.')}}}
        for e,s,sha,owner,ok in [('EP005','SEG0001','same','C',True),('EP004','SEG0001','same','C',False),
                                ('EP005','SEG0002','same','C',False),('EP005','SEG0001','changed','C',False),
                                ('EP005','SEG0001','same','X',False)]:
            w=deepcopy(wire)
            attach_costume_directions(w,project,[dict(asset_id='A',candidate_id='ID',sha256=sha)],
                          [dict(person_ref=owner,binding_ref='B',look_ref='A')],episode_id=e,segment_id=s)
            self.assertEqual('costume_directions'in w,ok)

    def test_no_special_costume_for_visitors(self):
        base=dict(asset_id='A',asset_type='LOOK',parent_asset_id='C',name='黑衬衫',definition={})
        target=dict(asset_id='B',asset_type='LOOK',parent_asset_id='C',name='术后病号服',
            definition=dict(look_slot='SOURCE_SCENE',usage_rules={'episode_ids':['EP051']}))
        prior=dict(episode_id='EP040',scene={'time_layer':'PRESENT'},rows=[dict(kind='action',text='阿明跑到病房门口。')])
        now=dict(episode_id='EP040',scene={'time_layer':'PRESENT'},rows=[dict(kind='action',text='阿明推门走到病床边。')])
        def test():
            return _base_for_transition(prior,now,dict(person_ref='C',look_refs=['B']),dict(look_refs=['A']),
                                         {'A':base,'B':target},{'阿明'},{'A'})
        self.assertEqual(test(),'visitor_keeps_outfit')
        now['rows'][0]['text']='阿明穿着病号服走到病床边。'
        self.assertIsNone(test())
        now['scene']['time_layer']='FLASHBACK'
        now['rows'][0]['text']='阿明推门走到病床边。'
        self.assertIsNone(test())

    def test_return_requires_unique_garment_and_own_name(self):
        a=dict(asset_id='A',name='深色工装',definition={'wardrobe_base':'深色上衣和工装长裤'})
        text='▲回到后厅，阿兰已换回便于行动的深色工装裤。'
        self.assertEqual(_named_return(text,{'阿兰'},[a]),'A')
        self.assertIsNone(_named_return(text,{'阿明'},[a]))
        self.assertIsNone(_named_return(text,{'阿兰'},[a,dict(a,asset_id='B')]))
