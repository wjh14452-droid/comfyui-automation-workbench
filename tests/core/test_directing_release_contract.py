import copy,json,re,unittest
from backend.video_six_fields import compile_fields,render_fields,FIELD_ORDER
from backend.storyboard_prompt_contract import apply,ORDERED
from backend import scene_reference_integrity as scenes
from backend.directing_rules import SPEECH_PACE,SPATIAL_PLANNING,SPATIAL_EXECUTION

class DirectingReleaseTests(unittest.TestCase):
    def wire(self):
        return {'segment':{'shots':[
            {'start':0,'end':4,'visible_characters':[{'binding_ref':'BIND_A'}],
             'scene_ref':'LOC_A','director_plan':'夜晚，BIND_A从左边推开门。','video_direction':'Night. BIND_A at screen-left opens the door; camera stays on the established side.',
             'dialogue':[{'turn_ref':'T','part_start':0,'part_end':3}]},
            {'start':4,'end':10,'visible_characters':[{'binding_ref':'BIND_B'}],
             'scene_ref':'LOC_A','director_plan':'夜晚，BIND_B在右侧闭口看向左侧。','video_direction':'Night. BIND_B on screen-right looks left, lips closed; same camera side.',
             'dialogue':[{'turn_ref':'T','part_start':3,'part_end':6}]}],
             'video_prompt_fields':{'response_contract':'R52_VIDEO_PROMPT_RESPONSE_V3','summary':'[reference generation] A conversation.','overall_soundscape':'Door creak.'}},
            'dialogue':[{'turn_ref':'T','speaker_ref':'A','part_start':0,'part_end':3,'text':'请听我','start':1,'end':4},
                        {'turn_ref':'T','speaker_ref':'A','part_start':3,'part_end':6,'text':'说完。','start':4,'end':6,'delivery':'off_screen'}],
            'visual_binding_directory':[{'binding_ref':'BIND_A','person_ref':'A','look_ref':'LA'},{'binding_ref':'BIND_B','person_ref':'B','look_ref':'LB'}],
            'image_directory':[{'asset_id':'LA','asset_type':'LOOK','matching_binding_refs':['BIND_A']},{'asset_id':'LB','asset_type':'LOOK','matching_binding_refs':['BIND_B']},{'asset_id':'LOC_A','asset_type':'LOCATION'}],
            'person_directory':[{'person_ref':'A','name':'甲演员'},{'person_ref':'B','name':'乙演员'}],
            'audio_directory':[{'speaker_ref':'A','tag':'Audio 1'}]}
    def test_private_escort_reference_has_no_generic_clothing_override(self):
        from backend import video_model_prompt as model, uniform_visual_rules as u
        w = self.wire()
        w['visual_binding_directory'][0]['name']='随行保镖'
        w['image_directory'][0]['cast_mode']='crowd'
        w.update(wardrobe_scoped=True,local_attire_shots={'1':{'modern':['BIND_A']}})
        fields,final=model.assemble(copy.deepcopy(w),'Photorealistic.','9:16',3)
        for prompt in (final,model.assemble(copy.deepcopy(w),'Photorealistic.','9:16',3,final)[1]):
            self.assertEqual(prompt.count('complete outfit exactly in every view'),1)
            self.assertIn('crowd style reference in <Picture 1>',prompt)
            self.assertIn('Private protection staff.',prompt)
            self.assertNotRegex(prompt,r'(?i)public officers|wherever compatible|\bpolice\b|insignia|badges?')
            self.assertNotIn(u.WORLD_SHOT_PREFIX,prompt.split('[Shot 2]')[1])
            self.assertEqual(re.findall(r'<d>\[Chinese\] (.*?)</d>',prompt),['请听我','说完。'])
            self.assertIn('<Audio 1>', prompt)

    def test_queued_overseas_refresh_matches_fresh_and_preserves_all_other_inputs(self):
        from backend import video_model_prompt as model, uniform_visual_rules as u
        w=self.wire()
        w['visual_binding_directory'][0]['name']='bodyguard'
        w.update(wardrobe_scoped=True,local_attire_shots={'1':{'source':['BIND_A']}})
        fields,current=model.assemble(copy.deepcopy(w),'Photorealistic.','9:16',3)
        def previous(text):
            text=text.replace(u.PLAIN_SERVICE,u.PREVIOUS_PLAIN_SERVICE)
            text=text.replace(u._WORLD_STYLE['source'],u._PREVIOUS_STYLES['source'])
            return re.sub(r'(?m)^<Subject 1> is .*? in <Picture 1>; .*$',
                          '<Subject 1> is the character or group in <Picture 1>; retain facial identity, age and build. '
                          'Follow the approved outfit wherever compatible with the shot setting. The shot assignment takes priority.',text)
        queued={'prompt':previous(current),'references':['same photo'],'seed':151,
                'audio_references':['same voice'],'prompt_assembly':{
                    'raw_prompt':json.dumps(w),'model_language_policy':'existing','final_fields':{k:previous(v) for k,v in fields.items()}}}
        self.assertNotEqual(current,queued['prompt'])
        project={'project_type':'overseas','source':{'dialogue_language':'en'}}
        model.apply_queued_duty_visuals(queued,project,{'_segment':w['segment']})
        self.assertEqual(queued['prompt'],current)
        self.assertEqual(queued['prompt_assembly']['final_fields'],fields)
        self.assertEqual(json.loads(queued['prompt_assembly']['raw_prompt']),w)
        self.assertEqual((queued['seed'],queued['references'],queued['audio_references']),(151,['same photo'],['same voice']))
        updated=copy.deepcopy(queued)
        model.apply_queued_duty_visuals(queued,project,{'_segment':w['segment']})
        self.assertEqual(queued,updated)

    def test_escort_catalog_uses_civilian_design_only_when_appropriate(self):
        from backend import uniform_visual_rules as u, assets, visual_style
        actor={'asset_id':'A','asset_type':'CHARACTER','name':'保镖A'}
        look={'asset_id':'L','asset_type':'LOOK','name':'深蓝安保制服','parent_asset_id':'A'}
        for loc,language,expected in [('overseas','en',u.WORLD_IMAGES['private']),('domestic','zh',u.CIVILIAN)]:
            p={'project_type':loc,'source':{'dialogue_language':language}}
            self.assertEqual(u.image_wardrobe(p,look,actor),expected)
            p['draft']={'analysis_materials':'世界观：魔法城邦'}
            self.assertEqual(u.image_wardrobe(p,look,actor),u.WORLD_IMAGES['fantasy'])
        p={'project_type':'overseas','source':{'dialogue_language':'en'}}
        self.assertNotEqual(u.image_wardrobe(p,look,dict(actor,name='警官')),u.WORLD_IMAGES['private'])
        rules=assets.render_rules(look,actor,local_person=True,project=p)
        draft=visual_style.image_prompt(p,'A private escort in the assigned suit.',rules,asset=look)
        self.assertIn(u.WORLD_IMAGES['private'],draft)
        self.assertNotIn('public officers',draft)
        previous=next(s for s in u.previous_image_presets() if 'public officers' in s)
        self.assertEqual(visual_style.image_prompt(p,draft.replace(u.WORLD_IMAGES['private'],previous),rules,asset=look),draft)

    def test_only_physical_prop_carries_lettering_in_a_guard_shot(self):
        from backend import uniform_visual_rules as u, video_model_prompt as model
        w=self.wire()
        w.update(wardrobe_scoped=True,local_attire_shots={'1':{'modern':['BIND_A']}})
        line='<d>[English] The public officers are here.</d>'
        text='[Shot 1]\n'+line+'\n'+u.PROP_MARKS_AND_WRITING_EN+'\n'+u.PREVIOUS_PLAIN_SERVICE
        result=model._duty_visuals(text,w)
        self.assertIn(line,result)
        self.assertIn(u.PROP_ON_OBJECT_ONLY,result)
        self.assertNotIn('national emblem',result)
        self.assertEqual(model._duty_visuals(result,w),result)
        self.assertEqual(model._duty_visuals(text,{}),text)

    def test_official_six_fields_voice_and_english_execution(self):
        wire=self.wire();original=copy.deepcopy(wire);fields=compile_fields(wire);prompt=render_fields(fields)
        self.assertEqual(wire,original)
        self.assertEqual([x for x in FIELD_ORDER if x+':\n' in prompt],list(FIELD_ORDER))
        self.assertIn('<Audio 1> is the accent and voice timbre reference for <Subject 1> (S1)',prompt)
        self.assertIn('[Shot 1]\n',prompt);self.assertIn('[Shot 2] At 00:04.000,',prompt)
        self.assertEqual(re.findall(r'<d>\[Chinese\] (.*?)</d>',prompt),['请听我','说完。'])
        self.assertEqual(prompt.count('<d>'),prompt.count('</d>'))
        self.assertNotIn('<scenetrans>',prompt);self.assertIn('direct cuts only',prompt)
        self.assertNotIn('推开门',prompt);self.assertIn('<Subject 1> at screen-left opens the door',prompt)
        self.assertIn('<Subject 1> (S1) says from off-screen',prompt)
        first,second=prompt.split('[Shot 2] At 00:04.000,',1)
        self.assertIn('<Subject 1> lip-syncs this line while the mouth is in frame',first)
        self.assertIn('Every other visible person keeps their lips closed and never lip-syncs the speaker',first)
        self.assertIn('During this voice-only line, every visible person keeps lips closed throughout the words; no visible lip-sync. Including <Subject 2>.',second)
        self.assertNotIn('<Subject 2> lip-syncs this line',second)
        self.assertIn('conversational pacing',prompt)
        self.assertIn('never rush to fit a cut',prompt)
        self.assertIn('Preserve screen direction and eyelines',prompt)
        self.assertNotIn('allow a longer window or another segment',prompt)
        self.assertIn('Only a specific source-required nonverbal mouth action may open the mouth; never turn it into speech or lip-sync.',prompt)
        self.assertEqual(fields['non_diegetic_music'],'N/A')
    def test_final_missing_translation_cannot_silently_drop_plan(self):
        wire=self.wire();wire['segment']['shots'][0]['video_direction']='N/A'
        with self.assertRaisesRegex(ValueError,'英文执行提示词'):compile_fields(wire)

    def test_service_period_equivalence_and_not_old_age_or_elapsed_time(self):
        from backend import uniform_visual_rules as u
        from backend.text_rules import CATALOG_ASSET_RULES, RELATIONSHIP_RULES
        for system in (CATALOG_ASSET_RULES,RELATIONSHIP_RULES):
            self.assertIn(u.SCENE_SETTING_ZH,system)
        for period, label in [('上世纪八十年代','1980s'),('二十世纪九十年代','1990s'),
                              ('1980年代','1980s'),('上个世纪八零年代','1980s'),
                              ('一九八八年','1988'),('1988年','1988'),('20世纪80年代','1980s')]:
            project=dict(project_type='domestic',source=dict(dialogue_language='zh'),
                         draft=dict(analysis_materials='【世界观设定】\n'+period+'的江南'))
            self.assertNotIn(u.DOMESTIC_ZH,u.scoped_design_rules(project,CATALOG_ASSET_RULES))
            prompt=u.image_wardrobe(project,dict(asset_type='LOOK', name='保安'))
            self.assertIn(u.WORLD_IMAGES['period'],prompt)
            self.assertIn(label,prompt)
            self.assertNotIn(u.NAVY_GARMENTS,prompt)
        for negative in ['八十岁','三十年前救过的人','80 years old','等了二十年','2020年代']:
            self.assertNotEqual(u._era([negative]),'period')

    def _station(self):
        def outfit(key, era):
            setting=dict(description=era, evidence_paragraph_ids=['EP001:P000004'])
            return dict(asset_id=key,name='值勤装',asset_type='LOOK',parent_asset_id='A',definition={'setting_context':setting})
        cat={'A':dict(asset_type='CHARACTER',name='警员',asset_id='A',definition={'source_name':'警员'}),
             'LA':outfit('LA','当代中国'),'LB':outfit('LB','上世纪八十年代'),
             'LOC_A':dict(asset_type='LOCATION',name='车站',asset_id='LOC_A')}
        text=('第1集\n1-1 日/外 上世纪八十年代 车站\n人物：警员\n▲警员走进车站。\n'
              '1-2 日/外 当代 车站\n人物：警员\n▲警员看着1988年的老照片。\n警员：1988年发生了什么？')
        scenes=[dict(scene_id='SC'+str(number),place='车站',location_refs=['LOC_A'],
                     people=[dict(person_ref='A',look_refs=[look],location_refs=['LOC_A'],presence_type='visible',presence_rule='')],
                     time_layer=layer,source_paragraph_ids=['P%06d'%k for k in indices])
                for number,look,layer,indices in [(1,'LA','FLASHBACK',range(2,5)),(2,'LB','PRESENT',range(5,9))]]
        project=dict(project_type='domestic',source=dict(dialogue_language='zh'),assets=list(cat.values()),
                     draft={'analysis_materials':'世界观：当代中国'},episodes=[dict(id='EP001',text=text)],
                     relationships={'episodes':{'EP001':{'scenes':scenes}}})
        return project,cat,scenes

    def test_bound_service_image_and_shot_use_local_era_before_old_asset_note(self):
        from backend import assets,visual_style,uniform_visual_rules as u
        from backend.video_model_prompt import assemble
        project,cat,scenes=self._station()
        old=copy.deepcopy(project)
        for local in (False,True):
            for key in ('LA','LB'):
                rules=assets.render_rules(cat[key],cat['A'],local_person=local,project=project)
                final=visual_style.image_prompt(project,'Same face. A modern American police uniform.',
                          rules,cat[key]['definition']['setting_context'],asset=cat[key])
                self.assertEqual('1980s' in final,key=='LA')
                self.assertEqual(u.NAVY_GARMENTS in final,key=='LB')
                self.assertNotIn('American police uniform',final)
                self.assertNotIn('Source-grounded visual setting:',final)
        wire=self.wire()
        shots=wire['segment']['shots']
        shots[0]['source_paragraph_ids']=['P000004']
        shots[1]['source_paragraph_ids']=['P000007','P000008']
        wire['visual_binding_directory'][1]['person_ref']='A'
        labels={}
        navy,local=u.duty_shots(project,shots,wire['visual_binding_directory'],cat,{},
                               episode_id='EP001',period_labels=labels)
        self.assertEqual(navy,{'2':['BIND_B']})
        self.assertEqual(local,{'1':{'period':['BIND_A']}})
        self.assertEqual(labels,{'1':'1980s'})
        wire.update(wardrobe_scoped=True,navy_wardrobe_shots=navy,local_attire_shots=local,local_attire_periods=labels)
        _,final=assemble(copy.deepcopy(wire),'Photorealistic.','9:16',3)
        _,manual=assemble(copy.deepcopy(wire),'Photorealistic.','9:16',3,final)
        for prompt in (final,manual):
            first,second=prompt.split('[Shot 2]',1)
            self.assertIn('1980s',first)
            self.assertNotIn(u.NAVY_GARMENTS,first)
            self.assertNotIn('1980s',second)
            self.assertIn(u.NAVY_GARMENTS,second)
            self.assertIn('<Audio 1>',prompt)
            self.assertEqual(re.findall(r'<d>\[Chinese\] (.*?)</d>',prompt),['请听我','说完。'])
        self.assertEqual(project,old)

    def test_service_binding_uses_unambiguous_owned_look_only_and_is_idempotent(self):
        from backend import native,relationship_look_continuity as carry
        project,cat,scenes=self._station()
        sources=[dict(r,draft=json.loads(r['draft'])) for r in native.rows_for(project)]
        def apply(**options):
            return carry.apply(project['relationships'],sources,project['assets'],**options)
        changes=apply()
        self.assertEqual([r['reason'] for r in changes],['scene_service_setting']*2)
        self.assertEqual([s['people'][0]['look_refs'] for s in scenes],[['LB'],['LA']])
        self.assertEqual(apply(),[])
        for scene in scenes: self.assertEqual(scene['people'][0]['person_ref'],'A')
        scenes[0]['people'][0]['look_refs']=['LA']
        self.assertEqual(apply(scene_scope={'EP001':{'SC2'}}),[])
        cat['LB']['parent_asset_id']='Other'
        self.assertEqual(apply(),[])
        cat['LB']['parent_asset_id']='A'
        project['assets'].append(dict(cat['LB'],asset_id='LC'))
        self.assertEqual(apply(),[])
        project['assets'].pop()
        scenes[0]['people'][0]['presence_type']='offscreen'
        self.assertEqual(apply(),[])

    def test_service_reference_shared_across_eras_does_not_force_modern_template(self):
        from backend import uniform_visual_rules as u
        project,cat,scenes=self._station()
        scenes[1]['people'][0]['look_refs']=['LA']
        self.assertEqual(u.image_wardrobe(project,cat['LA'],cat['A']),u.WORLD_IMAGES['source'])
        scenes[0]['people'][0]['presence_type']='mentioned'
        self.assertEqual(u.image_wardrobe(project,cat['LA'],cat['A']),u.NAVY_IMAGE)
        cat['LA']['name']='警员便衣'
        self.assertEqual(u.image_wardrobe(project,cat['LA'],cat['A']),u.WORLD_IMAGES['disguise'])

    def test_service_role_does_not_move_back_in_time_for_a_photo_or_speech(self):
        from backend import uniform_visual_rules as u
        project={'project_type':'domestic','source':{'dialogue_language':'zh'}}
        shots=[{'description':'警察站在桌边，翻看一张1988年的照片。'},
               {'description':'他在电话中说“警察站在门边”。'},
               {'description':'她只听见门外警察的声音。'}]
        self.assertEqual(u.duty_shots(project,shots,[],{},{}),({'1':[]},{}))
        self.assertEqual(u.world_visual_prose('<d>American police uniform</d>',{'navy'}),
                         '<d>American police uniform</d>')

    def test_service_local_transition_is_reset_and_does_not_leak_to_next_episode(self):
        from backend import uniform_visual_rules as u
        project,cat,scenes=self._station()
        project['episodes']=[{'id':'EP001','text':('第1集\n1-1 日/外 当代 车站\n▲闪回至一九八八年。\n'
                                              '▲警员站在门口。\n▲闪回结束。\n▲警员站在门口。')},
                             {'id':'EP002','text':'第2集\n2-1 日/外 现代 车站\n人物：警员\n▲警员站在门口。'}]
        directory=self.wire()['visual_binding_directory']
        shots=[dict(source_paragraph_ids=[i],scene_ref='LOC_A',visible_characters=[{'binding_ref':'BIND_A'}])
               for i in ['P000004','P000006']]
        labels={}
        self.assertEqual(u.duty_shots(project,shots,directory,cat,{},episode_id='EP001',period_labels=labels),
                         ({'2':['BIND_A']},{'1':{'period':['BIND_A']}}))
        self.assertEqual(labels,{'1':'1988'})
        self.assertEqual(u.duty_shots(project,shots[:1],directory,cat,{},episode_id='EP002'),({'1':['BIND_A']},{}))

    def test_uniform_markings_are_blank_for_pictured_bodyguards_and_police(self):
        from backend.uniform_visual_rules import CIVILIAN_VIDEO as CIVILIAN, RETIRED_VIDEO_RULES, VIDEO_EN
        from backend.video_model_prompt import assemble

        for role in ('保镖', 'bodyguard', 'police officer', '古代侍卫'):
            with self.subTest(role=role):
                wire = self.wire()
                wire['uniform_context'] = [role]
                _, final = assemble(copy.deepcopy(wire), 'Photorealistic.', '9:16', 3)
                current = VIDEO_EN if role == '古代侍卫' else CIVILIAN
                prompts = [final]
                for old_rule in (*RETIRED_VIDEO_RULES, VIDEO_EN):
                    old_draft = final.replace(current, old_rule)
                    _, edited = assemble(copy.deepcopy(wire), 'Photorealistic.', '9:16', 3, old_draft)
                    prompts.append(edited)
                for prompt in prompts:
                    self.assertEqual(prompt.count(current), 1)
                    for old_rule in RETIRED_VIDEO_RULES:
                        self.assertNotIn(old_rule, prompt)
                    if current == CIVILIAN:
                        self.assertIn('plain black business suits', prompt)
                        self.assertIn('Zhongshan suit', prompt)
                        self.assertNotIn(VIDEO_EN, prompt)
                    else:
                        self.assertIn('police badges, cap or chest badges', prompt)
                        self.assertNotIn(CIVILIAN, prompt)
                    self.assertIn('<Subject 1> is the character or group in <Picture 1>', prompt)
                    self.assertEqual(re.findall(r'<d>\[Chinese\] (.*?)</d>', prompt), ['请听我', '说完。'])

    def test_service_templates_are_separate_from_cast_and_camera_selection(self):
        from backend import uniform_visual_rules as u
        from backend.text_rules import CATALOG_ASSET_RULES, STORYBOARD_RULES, SCENE_RELATION_RULES
        cn={'project_type':'domestic','source':{'dialogue_language':'zh'}}
        fantasy={**cn,'draft':{'analysis_materials':'【世界观设定】魔法大陆'}}
        overseas={'project_type':'overseas','source':{'dialogue_language':'en'}}
        rules=u.scoped_design_rules(cn,CATALOG_ASSET_RULES)
        self.assertEqual(u.scoped_design_rules(cn,rules).count(u.DOMESTIC_ZH),1)
        for project in (overseas,fantasy):
            self.assertNotIn(u.DOMESTIC_ZH,u.scoped_design_rules(project,CATALOG_ASSET_RULES))
        for rules in (STORYBOARD_RULES,SCENE_RELATION_RULES):
            self.assertNotIn(u.DOMESTIC_ZH,u.scoped_design_rules(cn,rules))
        place={'name':'城内王庭','asset_type':'LOCATION'}
        look={'asset_type':'LOOK','name':'近卫','definition':{'setting_context':
              {'description':'A historical-fantasy wolf kingdom','evidence_paragraph_ids':['EP001:P001']}}}
        self.assertEqual(u.duty_shots(overseas,[dict(scene_ref='L',visible_characters=[dict(binding_ref='B')])],
                       [dict(binding_ref='B',look_ref='A')],dict(A=look,L=place),{}),({},{'1':{'fantasy':['B']}}))
        self.assertEqual(u._era(['The Ancient Turtle returns.']),'')
        self.assertEqual(u._era(['21st century concert.']),'')
        self.assertEqual(u.world_visual_prose('A modern American police uniform.',{'fantasy'}),'A local service uniform.')

    def test_guard_setting_applies_per_shot_and_keeps_locked_audio(self):
        from backend.uniform_visual_rules import duty_shots, WORLD_SHOT_PREFIX, NAVY_SHOT_PREFIX, PLAIN_SERVICE
        from backend.video_model_prompt import assemble
        w=self.wire()
        catalog={'A':dict(name='警官',asset_type='CHARACTER'),
                 'B':dict(name='值班警察',asset_type='CHARACTER'),
                 'LOC_A':dict(name='魔法学院城门',asset_type='LOCATION'),
                 'LOC_B':dict(name='当代市区',asset_type='LOCATION')}
        project=dict(project_type='domestic',source=dict(dialogue_language='zh'))
        shots=w['segment']['shots']
        shots[0]['video_direction']+=' A modern American police uniform is visible.'
        shots[1]['scene_ref']='LOC_B'
        navy,local=duty_shots(project,shots,w['visual_binding_directory'],catalog,{})
        self.assertEqual(navy,{'2':['BIND_B']})
        self.assertEqual(local,{'1':{'fantasy':['BIND_A']}})
        shots[1]['scene_ref']='LOC_A'  # the renderer fixture has a single location image
        w.update(wardrobe_scoped=True,navy_wardrobe_shots=navy,local_attire_shots=local)
        _,final=assemble(copy.deepcopy(w),'Photorealistic.','9:16',3)
        _,manual=assemble(copy.deepcopy(w),'Photorealistic.','9:16',3,final)
        for prompt in (final,manual):
            first,second=prompt.split('[Shot 2]',1)
            self.assertIn(WORLD_SHOT_PREFIX+'<Subject 1>',first)
            self.assertIn('fantasy realm',first)
            self.assertNotIn('American police uniform',prompt)
            self.assertNotIn(NAVY_SHOT_PREFIX,first)
            self.assertIn(NAVY_SHOT_PREFIX,second)
            self.assertNotIn(WORLD_SHOT_PREFIX,second)
            self.assertEqual(prompt.count(PLAIN_SERVICE),1)
            self.assertEqual(re.findall(r'<d>\[Chinese\] (.*?)</d>',prompt),['请听我','说完。'])
            self.assertIn('<Audio 1>',prompt)

    def test_no_imported_service_uniform_for_an_english_or_magical_project(self):
        from backend import assets,visual_style
        from backend.uniform_visual_rules import image_wardrobe, WORLD_IMAGES, NAVY_IMAGE, CIVILIAN, world_visual_prose
        project=dict(project_type='overseas',source=dict(dialogue_language='en'))
        officer=dict(asset_type='CHARACTER',name='Guard Captain')
        outfit=dict(asset_id='L',asset_type='LOOK',name='ceremonial guard')
        for setting,expected in [('','source'),('【世界观设定】\n西幻魔法王国','fantasy'),
                                 ('Era: Medieval Europe','period'),('时代背景：未来世界','future'),
                                 ('World setting: present-day London','modern')]:
            project['draft']={'analysis_materials':setting}
            self.assertEqual(image_wardrobe(project,outfit,officer),WORLD_IMAGES[expected])
            for local in (True,False):
                rules=assets.render_rules(outfit,officer,local_person=local,project=project)
                prompt=visual_style.image_prompt(project,'Original identity.',rules,asset=outfit)
                self.assertEqual(prompt.count(WORLD_IMAGES[expected]),1)
                self.assertNotIn(CIVILIAN,prompt)
                self.assertNotIn(NAVY_IMAGE,prompt)
                self.assertEqual(visual_style.image_prompt(project,prompt,rules,asset=outfit),prompt)
        line='<d>[English] My American police uniform.</d> The sign reads "POLICE".'
        self.assertEqual(world_visual_prose(line,{'fantasy'}),line)
        self.assertEqual(world_visual_prose('American police uniform',{'modern'}),'American police uniform')
        self.assertEqual(world_visual_prose('American police uniform',{'disguise'}),'American police uniform')
        self.assertEqual(image_wardrobe(project,dict(outfit,name='便衣行动'),officer),WORLD_IMAGES['disguise'])

    def test_service_context_is_not_a_reason_to_add_a_person(self):
        from backend.uniform_visual_rules import duty_shots,image_wardrobe
        project=dict(project_type='overseas',source=dict(dialogue_language='en'),
                     draft=dict(analysis_materials='世界观：魔法城邦'))
        background=[dict(description=d) for d in (
            '城卫站在门边。','她只听见门外警察的声音。','他对护卫下令。','她说“警察进门了”。',
            'A guardrail is visible.', 'The guards remain off-screen.','A guard steps forward.')]
        self.assertEqual(duty_shots(project,background,[],{},{}),({},{'1':{'fantasy':[]},'7':{'fantasy':[]}}))
        self.assertEqual(image_wardrobe(project,dict(name='警察的女儿',asset_type='CHARACTER')),'')
        self.assertEqual(image_wardrobe(project,dict(name='警察局',asset_type='LOCATION')),'')
        catalog={'A':dict(name='security guard',asset_type='CHARACTER'),
                 'R':dict(name='现代伦敦公寓',asset_type='LOCATION')}
        shots=[dict(scene_ref='R',visible_characters=[{'binding_ref':'v'}]),
               dict(scene_ref='R',visible_characters=[],dialogue=[dict(speaker_ref='A')])]
        assignments=duty_shots(project,shots,[dict(person_ref='A',binding_ref='v')],catalog,{})
        self.assertEqual(assignments,({},{'1':{'modern':['v']}}))

    def test_uniform_rule_uses_locked_role_or_visible_shot_action(self):
        from backend.uniform_visual_rules import CIVILIAN_VIDEO as CIVILIAN, VIDEO_EN
        from backend.video_six_fields import segment_constraints

        wire = self.wire()
        wire['dialogue'][0]['text'] = '叫警察'
        wire['segment']['shots'][0]['video_direction'] += ' A guardrail is visible.'
        self.assertNotIn(VIDEO_EN, segment_constraints(wire))
        wire['segment']['shots'][0]['video_direction'] += ' A bodyguard stands offscreen.'
        self.assertNotIn(VIDEO_EN, segment_constraints(wire))
        wire['segment']['shots'][0]['video_direction'] += ' A bodyguard stands beside it.'
        assembled=render_fields(compile_fields(wire))
        self.assertEqual(assembled.count(CIVILIAN),1)
        wire['uniform_role_present'] = True
        self.assertIn(CIVILIAN, segment_constraints(wire))

    def test_domestic_duty_template_respects_the_actual_shot_cast_and_setting(self):
        from backend.uniform_visual_rules import CIVILIAN_VIDEO, NAVY_SHOT_PREFIX, navy_shots
        from backend.video_model_prompt import assemble

        wire = self.wire()
        catalog = {'A':{'name':'带队警官','asset_type':'CHARACTER'},
                   'B':{'name':'学校保安','asset_type':'CHARACTER'},
                   'LOC_A':{'name':'宴会厅','asset_type':'LOCATION'}}
        domestic = {'project_type':'domestic','source':{'dialogue_language':'zh'}}
        shots = wire['segment']['shots']
        directory = wire['visual_binding_directory']
        self.assertEqual(navy_shots(domestic, shots, directory, catalog, {}),
                         {'1':['BIND_A'],'2':['BIND_B']})
        across_settings=copy.deepcopy(shots)
        across_settings[1]['scene_ref']='LOC_OLD'
        catalog['LOC_OLD']={'name':'明朝街市','asset_type':'LOCATION'}
        self.assertEqual(navy_shots(domestic, across_settings, directory, catalog, {}), {'1':['BIND_A']})
        foreign = {'project_type':'overseas','source':{'dialogue_language':'en'}}
        self.assertEqual(navy_shots(foreign, shots, directory, catalog, {}), {})
        older_domestic = {**domestic,'draft':{'analysis_materials':'时代：民国上海'}}
        self.assertEqual(navy_shots(older_domestic, shots, directory, catalog, {}), {})
        catalog['LA']={'name':'带队警官便衣侦查','asset_type':'LOOK'}
        self.assertEqual(navy_shots(domestic, shots, directory, catalog, {}), {'2':['BIND_B']})
        background = [{'description':'警方和学校保安正在紧张搜寻。'}]
        self.assertEqual(navy_shots(domestic, background, [], catalog, {}), {'1':[]})
        self.assertEqual(navy_shots(domestic, [{'description':'只听见保安在外面走过。'}], [], catalog, {}), {})

        shots[0]['video_direction'] += ' The visible officers wear neutral contemporary police duty clothing.'
        wire.update(wardrobe_scoped=True, navy_wardrobe_shots={'1':['BIND_A']},
                    uniform_role_present=True)
        _, prompt = assemble(copy.deepcopy(wire), 'Photorealistic.', '9:16', 3)
        _, manual = assemble(copy.deepcopy(wire), 'Photorealistic.', '9:16', 3, prompt)
        for text in (prompt, manual):
            self.assertEqual(text.count(NAVY_SHOT_PREFIX),1)
            self.assertIn(NAVY_SHOT_PREFIX+'<Subject 1>',text.split('[Shot 2]')[0])
            self.assertNotIn(CIVILIAN_VIDEO,text)
            self.assertNotIn('neutral contemporary police duty clothing',text)
            self.assertEqual(re.findall(r'<d>\[Chinese\] (.*?)</d>',text),['请听我','说完。'])

    def test_duty_video_separates_identity_and_shot_clothing_and_keeps_vehicle_actions(self):
        from backend.uniform_visual_rules import NAVY_PLAIN, UNMARKED_VEHICLE, legacy_duty_frame_risk, navy_vehicle_shots
        from backend.video_model_prompt import apply_queued_duty_visuals, assemble

        project = {'project_type':'domestic','source':{'dialogue_language':'zh'}}
        wire = self.wire()
        first,second = wire['segment']['shots']
        first['video_direction'] += ' The police car pulls up. Its siren sounds once.'
        second['video_direction'] += ' Only the siren of a police car is audible outside.'
        self.assertEqual(navy_vehicle_shots(project,[first,second],{}),['1'])
        self.assertEqual(navy_vehicle_shots({**project,'project_type':'overseas'},[first,second],{}),[])
        self.assertEqual(navy_vehicle_shots(project,[first],{'LOC_A':{'name':'明朝街市'}}),[])
        wire.update(wardrobe_scoped=True,navy_wardrobe_shots={'1':['BIND_A']},navy_vehicle_shots=['1'])
        fields,prompt = assemble(copy.deepcopy(wire),'Photorealistic.','9:16',3)
        self.assertIn('<Subject 1> is the character or group in <Picture 1>; retain facial identity',prompt)
        self.assertIn('<Subject 2> is the character or group in <Picture 2>; preserve its identity and base outfit',prompt)
        first_text,second_text=prompt.split('[Shot 2]',1)
        self.assertIn('The unmarked car pulls up. Its siren sounds once.',first_text)
        self.assertIn(NAVY_PLAIN,first_text)
        self.assertIn(UNMARKED_VEHICLE,first_text)
        self.assertNotIn(UNMARKED_VEHICLE,second_text)
        self.assertFalse(legacy_duty_frame_risk(prompt))
        self.assertTrue(legacy_duty_frame_risk('Execution: A police car pulls up. Its siren sounds once.'))

        old = copy.deepcopy(wire)
        del old['navy_vehicle_shots']
        old['navy_wardrobe_shots']={}
        fields, previous = assemble(copy.deepcopy(old),'Photorealistic.','9:16',3)
        previous = previous.replace('请听我','请听我 police car')
        previous = previous.replace('Its siren sounds once.', 'Its siren sounds once. On a sign, show “police car”.')
        old['navy_wardrobe_shots']=wire['navy_wardrobe_shots']
        request={'prompt':previous, 'references':['same images'], 'audio_references':['same recording'],
                 'prompt_assembly':{'model_language_policy':'frozen','raw_prompt':json.dumps(old),'final_fields':fields}}
        apply_queued_duty_visuals(request,project,{'_segment':old['segment']})
        self.assertIn('<d>[Chinese] 请听我 police car</d>',request['prompt'])
        self.assertIn('“police car”',request['prompt'])
        self.assertIn('The unmarked car pulls up',request['prompt'])
        self.assertEqual(request['references'],['same images'])
        self.assertEqual(request['audio_references'],['same recording'])
        updated=copy.deepcopy(request)
        apply_queued_duty_visuals(request,project,{'_segment':old['segment']})
        self.assertEqual(request,updated)

    def test_duty_image_dispatch_passes_exact_file_without_replacing_an_identity_reference(self):
        from contextlib import nullcontext
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from backend.media import MediaService
        from backend.uniform_visual_rules import NAVY_IMAGE, NAVY_REFERENCE_SHA256, NAVY_REFERENCE_USE
        from backend.media_providers import MediaProvider
        from backend.qwen_graph import build

        person={'asset_id':'A','name':'学校女保安','asset_type':'CHARACTER','definition':{'face_description':'Distinct face'}}
        look={'asset_id':'L','name':'值班装','asset_type':'LOOK','parent_asset_id':'A'}
        project={'id':'P','project_type':'domestic','source':{'dialogue_language':'zh'},
                 'assets':[person,look],'asset_prompts':{'L':{'text':'A middle-aged woman with a square jaw and short hair.'}}}
        profile={'mode':'real','protocol':'comfyui','supports_outfit_reference':True}
        body={'asset_ids':['L'],'expected_provider_mode':'real','_deferred_continuation':True}
        with TemporaryDirectory() as folder:
            service=object.__new__(MediaService)
            service.store=SimpleNamespace(root=Path(folder),lock=nullcontext(),project=lambda pid:project)
            service._identity=lambda *args:('key','hash',None)
            service._admit=lambda *args:profile
            service._selected=lambda *args:(None, {'code':'APPROVED_IMAGE_REQUIRED'})
            service._image_input=lambda *args:('existing-asset-fingerprint',[])
            service._enqueue=lambda project,body,key,digest,profile,inputs:inputs
            _, request, fingerprint=service.start_image('P',body)[0]
            self.assertEqual(fingerprint,'existing-asset-fingerprint')
            self.assertIn(NAVY_IMAGE,request['prompt'])
            self.assertIn(NAVY_REFERENCE_USE,request['prompt'])
            self.assertNotIn('approved image as the identity reference',request['prompt'])
            ref,=MediaProvider(data_root=Path(folder))._refs(request)
            self.assertEqual(ref['sha256'],NAVY_REFERENCE_SHA256)
            graph=build(request['prompt'],'offline',references=[ref['name']])
            self.assertIn('images.image_1',graph['4']['inputs'])

            original={'asset_id':'OWN','relative_path':'media/personal-reference.png'}
            service._image_input=lambda *args:('existing-asset-fingerprint',[original])
            _, request, _=service.start_image('P',body)[0]
            self.assertEqual(request['references'],[original])
            self.assertIn('approved image as the identity reference',request['prompt'])
            self.assertNotIn(NAVY_REFERENCE_USE,request['prompt'])

            project.update(project_type='overseas',source={'dialogue_language':'en'})
            service._image_input=lambda *args:('existing-asset-fingerprint',[])
            _, request, _=service.start_image('P',body)[0]
            self.assertEqual(request['references'],[])
            self.assertNotIn(NAVY_IMAGE,request['prompt'])

    def test_image_rendering_replaces_only_its_previous_uniform_clause(self):
        from backend import assets, visual_style
        from backend.uniform_visual_rules import CIVILIAN, EN, IMAGE_WRITING_EXCEPTION, PREVIOUS_IMAGE_RULE, PREVIOUS_IMAGE_WRITING_EXCEPTION

        person = {'asset_id':'CHR_A', 'name':'Bodyguard', 'asset_type':'CHARACTER'}
        look = {'asset_id':'LOOK_A', 'name':'Bodyguard', 'asset_type':'LOOK', 'parent_asset_id':'CHR_A'}
        setting = {'asset_id':'LOC_A', 'name':'Hall', 'asset_type':'LOCATION'}
        for asset, parent, local_person in ((setting, None, False), (look, person, True)):
            with self.subTest(local_person=local_person):
                rules = assets.render_rules(asset, parent, local_person=local_person)
                design = 'Preserve this source-supported composition.'
                final = visual_style.image_prompt({}, design, rules)
                uniform, prior = EN, PREVIOUS_IMAGE_RULE
                if local_person:
                    uniform = CIVILIAN
                    prior = PREVIOUS_IMAGE_RULE.removesuffix(PREVIOUS_IMAGE_WRITING_EXCEPTION) + '.'
                    self.assertNotIn(IMAGE_WRITING_EXCEPTION, final)
                self.assertIn(uniform, final)
                self.assertEqual(visual_style.image_prompt({}, final.replace(uniform, prior), rules), final)
                self.assertEqual(final.count(design), 1)

    def test_image_prop_marks_are_scoped_and_keep_the_scripted_lettering(self):
        from backend import assets, visual_style
        from backend.qwen_graph import build
        from backend.uniform_visual_rules import PROP_MARKS_AND_WRITING_EN

        for name in ('琼州府公文', 'ID credential', '官印', 'Door sign'):
            with self.subTest(name=name):
                asset = {'asset_id':'PROP_A', 'asset_type':'PROP', 'name':name}
                design = 'Preserve the issued object and its original lettering “琼州府专供”.'
                rules = assets.render_rules(asset)
                old_prompt = visual_style.image_prompt({}, design, rules)
                self.assertNotIn(PROP_MARKS_AND_WRITING_EN, old_prompt)
                final = visual_style.image_prompt({}, old_prompt, rules, asset=asset)
                self.assertEqual(final.count(PROP_MARKS_AND_WRITING_EN), 1)
                self.assertEqual(final.count(design), 1)
                self.assertEqual(visual_style.image_prompt({}, final, rules, asset=asset), final)
                graph = build(final, 'offline-check')
                self.assertEqual(graph['4']['inputs']['prompt'], final)

    def test_video_prop_marks_apply_without_uniforms_and_keep_the_physical_text(self):
        from backend import shot_text_literals
        from backend.uniform_visual_rules import PROP_MARKS_AND_WRITING_EN, VIDEO_EN
        from backend.video_model_prompt import assemble

        wire = self.wire()
        wire['segment']['video_prompt_fields'].update(
            shot_authority_contract=shot_text_literals.CONTRACT,
            shot_text_directory={'1':[{'id':'TEXT_1', 'text':'琼州府专供', 'carrier':'physical sign or document'}]},
        )
        shot = wire['segment']['shots'][0]
        shot['video_direction'] += ' BIND_A sets PROP_C on the table. It bears the lettering {{TEXT_1}}.'
        shot['prop_refs'] = ['PROP_C']
        wire['image_directory'].append({'asset_id':'PROP_C', 'asset_type':'PROP'})
        _, final = assemble(copy.deepcopy(wire), 'Photorealistic.', '9:16', 4)
        _, edited = assemble(copy.deepcopy(wire), 'Photorealistic.', '9:16', 4, final)
        for prompt in (final, edited):
            self.assertEqual(prompt.count(PROP_MARKS_AND_WRITING_EN), 1)
            self.assertNotIn(VIDEO_EN, prompt)
            self.assertIn('<Subject 4> is the prop, the prop in <Picture 4>', prompt)
            self.assertRegex(prompt, r'“琼州府专供” \(visible only on .*sign or document\)')
            self.assertEqual(re.findall(r'<d>\[Chinese\] (.*?)</d>', prompt), ['请听我', '说完。'])

    def test_prop_mark_rules_require_a_locked_prop_in_automatic_and_manual_prompts(self):
        from backend.uniform_visual_rules import CIVILIAN_VIDEO as CIVILIAN, PROP_MARKS_AND_WRITING_EN, VIDEO_EN
        from backend.video_model_prompt import assemble
        from backend.video_six_fields import segment_constraints

        wire = self.wire()
        wire['asset_labels'] = {'PROP_X':'官印'}
        wire['dialogue'][0]['text'] = '找警察'
        wire['dialogue'][1]['text'] = '看证件'
        linked_shot = wire['segment']['shots'][0]
        linked_shot['video_direction'] += ' A national emblem can be seen on the certificate.'
        _, final = assemble(copy.deepcopy(wire), 'Photorealistic.', '9:16', 3)
        self.assertNotIn(PROP_MARKS_AND_WRITING_EN, final)
        self.assertNotIn(VIDEO_EN, final)
        manual = final.replace('[Shot 1]\n', '[Shot 1]\nA passport rests on the table.\n')
        _, edited = assemble(copy.deepcopy(wire), 'Photorealistic.', '9:16', 3, manual)
        self.assertNotIn(PROP_MARKS_AND_WRITING_EN, edited)
        self.assertIn('A passport rests on the table.', edited)
        linked_shot['prop_refs'] = ['PROP_X']
        wire['uniform_context'] = ['bodyguard']
        rules = segment_constraints(wire)
        self.assertIn(PROP_MARKS_AND_WRITING_EN, rules)
        self.assertIn(CIVILIAN, rules)
        linked_shot['prop_refs'] = []
        wire['text_only_props'] = {'PROP_Y':'A door sign above the handle.'}
        self.assertNotIn(PROP_MARKS_AND_WRITING_EN, segment_constraints(wire))
        linked_shot['prop_refs'] = ['PROP_Y']
        self.assertIn(PROP_MARKS_AND_WRITING_EN, segment_constraints(wire))

    def test_continuation_names_real_clip_not_the_silent_intervening_clip(self):
        from backend.video_six_fields import compile_manual_prompt

        wire = self.wire()
        wire['dialogue'][-1]['_continues_after'] = True
        wire['clip_speech_links'] = {'out':{'segment':'SEG0009','shot':2,'gap':1}}
        speech = {}
        fields = compile_fields(wire, speech)
        old = render_fields(fields).replace('The next words of this turn are assigned to segment 9, shot 2.',
                                            'The last assigned line continues in the next clip.')
        final = compile_manual_prompt(old, wire, fields, speech)
        self.assertIn('assigned to segment 9, shot 2', final)
        self.assertNotIn('continues in the next clip', final)
        self.assertEqual(re.findall(r'<d>\[Chinese\] (.*?)</d>',final), ['请听我','说完。'])

    def test_group_reaction_stays_in_the_existing_shot_in_auto_and_manual(self):
        from backend.video_six_fields import compile_manual_prompt

        wire = self.wire()
        legacy_cut = 'After she finishes, cut directly to the guests reacting as a group: they gasp and grip the table.'
        wire['segment']['shots'][0]['video_direction'] += ' ' + legacy_cut
        speech = {}
        fields = compile_fields(wire, speech)
        generated = render_fields(fields)
        manual = compile_manual_prompt(generated.replace('With the line complete, keep the existing framing as the guests react as a group: they gasp and grip the table.', legacy_cut), wire, fields, speech)
        for message in (generated, manual):
            self.assertIn('the guests react as a group: they gasp and grip the table', message)
            self.assertNotIn('cut directly to', message)
            self.assertEqual(re.findall(r'^\[Shot \d+\]', message, re.M), ['[Shot 1]','[Shot 2]'])
            self.assertIn('At 00:04.000,', message)

    def test_silent_clip_only_accepts_a_source_supported_delivery_at_a_natural_break(self):
        from backend.dialogue_continuation import apply_bridges, bridge_moves, clip_links

        prefix, suffix = 'I saw it, ', 'but they already left.'
        turn = {'turn_ref':'T', 'speaker_ref':'A', 'source_paragraph_id':'P22', 'voice_mode':'spoken',
                'pause_candidate_offsets':[len(prefix)], 'text':prefix+suffix}
        shot = {'start':0, 'end':10, 'scene_ref':'LOC_A', 'source_paragraph_ids':['P22'],
                'visible_characters':[{'binding_ref':'BIND_A'}], 'director_plan':'Day, BIND_A finishes her statement.'}
        segments = [{'shots':[{**copy.deepcopy(shot), 'dialogue':parts}]} for parts in (
            [{'turn_ref':'T','part_start':0,'part_end':len(prefix)}], [],
            [{'turn_ref':'T','part_start':len(prefix),'part_end':len(prefix+suffix)}],
        )]
        before = copy.deepcopy(segments)
        bindings = {'BIND_A':{'person_ref':'A'}}
        moves = bridge_moves(segments, {'T':turn}, bindings)
        self.assertEqual(segments, before)
        self.assertEqual(len(moves), 1)
        apply_bridges(segments, moves)
        self.assertEqual(segments[1]['shots'][0]['dialogue'], before[2]['shots'][0]['dialogue'])
        self.assertEqual(segments[2]['shots'][0]['dialogue'], [])
        ids = ['SEG0001','SEG0002','SEG0003']
        self.assertEqual(clip_links(segments, ids)[ids[0]]['out']['segment'], ids[1])
        before[1]['shots'][0]['source_paragraph_ids'] = ['P23']
        self.assertEqual(bridge_moves(before, {'T':turn}, bindings), [])
        self.assertEqual(clip_links(before, ids)[ids[0]]['out']['segment'], ids[2])

    def test_silent_shot_does_not_keep_a_reassigned_speech_instruction(self):
        wire = self.wire()
        wire['dialogue'] = []
        first, second = wire['segment']['shots']
        first.update(dialogue=[], director_plan='夜晚，BIND_A在桌边看向OFFSCREEN(B)。',
                     video_direction='Night, hold a medium close-up of BIND_A as she completes her statement toward OFFSCREEN(B), who remains off camera. She puts the cup down.')
        second['dialogue'] = []
        wire['segment']['video_prompt_fields']['summary'] = '[reference generation] BIND_A finishes her statement, then BIND_B looks up.'
        fields = compile_fields(wire)
        self.assertNotIn('completes her statement', fields['detailed_description'])
        self.assertIn('as she faces off-screen <Subject 2>, who remains off camera', fields['detailed_description'])
        self.assertIn('She puts the cup down.', fields['detailed_description'])
        self.assertIn('<Subject 1> remains silent, then <Subject 2> looks up.', fields['summary'])
        self.assertNotIn('<d>', render_fields(fields))

    def test_manual_action_and_audio_in_another_shot_are_preserved(self):
        from backend.video_six_fields import compile_manual_prompt
        wire = self.wire()
        wire['dialogue'][0].update(text='请听我。', part_end=4)
        wire['dialogue'] = [wire['dialogue'][0]]
        wire['segment']['shots'][0]['dialogue'][0]['part_end'] = 4
        wire['segment']['shots'][1]['dialogue'] = []
        speech = {}
        fields = compile_fields(wire, speech)
        draft = render_fields(fields).replace(
            '[Shot 2] At 00:04.000,',
            '[Shot 2] At 00:04.000, <Subject 2> resumes speaking and lifts the cup.')
        final = compile_manual_prompt(draft, wire, fields, speech)
        self.assertIn('<Subject 2> remains silent and lifts the cup.', final)
        self.assertIn('referenced from <Audio 1>: <d>[Chinese] 请听我。</d>', final)

    def test_silent_cleanup_keeps_an_earlier_speech_reference_and_nonverbal_action(self):
        from backend.video_mouth_policy import clean_motion_prose
        action = 'After <Subject 1> finishes her statement, <Subject 2> gasps and grips the coat.'
        self.assertEqual(clean_motion_prose(action, silent_shot=True), action)
        quoted = 'The card reads "She completes her statement".'
        self.assertEqual(clean_motion_prose(quoted, silent_shot=True), quoted)

    def test_timed_voice_carries_over_an_empty_dialogue_list(self):
        wire = self.wire()
        wire['dialogue'][0].update(text='请听我说完。', part_end=6, end=5)
        wire['dialogue'] = [wire['dialogue'][0]]
        wire['segment']['shots'][0]['dialogue'][0]['part_end'] = 6
        second = wire['segment']['shots'][1]
        second.update(dialogue=[], director_plan='夜晚，BIND_B看向画外的OFFSCREEN(A)。',
                      video_direction='Night, BIND_B looks at OFFSCREEN(A) as she finishes her statement.')
        result = compile_fields(wire)['detailed_description'].split('[Shot 2]')[1]
        self.assertIn('as she finishes her statement', result)
        self.assertNotIn('No speech, narration', result)

    def test_scene_scoped_injury_survives_render_without_becoming_speech_or_another_persons_state(self):
        wire=self.wire()
        shots=wire['segment']['shots']
        shots[0].update(director_plan='BIND_A 左腕受伤，右手推开门。',
                        video_direction='BIND_A holds the injured left wrist still and opens the door with the right hand.')
        def render(first, second):
            shots[1].update(director_plan=first,video_direction=second)
            return render_fields(compile_fields(wire))
        reaction=render('BIND_B 闭口看向门边。','BIND_B looks at the doorway with lips closed.')
        self.assertIn('<Subject 1> holds the injured left wrist',reaction)
        self.assertNotIn('injured',reaction.split('Execution: <Subject 2>',1)[1])
        self.assertEqual(re.findall(r'<d>\[Chinese\] (.*?)</d>',reaction),['请听我','说完。'])
        shots[1]['visible_characters']=[{'binding_ref':'BIND_A'}]
        treated=render('BIND_A 护着刚包扎的左腕。','BIND_A cradles the newly bandaged left wrist.')
        self.assertIn('Execution: <Subject 1> cradles the newly bandaged left wrist.',treated)
        shots[1]['scene_ref']='LOC_NEW'
        fresh=render('BIND_A 转身看窗。','BIND_A turns to the window.')
        self.assertIn('Execution: <Subject 1> turns to the window.',fresh)
        self.assertNotIn('bandaged',fresh)
    def test_removed_layer_persists_until_redressed_without_changing_reference_or_dialogue(self):
        wire=self.wire()
        first,second=wire['segment']['shots']
        second['visible_characters']=[{'binding_ref':'BIND_A'}]
        first.update(director_plan='BIND_A 脱下外套挂在椅背。',video_direction='BIND_A takes off the coat and hangs it on the chair.')
        for cn,en in [('BIND_A 的外套仍挂在椅背。','BIND_A sits down; the coat stays off, on the chair.'),
                      ('BIND_A 取回外套重新穿上。','BIND_A retrieves the coat and puts it back on.')]:
            second.update(director_plan=cn,video_direction=en)
            prompt=render_fields(compile_fields(wire))
            self.assertIn(en.replace('BIND_A','<Subject 1>'),prompt)
            self.assertEqual(prompt.count('takes off the coat'),1)
            self.assertEqual(re.findall(r'<d>\[Chinese\] (.*?)</d>',prompt),['请听我','说完。'])
            self.assertIn('base outfit with the layers worn or removed as directed',prompt)

    def test_voiceover_closes_visible_speakers_mouth(self):
        from backend.prompt_compaction import compact_prompt
        wire=self.wire();wire['dialogue'][0]['voice_mode']='internal'
        prompt=compact_prompt(render_fields(compile_fields(wire)))
        self.assertIn('says in an off-screen voiceover as an internal voice',prompt)
        shot_one=prompt.split('[Shot 1]\n',1)[1].split('[Shot 2]',1)[0]
        self.assertIn('During this voice-only line, every visible person keeps lips closed throughout the words; no visible lip-sync. Including <Subject 1>.',shot_one)
        self.assertNotIn('<Subject 1> lip-syncs this line',shot_one)
        self.assertIn('Only a specific source-required nonverbal mouth action may open the mouth; never turn it into speech or lip-sync.',prompt)
        self.assertIn('referenced from <Audio 1>: <d>[Chinese] 请听我</d>',prompt)

    def test_same_visible_actor_lip_syncs_speech_and_keeps_closed_for_inner_voice(self):
        from backend.prompt_compaction import compact_prompt
        wire=self.wire()
        first, second=wire['segment']['shots']
        first['dialogue'][0].update(part_end=4)
        second['visible_characters']=[{'binding_ref':'BIND_A'}]
        second.update(director_plan='BIND_A 抬眼，保持闭口。',video_direction='BIND_A looks up with lips closed.')
        second['dialogue'][0].update(turn_ref='INNER',part_start=0,part_end=5)
        wire['dialogue'][0].update(text='我没事。',part_end=4,voice_mode='spoken')
        wire['dialogue'][1].update(turn_ref='INNER',text='他在骗我。',part_start=0,part_end=5,
                                  voice_mode='internal',delivery='source')
        result=compact_prompt(render_fields(compile_fields(wire)))
        spoken, inner=[line for line in result.splitlines() if line.startswith('At ') and '<d>' in line]
        self.assertIn('<Subject 1> (S1) says,',spoken)
        self.assertIn('referenced from <Audio 1>: <d>[Chinese] 我没事。</d>',spoken)
        self.assertNotIn('keeps lips closed',spoken)
        self.assertIn('<Subject 1> (S1) says in an off-screen voiceover as an internal voice',inner)
        self.assertIn('referenced from <Audio 1>: <d>[Chinese] 他在骗我。</d>',inner)
        shot_one,shot_two=result.split('[Shot 2] At 00:04.000,',1)
        self.assertIn('<Subject 1> lip-syncs this line while the mouth is in frame',shot_one)
        self.assertNotIn('During this voice-only line',shot_one)
        self.assertIn('During this voice-only line, every visible person keeps lips closed throughout the words; no visible lip-sync. Including <Subject 1>.',shot_two)
        self.assertNotIn('<Subject 1> lip-syncs this line',shot_two)

    def test_locked_addressee_is_rendered_without_changing_words(self):
        wire=self.wire()
        for shot,line in zip(wire['segment']['shots'],wire['dialogue']):
            shot['dialogue'][0]['addressee_ref']='B';line['addressee_ref']='B'
        prompt=render_fields(compile_fields(wire))
        self.assertIn('<Subject 1> (S1) says to <Subject 2>',prompt)
        self.assertIn('says from off-screen to <Subject 2>',prompt)
        self.assertEqual(re.findall(r'<d>\[Chinese\] (.*?)</d>',prompt),['请听我','说完。'])
        shot_two=prompt.split('[Shot 2] At 00:04.000,',1)[1]
        self.assertIn('During this voice-only line, every visible person keeps lips closed throughout the words; no visible lip-sync. Including <Subject 2>.',shot_two)
        self.assertNotIn('<Subject 2> (S2) says',shot_two)
    def test_unseen_or_unknown_addressee_does_not_invent_visible_actor(self):
        wire=self.wire();wire['person_directory'].append({'person_ref':'C','name':'丙'})
        wire['segment']['shots'][0]['dialogue'][0]['addressee_ref']='C';wire['dialogue'][0]['addressee_ref']='C'
        prompt=render_fields(compile_fields(wire))
        self.assertIn('does not require the character to appear on screen',prompt)
        self.assertIn('says to <Subject 4>',prompt)
        wire['segment']['shots'][0]['dialogue'][0]['addressee_ref']='missing';wire['dialogue'][0]['addressee_ref']='missing'
        with self.assertRaisesRegex(ValueError,'对白对象'):compile_fields(wire)

    def test_addressee_uses_current_shot_outfit(self):
        wire = self.wire()
        first, second = wire['segment']['shots']
        first['visible_characters'].append({'binding_ref':'BIND_B'})
        first['video_direction'] += ' BIND_B listens with lips closed.'
        second['visible_characters'] = [{'binding_ref':'BIND_B_COATLESS'}]
        for field in ('director_plan','video_direction'):
            second[field] = second[field].replace('BIND_B','BIND_B_COATLESS')
        wire['visual_binding_directory'].append({'binding_ref':'BIND_B_COATLESS','person_ref':'B','look_ref':'LB2'})
        wire['image_directory'].append({'asset_id':'LB2','asset_type':'LOOK','matching_binding_refs':['BIND_B_COATLESS']})
        for shot,line in zip((first,second),wire['dialogue']):
            shot['dialogue'][0]['addressee_ref'] = line['addressee_ref'] = 'B'
        prompt = render_fields(compile_fields(wire))
        self.assertIn('says to <Subject 2>',prompt)
        self.assertIn('says from off-screen to <Subject 4>',prompt)
        self.assertEqual(re.findall(r'<d>\[Chinese\] (.*?)</d>',prompt),['请听我','说完。'])

    def test_offscreen_recipients_follow_first_dialogue_order(self):
        wire=self.wire();wire['person_directory'] += [{'person_ref':'C','name':'丙'},{'person_ref':'D','name':'丁'}]
        for shot,line,person in zip(wire['segment']['shots'],wire['dialogue'],('D','C')):
            shot['dialogue'][0]['addressee_ref']=person;line['addressee_ref']=person
        wire['segment']['shots'][1]['dialogue'][0]['turn_ref']='U';wire['dialogue'][1]['turn_ref']='U'
        fields=compile_fields(wire);prompt=render_fields(fields)
        definitions=fields['subject_definitions']
        # Newly issued English placeholder labels are derived from the
        # original person-directory order, not from their Chinese names.
        self.assertIn('<Subject 4> is the source character character 4, identified only as the addressee',definitions)
        self.assertIn('<Subject 5> is the source character character 3, identified only as the addressee',definitions)
        self.assertEqual(definitions.count('does not require the character to appear on screen'),2)
        self.assertNotRegex(definitions,r'[\u3400-\u9fff]')
        self.assertIn('<Subject 1> (S1) says to <Subject 4>',prompt)
        self.assertIn('<Subject 1> (S1) says from off-screen to <Subject 5>',prompt)
        self.assertEqual(re.findall(r'<d>\[Chinese\] (.*?)</d>',prompt),['请听我','说完。'])
    def test_unknown_addressee_and_old_plan_do_not_guess(self):
        wire=self.wire();wire['segment']['shots'][0]['dialogue'][0]['addressee_ref']=None;wire['dialogue'][0]['addressee_ref']=None
        prompt=render_fields(compile_fields(wire))
        self.assertNotIn('says to ',prompt)
        self.assertEqual(len(re.findall(r'<d>\[Chinese\] (.*?)</d>',prompt)),2)
    def test_turn_recipient_must_be_issued_and_stable_across_cuts(self):
        from backend.engine import Engine
        from unittest.mock import patch
        lines=[{'turn_ref':'T','part_start':0,'part_end':3,'start':0,'end':3,'addressee_ref':'B'},
               {'turn_ref':'T','part_start':3,'part_end':6,'start':4,'end':7,'addressee_ref':'B'}]
        shots=[{'start':0,'end':4,'dialogue':[lines[0]]},{'start':4,'end':10,'dialogue':[lines[1]]}]
        obj={'segments':[{'segment':{'shots':shots}}]}
        req={'payload':{'required_dialogue':[{'turn_ref':'T','char_length':6}],
                        'person_roster':[{'person_ref':'B'},{'person_ref':'C'}]},'system':''}
        with patch('backend.storyboard_coverage.check'),patch('backend.scene_reference_integrity.check'):
            Engine.__new__(Engine)._reference_check(obj,{'request':req})
            lines[1]['addressee_ref']='C'
            with self.assertRaisesRegex(ValueError,'对象不一致'):Engine.__new__(Engine)._reference_check(obj,{'request':req})
            lines[1]['addressee_ref']='missing'
            with self.assertRaisesRegex(ValueError,'未发行'):Engine.__new__(Engine)._reference_check(obj,{'request':req})
    def test_recipient_policy_fingerprint_preserves_legacy_expansion(self):
        from backend import storyboard_expansion as exp
        old={'plan':{'shots':[{'dialogue':[{'turn_ref':'T'}]}]}}
        self.assertEqual(exp.context_fingerprint(old),exp.native.digest({'contract':exp.EXPANSION_CONTRACT,'context':old}))
        new=copy.deepcopy(old);new['plan']['shots'][0]['dialogue'][0]['addressee_ref']=None
        self.assertEqual(exp.context_fingerprint(new),exp.native.digest({'contract':exp.EXPANSION_CONTRACT+'_DIALOGUE_RECIPIENT_V1','context':new}))
    def test_timing_repair_cannot_change_locked_recipient(self):
        from backend.storyboard_repair import _canonical_dialogue_parts
        item={'segment':{'shots':[{'dialogue':[{'turn_ref':'T','part_start':0,'part_end':3,'addressee_ref':'B'}]}]}}
        changed=copy.deepcopy(item);changed['segment']['shots'][0]['dialogue'][0]['addressee_ref']='C'
        self.assertNotEqual(_canonical_dialogue_parts([item],lock_delivery=True),_canonical_dialogue_parts([changed],lock_delivery=True))
    def test_duplicate_audio_owner_not_silently_overwritten(self):
        wire=self.wire();wire['audio_directory'].append({'speaker_ref':'A','tag':'Audio 2'})
        with self.assertRaisesRegex(ValueError,'音频绑定存在冲突'):compile_fields(wire)
    def test_axis_instructions_are_idempotent(self):
        system=apply('test',{},{});self.assertEqual(apply(system,{},{}),system)
        self.assertEqual(system.count(SPATIAL_PLANNING),1)
        from backend.directing_rules import STORYBOARD_FRAMING_RULES
        self.assertEqual(system.count(STORYBOARD_FRAMING_RULES),1)
        self.assertEqual(apply(system.replace(STORYBOARD_FRAMING_RULES,'STORYBOARD_FRAMING: obsolete'),{},{}),system)
        self.assertIn('Allocate enough time for normal speech',ORDERED)
        self.assertIn('Preserve the locked place, day/night and spatial axis',ORDERED)

    def test_shot_craft_replaces_the_old_optional_path_in_shared_rules(self):
        from backend.directing_rules import CAMERA_MOVE_DETAILS, STORYBOARD_FRAMING_RULES
        from backend.native import baseline_skill_text
        from backend.storyboard_repair import _scoped_directing_rules

        legacy = ('SPATIAL_CONTINUITY_PLAN_V1: When needed, describe start framing and path.\n'
                  'STORYBOARD_FRAMING: Old framing instructions.\n')
        planning = apply(legacy, {}, {})
        repair = _scoped_directing_rules({'system':legacy, 'plan_contract':True})
        for system in (planning, repair, baseline_skill_text('storyboard')):
            self.assertEqual(system.count(STORYBOARD_FRAMING_RULES), 1)
            self.assertEqual(system.count(CAMERA_MOVE_DETAILS), 1)
            self.assertIn('show its source-supported outcome or the affected person’s reaction', system)
            self.assertIn('Never add another cut inside a shot description', system)
            self.assertIn('Preserve locked framing and camera movement in a timing-only repair', system)
            self.assertNotIn('When needed, describe start framing', system)
        self.assertEqual(apply(planning, {}, {}), planning)

    def test_new_explicit_time_cannot_be_omitted_but_legacy_stays_valid(self):
        req={'payload':{'source_scene_roster':[{'scene_ref':'L','location_asset_ids':['L'],'source_paragraph_ids':['P']}],
                        'source_units':[{'paragraph_id':'P','kind':'scene','text':'1-1 房间 夜 内'}]},'system':''}
        scenes.prepare(req)
        result={'segments':[{'segment':{'shots':[{'scene_ref':'L','source_paragraph_ids':['P'],'director_plan':'人物回头'}]}}]}
        with self.assertRaisesRegex(ValueError,'缺少原稿明确的夜晚'):scenes.check(result,req)
        old=copy.deepcopy(req);old.pop('scene_time_prefix_contract');scenes.check(result,old)
        result['segments'][0]['segment']['shots'][0]['director_plan']='夜晚，人物回头'
        scenes.check(result,req)

if __name__=='__main__':unittest.main()
