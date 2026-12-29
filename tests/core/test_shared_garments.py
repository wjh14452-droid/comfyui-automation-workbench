import unittest

from backend.catalog_wardrobe import _event_options, _event_scenes
from backend.missing_look import _source_blocks


def wearer(key, name, **meta):
    return dict(asset_type='CHARACTER', asset_id=key, name=name, definition={'source_name':name, **meta})


class SharedGarmentTests(unittest.TestCase):
    def candidates(self, text):
        source = [{'episode_id':'EP001','draft':{'blocks':[
            {'id':'P000001','kind':'scene','text':'1-1 大厅 日 内'},
            {'id':'P000002','kind':'context','text':'人物：Amy、Eli、Leon、阿蓝、小安、Milo'},
            {'id':'P000003','kind':'action','text':text}]}}]
        people = [wearer('A','Amy'),wearer('B','Eli'),wearer('C','Leon'),wearer('D','阿蓝'),wearer('E','小安'),
                  wearer('F','Amy（兽形）',source_character_ref='A',source_name='Amy',visual_form='wolf'),
                  wearer('G','Milo（兽形）',source_character_ref='Z',source_name='Milo',visual_form='animal')]
        per_cue = {}
        _event_options(_event_scenes(source)[0],_source_blocks(source),people,per_cue=per_cue)
        return per_cue.get('EP001:P000003',set())

    def test_compound_subjects(self):
        for text,want in [
            ('▲Amy与Eli身着婚礼华服，面对面站立。',{'A','B'}),
            ('▲Amy、Eli以及Leon都穿着婚礼华服。',{'A','B','C'}),
            ('▲阿蓝和小安两人均身着婚礼华服。',{'D','E'}),
            ('▲Amy and Eli are wearing wedding gowns.',{'A','B'}),
        ]:
            with self.subTest(text=text):self.assertEqual(self.candidates(text),want)

    def test_other_actor_not_a_wearer(self):
        for text in ('▲Amy看向Eli，Leon身着婚礼华服。','▲Amy和Eli看向身穿婚礼华服的Leon。',
                     '▲Amy走向Eli，Leon穿着婚礼华服走出。','▲Amy看向Leon身着婚礼华服的照片。'):
            with self.subTest(text=text):self.assertEqual(self.candidates(text),{'C'})

    def test_no_transfer_to_wolf(self):
        self.assertEqual(self.candidates('▲Amy穿着婚礼华服。'),{'A'})
        self.assertEqual(self.candidates('▲Milo穿着婚礼华服。'),set())


class NamedWeddingEvidenceTests(unittest.TestCase):
    def cues(self,text,kind='action',extra=None):
        from backend.relationship_look_continuity import wardrobe_cues
        people=[wearer('A','Amy'),wearer('B','Eli'),wearer('C','Leon'),
                wearer('F','Amy（兽形）',source_character_ref='A',source_name='Amy',visual_form='wolf')]
        if extra:people.append(extra)
        sources=[dict(episode_id='EP001', draft={'blocks':[dict(id='P001',kind=kind,text=text)]})]
        return [(r['person_ref'],r['garment']) for r in wardrobe_cues(sources,people).get('EP001',[])]

    def test_two_wearers_share_one_predicate(self):
        self.assertEqual(self.cues('▲Amy和Eli身着婚礼华服，正在彩排。'),[('A','婚礼华服'),('B','婚礼华服')])
        self.assertEqual(self.cues('▲Leon、Amy及Eli都穿着婚礼礼服。'),[('C','婚礼礼服'),('A','婚礼礼服'),('B','婚礼礼服')])

    def test_young_wearer(self):
        self.assertEqual(self.cues('▲Amy穿着小花童礼服，正在整理衣领。'),[('A','小花童礼服')])
        self.assertEqual(self.cues('△Eli换上了一套花童装。'),[('B','花童装')])

    def test_mention_is_not_clothing_evidence(self):
        for text in ['▲Amy手捧花童礼服。','▲Amy看向身着婚礼华服的Eli。','▲Amy与Eli出席婚礼。',
                     '▲Amy看着Eli穿着花童装的照片。','▲Amy穿着婚礼华服的照片被扔掉。',
                     '▲Amy准备穿上婚礼华服。','▲Amy和Eli并未穿着婚礼华服。','▲Amy没穿花童装。']:
            with self.subTest(text=text):self.assertEqual(self.cues(text),[])
        self.assertEqual(self.cues('Amy身着婚礼华服。','dialogue'),[])
        self.assertEqual(self.cues('▲Amy身着婚礼华服。',extra=wearer('Z','Amy')),[])

    def test_explicit_outfit_gaps_close_independently(self):
        from backend.relationship_look_continuity import apply
        people = [wearer('A','Amy'),wearer('B','Eli'),wearer('C','Leon')]
        def look(a,slot,n,ref):
            return dict(asset_type='LOOK',asset_id='L_'+a+'_'+slot,parent_asset_id=a,name=n,
                        definition=dict(look_slot=slot,wardrobe_base=n),evidence=['EP001:'+ref])
        for a in ('A','B','C'):people.append(look(a,'LOOK_A','日常短上衣','P000001'))
        w='SPECIAL_WEDDING'
        people.append(look('B',w,'白色礼服','P000002'))
        items=[('P000002','▲Amy与Eli身着婚礼华服。','AB'),('P000003','▲Leon穿着小花童礼服。','C')]
        sources=[dict(episode_id='EP001',draft={'blocks':[dict(id=p,text=t,kind='action') for p,t,owners in items]})]
        def project():
            scenes=[dict(scene_id='EP001_SC%03d'%i,time_layer='PRESENT',location_refs=['LOC_001'],
                         source_paragraph_ids=[p],people=[dict(person_ref=a,presence_type='visible',
                         look_refs=['L_'+a+'_LOOK_A']) for a in actors]) for i,(p,t,actors) in enumerate(items,1)]
            ep=dict(scenes=scenes,unresolved=[])
            apply({'episodes':{'EP001':ep}},sources,people)
            return {(g['target_ref'],g['source_evidence_ids'][0]) for g in ep['unresolved']}, {
                p['person_ref']:p['look_refs'] for sc in scenes for p in sc['people']}
        gaps,refs=project()
        self.assertEqual(gaps,{('A','P000002'),('C','P000003')})
        self.assertEqual(refs,{'A':[],'B':['L_B_'+w],'C':[]})
        people.extend([look('A',w,'婚礼礼服','P000002'),look('C',w,'白色花童礼服','P000003')])
        gaps,refs=project()
        self.assertEqual(gaps,set())
        self.assertEqual(refs,{a:['L_'+a+'_'+w] for a in 'ABC'})
