import unittest

from backend import shot_text_literals
from backend.source_content import bind_listeners, source_listener_changes
from backend.storyboard_repair import dialogue_identity_issues
from backend.storyboard_locked_pacing import range_locked_parts


class SourceDirectionTests(unittest.TestCase):
    def _cast_call(self, *, text='Wait! Amy!', extra='', visible=True, mode='spoken', **changes):
        from backend.source_content import prepare_final_addresses
        turn = dict(turn_ref='T', text=text, voice_mode=mode, source_paragraph_id='P', speaker_ref='S', **changes)
        roster = [dict(person_ref='A', name='艾米·怀特', names_and_aliases=['艾米']),
                  dict(person_ref='S', name='大卫'), dict(person_ref='G', name='保镖')]
        scene = dict(source_paragraph_ids=['P'], people=[dict(person_ref='A',
                     presence_type='visible' if visible else 'mentioned')])
        payload = dict(required_dialogue=[turn], person_roster=roster,
                       formal_scene_relationships=dict(episode=dict(scenes=[scene])))
        prepare_final_addresses(payload, '艾米：女主，艾米·怀特（Amy White），主持人。\n'+extra)
        return payload, turn

    def test_final_name_redirects_only_the_vocative(self):
        from backend.source_content import advance_listener
        payload, turn = self._cast_call()
        lines = [dict(turn_ref='T', part_start=a, part_end=b, addressee_ref=who, delivery='source')
                 for a,b,who in [(0,6,'G'),(6,10,'A')]]
        candidate = dict(segments=[dict(shots=[dict(dialogue=lines)])])
        self.assertEqual(dialogue_identity_issues(candidate,payload), [])
        self.assertEqual(turn['speaker_ref'],'S')
        self.assertEqual(source_listener_changes(turn,payload['person_roster']),{6:'A'})
        self.assertFalse(advance_listener({'T':'G'},turn,dict(lines[1],addressee_ref='S'),payload['person_roster'],payload))
        self.assertFalse(advance_listener({'T':'G'},turn,dict(lines[1],part_start=3),payload['person_roster'],payload))

    def test_final_call_excludes_ambiguous_names_quotes_mentions_and_fixed_targets(self):
        for case in [dict(text='Wait! Tell Amy!'), dict(text='Wait! "Amy!"'), dict(mode='internal'),
                     dict(text='She meant Amy!'), dict(text='Wait! Tim!'), dict(visible=False),
                     dict(source_listener={'person_ref':'G'}),dict(ambiguous_os=True),
                     dict(extra='另一人：同事，艾米·格林（Amy Green）。')]:
            with self.subTest(**case):
                _, turn = self._cast_call(**case)
                self.assertNotIn('final_address',turn)

    def test_speaker_turns_to_a_second_listener(self):
        text = '林老师，请坐！副校长，请您看看。我们继续。'
        speaker = {'turn_ref':'T','speaker_ref':'P0','text':text,'voice_mode':'spoken','allowed_delivery':['source']}
        roster = [{'name':'林老师','person_ref':'P1'}, {'name':'副校长','person_ref':'P2'}]
        payload = {'required_dialogue':[speaker], 'person_roster':roster}
        edges = [0,text.index('副校长'),text.index('我们'),len(text)]
        lines = [dict(turn_ref='T',part_start=a,part_end=b,delivery='source',addressee_ref=None)
                 for a,b in zip(edges,edges[1:])]
        rows = [{'segment':{'shots':[{'dialogue':[line]}]}} for line in lines]
        candidate = {'segments':rows}
        bind_listeners(candidate,payload)
        self.assertEqual([line['addressee_ref'] for line in lines], ['P1','P2','P2'])
        self.assertEqual(dialogue_identity_issues(candidate,payload),[])
        part = {k:lines[1][k] for k in ('turn_ref','part_start','part_end')}
        self.assertEqual(range_locked_parts(payload,rows,1,2,[part])[0]['addressee_ref'],'P2')
        for bad in ('林老师，你听说副校长了吗？','林老师，请坐！她说：“副校长，请您看看。”'):
            self.assertFalse(source_listener_changes(dict(speaker,text=bad),roster))
        self.assertFalse(source_listener_changes(speaker,roster+[{'name':'副校长','person_ref':'P3'}]))
        self.assertFalse(source_listener_changes(dict(speaker,voice_mode='internal'),roster))

    def test_directed_turn_needs_two_distinct_source_cues_in_the_same_scene(self):
        text = "Tom! I promise! Madam! Please hear me!"
        cut = text.index('Madam')
        turn = dict(turn_ref='T',source_paragraph_id='D',speaker_ref='P0',text=text,voice_mode='spoken')
        roster = [dict(person_ref=ref,name=name) for ref,name in [('P0','安娜'),('P1','汤姆'),('P2','丽莎')]]
        scene = dict(source_paragraph_ids=['A','D'],people=[
            dict(person_ref=p['person_ref'],presence_type='visible') for p in roster])
        action = dict(paragraph_id='A',kind='action',text='安娜先朝汤姆尖叫，随即看到门外的丽莎，哭喊着转向她。')
        payload = dict(required_dialogue=[turn],person_roster=roster,source_units=[action,dict(paragraph_id='D')],
                       formal_scene_relationships=dict(episode=dict(scenes=[scene])))
        lines = [dict(turn_ref='T',part_start=a,part_end=b,addressee_ref=ref,delivery='source')
                 for a,b,ref in [(0,cut,'P1'),(cut,len(text),'P2')]]
        rows = [dict(segment=dict(shots=[dict(dialogue=[line])])) for line in lines]
        def rejected():
            return bool(dialogue_identity_issues(dict(segments=rows),payload))
        self.assertFalse(rejected())
        self.assertEqual(range_locked_parts(payload,rows,1,2,[dict(turn_ref='T',part_start=cut,part_end=len(text))])[0]['addressee_ref'],'P2')
        lines[-1]['part_start'] = text.index('Please')
        self.assertTrue(rejected())
        lines[-1]['part_start'] = cut
        scene['source_paragraph_ids'] = ['D']
        self.assertTrue(rejected())
        scene['source_paragraph_ids'] = ['A','D']
        action['text']='安娜先朝汤姆尖叫，随即看到门外的丽莎。'
        self.assertTrue(rejected())
        action['text']='安娜先朝汤姆尖叫，随后转向丽莎。'
        self.assertFalse(rejected())
        turn['voice_mode']='internal'
        self.assertTrue(rejected())

    def test_only_physical_result_is_issued(self):
        for source, expected in [('目光落在最后一栏“登记地：江城”几个大字上。','登记地：江城'),
                                 ('仪器“滴”地响起，屏幕上跳出最终鉴定结果：亲子关系概率——99.99%！','亲子关系概率——99.99%！')]:
            rows=shot_text_literals._literals(source,'P1','EP001')
            self.assertEqual([r['text'] for r in rows],[expected])
            direction,note=shot_text_literals.render('{{TEXT_1}}',[dict(rows[0],id='TEXT_1')])
            self.assertIn(expected,direction)
            self.assertIn('do not read it aloud',note)
        for text in ('他拿着报告说：“登记地：江城”。','屏幕上显示检测结果：他往后退了一步。'):
            self.assertFalse(shot_text_literals._literals(text,'P1','EP001'))

