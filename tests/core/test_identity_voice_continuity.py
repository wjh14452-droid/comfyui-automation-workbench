"""Voice fallback is a render-only projection. No asset, speaker or recording is recast."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from backend import character_audio, native, speaker_voice_gender as sv


def fixture(ref='CHR_A', look='LOOK_A', gender='male', stage='adult', **changes):
    owner = dict(asset_type='CHARACTER', asset_id=ref, name='秘书', definition={})
    costume = dict(asset_type='LOOK', asset_id=look, parent_asset_id=ref, definition={})
    catalog = {ref:owner, look:costume}
    source = dict(speaker_ref=ref, speaker='秘书', turn_ref='T', source_paragraph_id='P1', voice_mode='spoken')
    binding = dict(binding_ref='B', person_ref=ref, look_ref=look)
    payload = dict(required_dialogue=[source],visual_binding_directory=[binding])
    part = dict(turn_ref='T',delivery='source',voice_gender=gender,voice_stage=stage,voice_evidence_ref='P1')
    part.update(changes)
    shot = dict(dialogue=[part],visible_characters=[dict(binding_ref='B')])
    technical = dict(segments=[dict(segment=dict(shots=[shot]))])
    return catalog,dict(technical=technical,confirmed_version='current'),payload


def candidate(catalog, facts, speaker='CHR_A', stage='adult', look='LOOK_A', refs=(), **kwargs):
    voice = dict(turn_ref='T2',speaker_ref=speaker,gender='unknown',stage_id=stage,evidence_ref='')
    line = dict(voice_mode='spoken',turn_ref='T2',speaker_ref=speaker,delivery='source')
    line.update(kwargs)
    return sv.for_submission({},catalog,[line],[voice],refs,series_casting=facts,look_refs={speaker:look})[0]


class SpeakerEvidence(TestCase):
    def test_complete_cast_is_built_in_the_existing_pass(self):
        people,board,payload=fixture()
        project={'id':'P','episodes':[{'id':'E1'},{'id':'E2'}],'assets':list(people.values()),
                 'draft':{'confirmed_version':'current'},'storyboards':{'E1':board,'E2':dict(board,input_stale=True)}}
        before=deepcopy(project)
        other=deepcopy(board)
        other['technical']['segments'][0]['segment']['shots'][0]['dialogue'][0]['voice_gender']='female'
        project['storyboards']['E2']=dict(other,input_stale=True)
        facts={}
        with patch.object(native,'storyboard_batch',return_value={}), patch.object(
                native,'storyboard_request',return_value={'payload':payload}) as call:
            self.assertEqual(character_audio.speakers(project,voice_cast=facts)['CHR_A'],'秘书')
            self.assertEqual(call.call_count,2)
        self.assertEqual(project['storyboards']['E1'],before['storyboards']['E1'])
        self.assertEqual(candidate(people,facts)['gender'],'male')
        self.assertEqual(candidate(people,facts,voice_mode='internal')['gender'],'male')
        self.assertEqual(candidate(people,facts,delivery='off_screen')['gender'],'male')

    def test_same_look_can_recover_age_without_changing_recording_key(self):
        people,board,payload=fixture()
        facts={}
        sv.collect_cast(facts,board,payload,people)
        got=candidate(people,facts,stage='unknown')
        self.assertEqual((got['synthesis_stage'],got['gender'],got['stage_id']),('adult','male','unknown'))
        self.assertEqual(candidate(people,facts,stage='unknown',voice_mode='internal')['gender'],'unknown')
        self.assertEqual(candidate(people,facts,stage='unknown',look='LOOK_CHILD')['gender'],'unknown')
        self.assertEqual(candidate(people,facts,stage='child')['gender'],'unknown')
        self.assertEqual(candidate(people,facts,stage='elder')['gender'],'unknown')

    def test_same_name_is_not_an_identity_and_conflicts_do_not_vote(self):
        people,board,payload=fixture()
        facts={}
        sv.collect_cast(facts,board,payload,people)
        people['CHR_B']=dict(people['CHR_A'],asset_id='CHR_B')
        self.assertEqual(candidate(people,facts,speaker='CHR_B')['gender'],'unknown')
        for _ in range(3):
            sv.collect_cast(facts,board,payload,people)
        sv.collect_cast(facts,fixture(gender='female')[1],payload,people)
        self.assertEqual(candidate(people,facts)['gender'],'unknown')
        self.assertEqual(candidate(people,facts,stage='adult',_resolved_speaker_ref='CHR_B')['gender'],'unknown')

    def test_bad_or_indirect_evidence_is_not_inherited(self):
        for change in [dict(speaker_ref='CHR_B'),dict(speaker_choice='CHR_B'),dict(delivery='visual_only'),
                       dict(voice_evidence_ref='P7'),dict(voice_evidence_ref='LOOK_B'),dict(voice_evidence_ref='')]:
            people,board,payload=fixture(**change)
            facts={}
            sv.collect_cast(facts,board,payload,people)
            self.assertFalse(facts, change)
        for flag in ('fixed_group','crowd_reference'):
            people,board,payload=fixture()
            people['CHR_A']['definition'][flag]=True
            facts={}
            sv.collect_cast(facts,board,payload,people)
            self.assertFalse(facts)

    def test_explicit_recording_silent_lines_and_stage_scoped_look(self):
        people,board,payload=fixture()
        facts={}
        sv.collect_cast(facts,board,payload,people)
        for ref in ({'speaker_ref':'CHR_A'},{'speaker_ref':'CHR_A','stage_id':'adult'}):
            self.assertEqual(candidate(people,facts,refs=[ref])['gender'],'unknown')
        self.assertEqual(candidate(people,facts,delivery='visual_only')['gender'],'unknown')
        self.assertEqual(candidate(people,facts,ambiguous_visual=True)['gender'],'unknown')
        self.assertEqual(candidate(people,facts,ambiguous_os=True)['gender'],'unknown')
        self.assertEqual(candidate(people,facts,speaker_choice='CHR_A')['gender'],'unknown')
        self.assertEqual(candidate(people,facts,refs=[{'speaker_ref':'CHR_B'}])['gender'],'male')

    def test_episode_never_uses_silent_unknown_or_reassigned_evidence(self):
        voice={'speaker_ref':'CHR_A','turn_ref':'T','stage_id':'adult','gender':'male'}
        for changes in ({'delivery':'visual_only'},{'_resolved_speaker_ref':'CHR_OTHER'},{'turn_ref':'other'}):
            self.assertEqual(sv.episode_cast([dict(_voice_details=[voice],_dialogue=[dict(voice,**changes)])]),{})
        self.assertEqual(sv.episode_cast([dict(_voice_details=[dict(voice,stage_id='unknown')])]),{})

    def test_display_is_source_bound_and_displays_no_speculative_gender(self):
        people,_,_=fixture()
        character=people['CHR_A']
        look=people['LOOK_A']
        for text,label in (('成年男性秘书形象','成年男性'),('成年女性秘书形象','成年女性'),
                           ('年长男性','老年男性'),('成年女性的助理形象',''),('陪同成年女性',''),
                           ('男士西裤',''),('成年男性和女性形象',''),('成年男性着装形象','')):
            character['definition']={'stable_visual_attributes':[text]}
            before=deepcopy(people)
            self.assertEqual(sv.look_identity_label(look,character),label,text)
            self.assertEqual(people,before)
        character['definition']={'stable_visual_attributes':['年长男性']}
        look['definition']={'age_group':'child'}
        self.assertEqual(sv.look_identity_label(look,character),'儿童男性')
        self.assertEqual(sv.look_identity_label(look,dict(character,asset_id='CHR_B')),'')
        look['definition']['crowd_reference']=True
        self.assertEqual(sv.look_identity_label(look,character),'')
        self.assertFalse(sv.look_identity_label({'asset_type':'PROP'},character))

    def test_visual_tags_do_not_turn_a_disguise_into_a_different_voice(self):
        people,_,_=fixture()
        character=people['CHR_A']
        for tag in (['成年女性秘书形象','成年男性秘书形象'], ['女扮男装','成年男性秘书形象']):
            character['definition']={'stable_visual_attributes':tag}
            self.assertEqual(candidate(people,{})['gender'],'unknown')
        character['definition']={'stable_visual_attributes':['成年男性秘书形象']}
        self.assertEqual(candidate(people,{})['gender'],'male')

    def test_catalog_gender_never_overrides_explicit_source_or_typed_identity(self):
        people,_,_=fixture()
        character=people['CHR_A']
        character['definition']={'stable_visual_attributes':['成年女性秘书形象'],'gender':'male'}
        self.assertEqual(candidate(people,{})['gender'],'male')
        self.assertEqual(sv.look_identity_label(people['LOOK_A'],character),'')
        character['definition']={'stable_visual_attributes':['成年男性秘书形象']}
        line=dict(speaker_ref='CHR_A',turn_ref='T',delivery='source')
        row=dict(speaker_ref='CHR_A',turn_ref='T',gender='female',stage_id='adult')
        self.assertEqual(sv.for_submission({},people,[line],[row],[])[0]['gender'],'female')

    def test_unknown_flashback_look_never_borrows_the_present_age(self):
        people,board,payload=fixture()
        people['LOOK_A']['definition']={'visual_age':'成年'}
        people['LOOK_FLASH']=dict(people['LOOK_A'],asset_id='LOOK_FLASH',definition={'visual_stage':'三十年前'})
        facts={}
        sv.collect_cast(facts,board,payload,people)
        received=candidate(people,facts,stage='unknown',look='LOOK_FLASH')
        self.assertNotIn('synthesis_stage',received)
        self.assertEqual(received['gender'],'unknown')
        self.assertEqual(candidate(people,facts,stage='unknown',look='LOOK_A')['gender'],'male')

    def test_asset_card_and_handoff_share_label_without_renaming_stored_assets(self):
        import csv, json, tempfile
        from io import StringIO,BytesIO
        from zipfile import ZipFile
        from fastapi import APIRouter
        from backend.engine import Engine
        from backend.media import MediaService
        from backend.media_routes import add_routes
        from asset_manifest_export import CSV_FIELDS
        with tempfile.TemporaryDirectory(dir='tests/work') as root:
            engine=Engine(root,seed=False)
            p=engine.create(dict(name='核对',source_kind='production_draft',dialogue_language='zh',
                                 source_text='第1集\n1-1 日 内 大厅\n▲门开了。\n秘书：请进。\n'))
            pid=p['id']
            with engine.store.project_write(pid):
                doc=engine.store.project(pid)
                doc['assets']=[dict(asset_id='CHR_001',asset_type='CHARACTER',name='秘书',
                                      definition={'stable_visual_attributes':['成年男性秘书形象']}),
                               dict(asset_id='LOOK_001',asset_type='LOOK',name='商务装',
                                    parent_asset_id='CHR_001',definition={}),
                               dict(asset_id='LOC_001',asset_type='LOCATION',name='大厅',definition={})]
                engine.store.save()
            router=APIRouter()
            add_routes(router,engine)
            endpoint=next(r.endpoint for r in router.routes if r.path.endswith('/assets/manifest'))
            api=MediaService(engine)
            cards={a['asset_id']:a for a in api.library(pid,compact=True)['assets']}
            self.assertEqual(cards['LOOK_001']['expected_identity'],'成年男性')
            self.assertNotIn('expected_identity',cards['LOC_001'])
            with ZipFile(BytesIO(endpoint(pid).body))as bundle:
                rows=json.loads(bundle.read('资产清单.json'))['assets']
                csv_rows=list(csv.reader(StringIO(bundle.read('资产清单.csv').decode('utf-8-sig'))))
            self.assertEqual(csv_rows[0][:len(CSV_FIELDS)],[x[1] for x in CSV_FIELDS])
            self.assertEqual(csv_rows[1][-1],'成年男性')
            self.assertEqual(rows[0]['expected_identity'],cards['LOOK_001']['expected_identity'])
            self.assertEqual(rows[0]['export_name'],'LOOK_001-服装-秘书（男）-商务装')
            self.assertNotIn('expected_identity',rows[1])
            self.assertNotIn('expected_identity',engine.store.project(pid)['assets'][1])
