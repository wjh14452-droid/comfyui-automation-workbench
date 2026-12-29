"""Episode-independent probes for the scene -> shot -> prompt path."""
import copy
import unittest
from backend import scene_continuity as story, shot_wardrobe_state as state
from backend import storyboard_scene_scope as scopes, scene_look_integrity as check
from backend import source_content, shot_identity, speaker_voice_gender, shot_text_literals


def member(person='hero', looks=('old',), rule=''):
    return dict(person_ref=person, look_refs=list(looks), location_refs=['place'],
                presence_type='visible', presence_rule=rule)


def section(ids, actor=None, *, layer='PRESENT'):
    return dict(scene_id='SC'+str(ids[0]), source_paragraph_ids=ids, location_refs=['place'],
                place='平台', prop_refs=[], time_layer=layer, people=[actor or member()])


def action(num, text, kind='action'):
    return dict(id='P%06d'%num, text=text, kind=kind)


def corridor(label,desc):
    return dict(asset_type='LOCATION', name=label, definition={'entity_kind':'INTERIOR_CORRIDOR',
                'source_space_mode':'内','description':desc,'source_name':label})


class SceneChange(unittest.TestCase):
    def setUp(self):
        self.place={'place':{'name':'山庄公馆平台','asset_type':'LOCATION'}}
        self.place['safe']=corridor('山庄公馆二楼走廊','公馆室内走廊')
        self.place['room']=corridor('山庄公馆门外走廊','卧室门外的走廊')
        self.place['wrong']=corridor('西门酒店走廊','走廊')
        self.rows=[action(1,'▲闪回开始。'),action(2,'▲小许记忆中，走廊里，朋友叫住小许。'),action(3,'▲闪回结束。')]
        self.scene=section([r['id'] for r in self.rows],layer='FLASHBACK')

    def run_recall(self):
        return story.reconcile([('EP001',self.scene,self.rows)],self.place,{})

    def test_memory_with_markers_changes_only_the_physical_space(self):
        events=self.run_recall()
        self.assertEqual(events[0]['source_paragraph_ids'],['P000002'])
        self.assertEqual(self.scene['location_refs'],['safe'])
        self.assertEqual(self.scene['people'][0]['location_refs'],['safe'])
        self.assertEqual(self.scene['people'][0]['look_refs'],['old'])
        self.assertFalse(self.run_recall())

    def test_no_guess_between_equally_valid_passages(self):
        self.place['duplicate']=corridor('山庄公馆一楼走廊','公馆室内走廊')
        self.assertFalse(self.run_recall())

    def test_unrelated_place_is_not_an_establishment(self):
        self.place.pop('safe')
        self.assertFalse(self.run_recall())

    def test_mentioned_room_and_later_return_are_not_relocated(self):
        self.rows[1]=action(2,'小许说起记忆中，走廊里，小张叫住过他。','dialogue')
        self.assertFalse(self.run_recall())
        self.rows[1]=action(2,'▲小许记忆中，望向走廊里的挂钟。')
        self.assertFalse(self.run_recall())
        self.scene['time_layer']='PRESENT'
        self.rows[1]=action(2,'▲小许记忆中，走廊里，小张叫住过他。')
        self.assertFalse(self.run_recall())

    def test_explicit_location_evidence_has_priority(self):
        self.scene['location_evidence']=[{'location_ref':'place'}]
        self.assertFalse(self.run_recall())

    def test_first_outfit_is_preserved_until_the_actual_change(self):
        catalog={ref:dict(asset_id=ref,asset_type='LOOK',parent_asset_id='hero',definition={})
                for ref in ['old','new']}
        a=member(looks=('new',),rule='承接前场')
        s=section(['P000002','P000003'],a)
        path=[('EP008',section(['P000001']),[action(1,'小许点头。')]),
              ('EP008',s,[action(2,'小许推开房门。'),action(3,'小许换上礼服。')])]
        changes=story.reconcile(path,catalog,{'hero':{'小许'}})
        self.assertEqual(changes[0]['reason'],'source_outfit_boundary')
        self.assertEqual(a['look_refs'],['old','new'])
        self.assertIn('换装界点[P000003]',a['presence_rule'])
        self.assertFalse(story.reconcile(path,catalog,{'hero':{'小许'}}))

    def test_expression_or_phone_is_not_a_change_of_clothing(self):
        for line in ('金晨换上一副笑容。','金晨换了一部手机。','小许换好座位。'):
            self.assertFalse(story._outfit_change(line))
        self.assertTrue(story._outfit_change('金晨换上晚礼服。'))

    def test_other_person_or_intention_does_not_change_clothing(self):
        for text in ['小许想要换上礼服。','小许催促金晨换上礼服。','小许看着金晨换好礼服。']:
            self.assertFalse(list(story._person_action(text,{'小许'},{'金晨'})))

    def test_shot_choices_follow_the_same_boundaries_as_save(self):
        a=member(looks=('old','new'),rule='换装界点[P000003]。')
        a['binding_refs']=['BIND_before','BIND_after']
        sc=section(['P000002','P000003','P000004'],a)
        bindings=[dict(binding_ref=x,person_ref='hero',character_id='hero',look_ref=y)
                  for x,y in zip(a['binding_refs'],a['look_refs'])]
        payload=dict(formal_scene_relationships={'episode':{'scenes':[sc]}},
                     locked_scene_cast_ids=[sc['scene_id']],shot_identity_policy=shot_identity.POLICY,
                     source_units=[dict(paragraph_id=i,kind='action') for i in sc['source_paragraph_ids']],
                     visual_binding_directory=bindings)
        req={'payload':payload,scopes.KEY:scopes.CONTRACT}
        self.assertEqual(scopes.scopes(req)[0]['look_paragraphs'],
                         {'BIND_before':['P000002'],'BIND_after':['P000003','P000004']})
        line={'speaker_ref':'hero','text':'BIND_after'}
        shot=dict(scene_ref='place',source_paragraph_ids=['P000002'],director_plan='BIND_after steps out.',
                  visible_characters=[{'binding_ref':'BIND_after'}],dialogue=[copy.deepcopy(line)])
        wire={'segments':[{'shots':[shot]}]}
        self.assertEqual(len(check.issues(wire,req)),1)
        self.assertEqual(len(check.resolve_locked_looks(wire,req)),1)
        self.assertEqual(shot['director_plan'],'BIND_before steps out.')
        self.assertEqual(shot['dialogue'],[line])
        self.assertFalse(check.issues(wire,req))
        shot['source_paragraph_ids']=['P000004']
        self.assertEqual(check.resolve_locked_looks(wire,req)[0]['after'],'BIND_after')
        self.assertFalse(check.issues(wire,req))


class StateAndIdentity(unittest.TestCase):
    def setUp(self):
        self.person=member('donor',rule='P000002脱下大衣递给小许，保持本人的内搭。')
        self.scene=section(['P000001','P000002','P000003','P000004','P000005'],self.person)
        self.scene['people'].append(member('wearer',rule='P000002起肩上披着转交的大衣，保持原内搭。'))
        self.p={'relationships':{'episodes':{'EP001':{'scenes':[self.scene]}}}}
        self.src={'source_units':[{'paragraph_id':p,'kind':'action','text':v} for p,v in
                  zip(self.scene['source_paragraph_ids'],['看表。','脱下大衣披在小许肩上。','抬眼。','取回大衣。','离开。'])]}

    def test_transition_and_reversal_are_not_duplicated(self):
        d=state.timeline(self.p,'EP001',self.src)
        self.assertEqual(d,{('P000003','place','donor'):['off'],('P000003','place','wearer'):['on']})

    def test_inherited_removal_not_erased_without_a_new_action(self):
        for hint in ('沿用前场未披回大衣的内搭状态。','沿用脱下大衣后的内搭状态。','仍未穿大衣。'):
            self.person['presence_rule']=hint
            d=state.timeline(self.p,'EP001',{})
            self.assertEqual(d[('P000001','place','donor')],['off'])

    def test_do_not_invent_action_while_holding_a_garment(self):
        for note in ['捡起对方的大衣交给侍者。','打算脱下外套。','看着别人披上大衣。','披回外套。','摘下面具。']:
            self.assertFalse(state._facts(note))
        self.assertEqual(state._facts('仍戴着半脸面具和手套。'),('mask','gloves'))
        self.assertEqual(state._facts('仍披着小许脱下的大衣。'),('on',))

    def test_only_the_current_visible_binding_gets_a_note(self):
        d=state.timeline(self.p,'EP001',self.src)
        plan=dict(shots=[dict(scene_ref=loc,source_paragraph_ids=['P000003'],
                    visible_characters=[dict(binding_ref='BIND_visible')]) for loc in ['place','elsewhere']])
        hints=state.hints(d,plan,[dict(binding_ref='BIND_visible',person_ref='wearer')])
        self.assertEqual(hints,{'1':{'BIND_visible':['on']}})
        output={'shots':[{'shot_index':k,'video_direction':'BIND_visible looks up.'} for k in [1,2]]}
        state.apply(output,hints,plan);state.apply(output,hints,plan)
        self.assertEqual(output['shots'][0]['video_direction'].count('outer layer'),1)
        self.assertEqual(output['shots'][1]['video_direction'],'BIND_visible looks up.')

    def test_duty_title_is_bound_in_this_scene_only(self):
        payload={'formal_scene_relationships':{'episode':{'scenes':[self.scene]}},
                 'person_roster':[dict(person_ref=k,name='保镖') for k in ['donor','other']]}
        line=dict(source_paragraph_id='P000001',speaker_ref='wearer')
        self.assertEqual(source_content._listener_in_scene('保镖',line,payload),{'person_ref':'donor'})
        self.scene['people'].append(member('other'))
        self.assertEqual(source_content._listener_in_scene('保镖',line,payload),{'group':True})
        self.assertIsNone(source_content._listener_in_scene('小许',line,payload))

    def test_vocative_is_not_a_third_party_reference(self):
        self.assertTrue(source_content._appositive('David, the man you loved, ran away.',0))
        self.assertFalse(source_content._appositive('David, please stay.',0))
        self.assertFalse(source_content._appositive('小许，你喜欢下雨吗？',0))
        self.assertTrue(source_content._appositive('小许，你喜欢的那个人，已经走了。',0))

    def test_physical_text_but_not_speech(self):
        labels=shot_text_literals._literals('▲他的手机响了。他低头看，一行字“明天出发。”','P000003','EP001')
        self.assertEqual([t['text'] for t in labels],['明天出发。'])
        self.assertFalse(shot_text_literals._literals('他拿起手机，回答“明天出发。”','P000003','EP001'))

    def test_voice_owner_not_occupational_stereotype(self):
        read=speaker_voice_gender._declared_subject
        self.assertEqual(read('Adult male private doctor, standing.',''),'male')
        self.assertEqual(read('Adult female guard, standing.',''),'female')
        self.assertIsNone(read('A private doctor in a blue coat.',''))
        self.assertIsNone(read('Adult male doctor disguised as a woman.',''))
