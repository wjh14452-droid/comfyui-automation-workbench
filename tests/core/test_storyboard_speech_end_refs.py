import unittest

from backend import storyboard_locked_pacing as pacing


class SpeechEndReferences(unittest.TestCase):
    def test_new_repair_takes_only_unused_parts_in_order(self):
        request={pacing.KEY:pacing.CONTRACT,'storyboard_ordered_speech':True,
                 'storyboard_group_speech_scope':'R52_STORYBOARD_GROUP_SPEECH_SCOPE_V1',
                 'timing_group_scope':[[0,1]],'lock_timing_delivery':True,
                 'payload':{'timing_repair_groups':[{'issues':[{'code':'COMPRESSED_DIALOGUE'}]}]}}
        self.assertEqual(pacing.install(request)[pacing.KEY],pacing.COUNT_CONTRACT)
        self.assertNotIn('speech_end_ref',pacing.rule(request))
        turns={key:{'turn_ref':key,'speaker_ref':key,'text':line}
               for key,line in (('A','答应我。'),('B','我答应。'))}
        parts=[{'turn_ref':key,'part_start':0,'part_end':len(turn['text']),
                'delivery':'source','voice_stage':'adult','voice_gender':'male'}
               for key,turn in turns.items()]
        group={'locked_dialogue_parts':parts}
        clips=[{'segment':{'shots':[{'speech_take':1},{'speech_take':0}]}},
               {'segment':{'shots':[{'speech_take':1}]}}]
        result=pacing._decode_group(clips,group,turns,legacy=False)
        self.assertEqual([s['dialogue'] for s in pacing._shots(result)],[[parts[0]],[],[parts[1]]])
        clips[-1]['segment']['shots'].append({'speech_take':1})
        with self.assertRaises(ValueError):
            pacing._decode_group(clips,group,turns,legacy=False)

    def test_group_ends_use_issued_refs_and_preserve_cross_segment_voice(self):
        turns = {
            'A': {'turn_ref': 'A', 'text': '答应我。', 'speaker_ref': 'FIRST'},
            'B': {'turn_ref': 'B', 'text': '我答应。', 'speaker_ref': 'SECOND'},
        }
        group = {'locked_dialogue_parts': [
            {'turn_ref': ref, 'part_start': 0, 'part_end': len(turn['text']),
             'delivery': 'source', 'voice_stage': 'adult', 'voice_gender': 'male',
             'addressee_ref': turns[other]['speaker_ref']}
            for ref, other, turn in (('A', 'B', turns['A']), ('B', 'A', turns['B']))
        ]}

        def decode(first, following):
            segments = [{'segment': {'shots': [
                {'speech_end_ref': ref} for ref in refs
            ]}} for refs in (first, following)]
            return list(pacing._shots(pacing._decode_group(
                segments, group, turns, legacy=False, anchors=True)))

        shots = decode(['S01', 'SILENT'], ['S02', 'SILENT'])
        self.assertEqual([shot['dialogue'] for shot in shots], [
            [group['locked_dialogue_parts'][0]], [], [group['locked_dialogue_parts'][1]], []])
        repeated_end = decode(['S01', 'S01'], ['S02', 'SILENT'])
        self.assertEqual(repeated_end, shots)
        for first, following in (
                (['S02', 'SILENT'], ['S01', 'SILENT']),
                (['S01', 'SILENT'], ['S03', 'SILENT']),
                (['S01', 'SILENT'], ['SILENT', 'SILENT']),
                ([1, 'SILENT'], ['S02', 'SILENT'])):
            with self.subTest(first=first, following=following), self.assertRaises(ValueError):
                decode(first, following)
