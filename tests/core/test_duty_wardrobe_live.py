"""Tests for the shared on-camera workwear scope and the final local screen."""
import json
import unittest
from backend import uniform_visual_rules as u, duty_review, qwen_graph

class DutyWardrobe(unittest.TestCase):
    def setUp(self):
        self.p=dict(project_type='domestic',source={'dialogue_language':'zh'})
        self.look=dict(asset_type='LOOK',name='当班')

    def test_same_shot_and_image_decision(self):
        for role in ('巡警（说话人）','巡逻警员','场地护卫','酒店安保','交警','民警','patrol officer'):
            actor=dict(asset_type='CHARACTER',name=role)
            self.assertEqual(u.image_wardrobe(self.p,self.look,actor),u.NAVY_IMAGE,role)
            shot={'visible_characters':[{'binding_ref':'A'}]}
            binding={'binding_ref':'A','person_ref':'P','look_ref':'L'}
            navy,world=u.duty_shots(self.p,[shot],[binding],{'P':actor,'L':self.look},{})
            self.assertEqual((navy,world),({'1':['A']},{}),role)

    def test_no_carry_from_next_shot(self):
        shots=[{'description':'夜巷里只听到警笛声。'},{'description':'巡警冲进后巷。'}]
        navy,world=u.duty_shots(self.p,shots,[],{}, {'1':['两名巡警冲进后巷。']})
        self.assertEqual(navy,{'2':[]})
        self.assertEqual(world,{})

    def test_offscreen(self):
        for text in ('画外传来巡警的声音。','“巡警冲进后巷。”','听见保安走动。','A police siren approaches.'):
            self.assertFalse(u.shot_has_uniform_role(dict(description=text),civilian=True,navy=True),text)

    def test_private_and_family(self):
        for role in ('私人保镖','巡警的妻子','贴身保镖'):
            a=dict(asset_type='CHARACTER',name=role)
            self.assertNotEqual(u.image_wardrobe(self.p,self.look,a),u.NAVY_IMAGE)

    def test_era_language_and_world(self):
        actor=dict(asset_type='CHARACTER',name='巡警')
        for proj in (dict(self.p,project_type='overseas'),dict(self.p,source={'dialogue_language':'en'})):
            self.assertNotEqual(u.image_wardrobe(proj,self.look,actor),u.NAVY_IMAGE)
        for scene in ('古代宫殿','现代美国纽约','中世纪王国'):
            self.assertNotEqual(u._wardrobe(self.p,self.look,actor,scene=[scene]),'navy')
        self.assertNotEqual(u._wardrobe(self.p,dict(self.look,name='便衣乔装'),actor),'navy')

    def test_spoken_line(self):
        line='<d>[English] The two patrol officers!</d>'
        cleaned=u.world_visual_prose('Two patrol officers enter. '+line,['navy'])
        self.assertTrue(cleaned.endswith(line))
        self.assertEqual(u.world_visual_prose(cleaned,['navy']),cleaned)

    def test_one_reference_graph(self):
        for name in ('person.png','garment.png'):
            graph=qwen_graph.build('person','local-test',[name])
            self.assertEqual(graph['4']['inputs']['images.image_1'],['10',0])
            self.assertNotIn('images.image_2',graph['4']['inputs'])
            self.assertEqual(graph['10']['inputs']['image'],name)
        with self.assertRaises(ValueError):
            qwen_graph.build('person','local-test',['person.png','garment.png'])

    def duty_service(self):
        from backend.media import MediaService
        from types import SimpleNamespace
        from pathlib import Path
        service=object.__new__(MediaService)
        service.store=SimpleNamespace(root=Path('.'))
        profile={'mode':'real','protocol':'comfyui','supports_outfit_reference':True}
        service._profile=lambda kind:profile
        service._prompt_row=lambda p,aid:dict(status='current',current_input_sha256='locked',text='person')
        actor=dict(asset_id='A',name='值班民警',asset_type='CHARACTER',definition={})
        base=dict(asset_id='B',name='初始造型',asset_type='LOOK',parent_asset_id='A',definition={})
        look=dict(base,asset_id='L',name='执勤装')
        p=dict(self.p,id='P',assets=[actor,base,look])
        service._selected=lambda *a:(None,{'code':'APPROVED_IMAGE_REQUIRED'})
        return service,p,look,profile

    def test_person_priority_without_garment_file(self):
        from unittest.mock import patch
        svc,p,look,profile=self.duty_service()
        ref=dict(asset_id='B',id='one',sha256='hash',provider_mode='real',relative_path='media/one.png')
        with patch.object(u,'stage_navy_reference',side_effect=AssertionError('unexpected template access')):
            refs,why=svc._duty_reference(p,look,'real',[ref])
            self.assertEqual(refs,[ref])
            self.assertEqual(why,u.NAVY_PERSON_USE)
            svc._selected=lambda p,k,m:(dict(ref,asset_id='L'),None) if k=='L' else (None,True)
            refs,why=svc._duty_reference(p,look,'real',[])
            self.assertEqual([r['asset_id'] for r in refs],['L'])
            self.assertEqual(why,u.NAVY_PERSON_USE)

    def test_missing_first_look_falls_back_only_for_duty(self):
        from unittest.mock import patch
        from backend.store import FlowError
        svc,p,look,profile=self.duty_service()
        _,refs=svc._image_input(p,'L','real')
        self.assertEqual(refs,[])
        sample={'asset_id':'R52_MODERN_CN_DUTY_WARDROBE','sha256':u.NAVY_REFERENCE_SHA256}
        with patch.object(u,'stage_navy_reference',return_value=sample) as stage:
            self.assertEqual(svc._duty_reference(p,look,'real',refs),([sample],u.NAVY_REFERENCE_USE))
            stage.assert_called_once()
        p['assets'][0]['name']='旅客'
        look['name']='日常装'
        with self.assertRaises(FlowError) as err:svc._image_input(p,'L','real')
        self.assertEqual(err.exception.code,'OUTFIT_BASE_REVIEW_REQUIRED')

    def test_sibling_must_be_same_identity_and_age(self):
        from unittest.mock import patch
        svc,p,look,_=self.duty_service()
        p['assets'].extend([dict(look,asset_id='C',parent_asset_id='OTHER'),
                            dict(look,asset_id='D',definition={'visual_stage':'child'}),
                            dict(look,asset_id='E')])
        visited=[]
        def select(p,k,mode):
            visited.append(k)
            if k in ('L','B'):return None,True
            return dict(asset_id=k,id='photo',sha256='h',provider_mode='real',relative_path='media/p.png'),None
        svc._selected=select
        with patch.object(u,'stage_navy_reference',side_effect=AssertionError('unexpected garment')):
            refs,why=svc._duty_reference(p,look,'real',[])
        self.assertEqual(visited,['L','B','E'])
        self.assertEqual(refs[0]['asset_id'],'E')
        self.assertEqual(why,u.NAVY_PERSON_USE)

    def test_upgrade_unsent_pair_and_prompt(self):
        from unittest.mock import patch
        svc,p,look,profile=self.duty_service()
        person=dict(asset_id='B',id='p',sha256='h',provider_mode='real',relative_path='media/person.png')
        sample=dict(asset_id='R52_MODERN_CN_DUTY_WARDROBE',sha256=u.NAVY_REFERENCE_SHA256)
        svc._selected=lambda p,k,m:(person,None)
        for images,end in [([person,sample],u._LEGACY_PAIRED_USE),([sample],u.NAVY_REFERENCE_USE)]:
            req=dict(kind='image',asset_id='L',asset_type='LOOK',references=images,
                     prompt='style '+end,prompt_assembly={'raw_prompt':'original','final_prompt':'style '+end})
            with patch.object(u,'stage_navy_reference',side_effect=AssertionError('unexpected garment')):
                svc._upgrade_unsent_duty_image(p,req,profile)
                svc._upgrade_unsent_duty_image(p,req,profile)
            self.assertEqual(len(req['references']),1)
            self.assertEqual(req['references'][0]['id'],'p')
            self.assertEqual(req['prompt'],'style '+u.NAVY_PERSON_USE)
            self.assertEqual(req['prompt_assembly'],dict(raw_prompt='original',final_prompt=req['prompt']))

    def test_screen_only_on_visible_workwear(self):
        shots=[dict(start=0,end=2),dict(start=2,end=4)]
        wire=dict(navy_wardrobe_shots={'2':[]})
        request=dict(segment=dict(shots=shots),prompt_assembly=dict(raw_prompt=json.dumps(wire)))
        self.assertEqual(duty_review.shot_windows(request),[(2,2.0,4.0)])
        self.assertIsNone(duty_review.review({'media_mode':'fixture','request':request},None))
        self.assertIsNone(duty_review.review({'media_mode':'real','request':{}},None))

    def test_siren_with_real_actor(self):
        navy,_=u.duty_shots(self.p,[{'description':'警笛响起。两名巡警走进大门。'}],[],{}, {})
        self.assertEqual(navy,{'1':[]})
