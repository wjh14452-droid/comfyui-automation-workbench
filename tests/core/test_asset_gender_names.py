"""Name, identity and prompt must agree without changing catalog input fields."""
from unittest import TestCase
import copy
from backend import asset_identity as ai, assets
from backend import flow_prompts
from backend.text_rules import PERSON_NAMING_RULE, REPAIR_WARDROBE_RULE, ASSET_RULES, CATALOG_ASSET_RULES
from backend.speaker_voice_gender import _declared_identity

def kit(name='林夏', facts=None, clothes=None):
    c=dict(asset_id='CHR_1',asset_type='CHARACTER',name=name,definition=facts or {})
    a=dict(asset_id='LOOK_1',asset_type='LOOK',parent_asset_id='CHR_1',name='日常装',definition=clothes or {'look_slot':'LOOK_A'})
    b=dict(asset_id='LOOK_2',asset_type='LOOK',parent_asset_id='CHR_1',name='西装',definition={'look_slot':'LOOK_B'})
    p={'assets':[c,a,b],'asset_prompts':{},'source':{'text':''},'draft':{'text':'','confirmed_version':'v1','confirmed':True},'episodes':[]}
    return p,c,a,b

def mark(p,aid,text):
    p['asset_prompts'][aid]={'text':text,'input_sha256':assets.fingerprint(p,aid)}
def info(p):return ai.character_labels(p)['CHR_1']

class TestIdentityNames(TestCase):
    def test_all_catalog_and_repair_routes_include_one_rule(self):
        for policy in (ASSET_RULES,CATALOG_ASSET_RULES,REPAIR_WARDROBE_RULE):
            self.assertEqual(policy.count(PERSON_NAMING_RULE),1)
        self.assertIn('stable_visual_attributes',PERSON_NAMING_RULE)
    def test_same_role_across_costumes_and_arbitrary_names(self):
        for name, facts,gender in [
            ('林夏',{'gender':'female'},'女'),('林夏（女）',{'gender':'female'},'女'),
            ('Alex',{'lead_role':'male_lead'},'男'),('Alex',{'face_description':'五岁女孩，圆脸。'},'女'),
            ('程经理',{'face_description':'设计建议为成年男性，短发。'},'男'),
            ('Rae',{'stable_visual_attributes':['角色性别：女','女扮男装']},'女'),
            ('许医生',{'description':'陈安的母亲，医师。'},'女'),
            ('老师',{'stable_visual_attributes':['选角建议：男']},'男')]:
            p,c,a,b=kit(name,facts)
            old=copy.deepcopy(p)
            ctx=assets.FingerprintContext(p)
            names=ai.character_labels(p,ctx)
            self.assertIs(ai.character_labels(p,ctx),names)
            self.assertTrue(names['CHR_1']['name'].endswith('（'+gender+'）'))
            self.assertNotIn('）（',names['CHR_1']['name'])
            for k in [c,a,b]:
                found=ai.entry(k,ctx.by_id,names)
                self.assertEqual(found['character_label']['name'],names['CHR_1']['name'])
                self.assertTrue(found['expected_identity'].endswith(gender+'性'))
            self.assertEqual(p,old)
            self.assertEqual(ctx.fingerprint('LOOK_1'),assets.fingerprint(old,'LOOK_1'))
    def test_ambiguous_or_nonpeople(self):
        for facts in ({'crowd_reference':True},{'fixed_group':True},{'group_visual_policy':{'group_key':'x'}},
                      {'members':[{}]},{'entity_kind':'ANONYMOUS_CROWD'},{'entity_kind':'animal'},{'visual_form':'wolf'}):
            p,c,a,b=kit('演员',{'gender':'male',**facts})
            self.assertFalse(ai.character_labels(p))
        for k in ('PROP','VEHICLE','GROUP','VOICE','LOCATION'):
            self.assertFalse(ai.entry({'asset_type':k,'name':'女孩'}, {},{}))
        for fact in ('女主的司机','穿男士西装','成年男性的女儿站在一旁','男扮女装','女扮男装','女保镖身旁的司机'):
            p,c,a,b=kit('张某',{'description':fact})
            self.assertEqual(info(p)['gender'],'unknown',fact)
        self.assertEqual(info(kit('人物',{'lead_role':'female_lead','gender':'male'})[0])['basis'],'设定冲突')
    def test_only_current_owner_prompt_and_no_unrelated_words(self):
        p,c,a,b=kit()
        for term in ('His sister waits.','A male uniform, black fabric.',"A woman's jacket.",'A black coat near a woman.'):
            mark(p,'LOOK_1',term)
            self.assertEqual(info(p)['gender'],'unknown',term)
        mark(p,'LOOK_1','Cast a female performer for this role. A grey overcoat.')
        self.assertEqual(info(p)['basis'],'选角建议')
        self.assertEqual(ai.character_labels(p,prompt_rows=assets.prompt_rows(p)),ai.character_labels(p))
        self.assertEqual(info(p)['name'],'林夏（女）')
        self.assertEqual(_declared_identity(c),(None,None))
        mark(p,'LOOK_2','The character is male. A blue jacket.')
        self.assertEqual(info(p)['basis'],'设定冲突')
        b['name']='New jacket'
        self.assertEqual(info(p)['gender'],'female')
        a['name']='Old coat'
        self.assertEqual(info(p)['gender'],'unknown')
    def test_no_merging_names_and_group_look(self):
        p,c,a,b=kit('甲',{'gender':'male'})
        p['assets'].append(dict(c,asset_id='CHR_2',definition={'gender':'female'}))
        b['parent_asset_id']='CHR_2'
        labels=ai.character_labels(p)
        self.assertEqual([labels[k]['name'] for k in ('CHR_1','CHR_2')],['甲（男）','甲（女）'])
        b['definition']['crowd_reference']=True
        self.assertEqual(ai.entry(b,assets.catalog(p),labels),{})
    def test_shared_explicit_age_form_identity(self):
        p,c,a,b=kit('林夏',{'form_identity':'person-003','gender':'female','visual_form':'adult'})
        p['assets'].append(dict(c,asset_id='CHR_2',name='小时候',definition={'form_identity':'person-003','visual_form':'child'}))
        self.assertEqual(ai.character_labels(p)['CHR_2']['name'],'小时候（女）')
    def test_do_not_rewrite_the_model_response(self):
        p,c,a,b=kit(facts={'stable_visual_attributes':['角色性别：女']})
        row=info(p)
        for response in ['A boy in a blue coat. His hat is red.','A woman in a male disguise.',
                         'A man beside his daughter.','An empty hall.','A simple green jacket.']:
            self.assertEqual(ai.sync_prompt(response,row),response)
        text='A simple green jacket.'
        self.assertEqual(ai.sync_prompt(text,row),text)
        self.assertIn('female',ai.render_hint(row))
        q=copy.deepcopy(p)
        j={'kind':'asset_prompts','input_snapshot':p,'id':'test'}
        result={'prompts':[{'asset_id':'LOOK_1','image_prompt':'A simple green jacket.','design_suggestions':[]}]}
        flow_prompts.publish(None,q,j,result)
        saved=q['asset_prompts']['LOOK_1']
        self.assertEqual(saved['text'],text)
        self.assertIn(text,saved['assembled_prompt'])
        self.assertEqual(assets.prompt_row(q,'LOOK_1')['status'],'current')
        self.assertEqual(q['assets'],p['assets'])
        self.assertEqual(result['prompts'][0]['image_prompt'],'A simple green jacket.')

class TestPronounIdentity(TestCase):
    def test_single_person_legacy_prompts_are_projected_not_modified(self):
        spelling=[
            ('Dress a hotel concierge in navy. His tailored, pressed outfit includes a vest.', 'male'),
            ('Dress Avery for the opening. She is an adult with short hair. Give her a blue dress.', 'female'),
            ("Create Riley's everyday look for work. Preserve his thin face and auburn hair.", 'male'),
            ('Dress a nurse at a clinic. Preserve her short gray-white hair and bright eyes.', 'female'),
            ('Design a portrait for Taylor. Keep her light brown hair and expressive eyes.', 'female')]
        for text,g in spelling:
            p,c,a,b=kit('同一人')
            mark(p,'LOOK_1',text)
            self.assertEqual(info(p)['gender'],g,text)
            self.assertEqual(info(p)['basis'],'原提示词')
            self.assertEqual(ai.character_labels(p,prompt_rows=assets.prompt_rows(p)),ai.character_labels(p))
            self.assertEqual(p['asset_prompts']['LOOK_1']['text'],text)
            self.assertEqual(ai.entry(b,assets.catalog(p),ai.character_labels(p))['character_label']['gender'],g)
            a['name']='changed'
            self.assertEqual(info(p)['gender'],'unknown')
    def test_background_and_wardrobe_are_not_subject_declarations(self):
        unrelated=['His sister wears a jacket.','His pressed outfit is charcoal.','A kitchen. He has a pan.',
            'Dress a student in her partner’s jacket. He has a beard.', 'Dress the pair. Her outfit is green.',
            'Dress the driver standing beside a child. She has short hair.',
            'Create a crowd of people. His face should be visible.',
            'Dress the buyer. His sister wears a dark coat.',
            'Dress an adult disguised as a nurse. Preserve her round eyes.',
            'Dress a guard. A woman is behind the car. Her outfit is red.',
            'Dress the messenger. Keep the same vest as her supervisor.',
            'Dress the rider. A passenger approaches the gate. She has blue eyes.',
            'Dress the presenter standing next to a visitor. His outfit is blue.']
        for text in unrelated:
            p,c,a,b=kit()
            mark(p,'LOOK_1',text)
            self.assertEqual(info(p)['gender'],'unknown',text)
    def test_mixed_evidence_keeps_pipeline_open(self):
        p,c,a,b=kit()
        mark(p,'LOOK_1','Dress the manager. He is an adult. Preserve her short hair.')
        self.assertEqual(info(p)['basis'],'设定冲突')
        self.assertEqual(info(p)['name'],'林夏（性别未明）')
        self.assertEqual(ai.render_hint(info(p)),'')
        mark(p,'LOOK_1','Dress the manager. He is an adult.')
        mark(p,'LOOK_2','Dress the manager. She has long hair.')
        self.assertEqual(info(p)['basis'],'设定冲突')
    def test_api_casting_is_shared_across_looks_without_renaming_the_role(self):
        p,c,a,b=kit()
        initial=copy.deepcopy(p['assets'])
        req=assets.request(p,['LOOK_1','LOOK_2'])
        group=[v['casting_owner_id'] for v in req['payload']['assets']]
        self.assertEqual(group[0],group[1])
        self.assertIn('casting_gender',req['system'])
        first='A female performer in a male disguise. Her hair is hidden.'
        j={'id':'test','kind':'asset_prompts','input_snapshot':copy.deepcopy(p),'asset_ids':['LOOK_1']}
        parsed=flow_prompts.parse(j,{'prompts':[{'asset_id':'LOOK_1','image_prompt':first,'casting_gender':'female'}]},False)
        flow_prompts.publish(None,p,j,parsed)
        self.assertEqual(info(p)['name'],'林夏（女）')
        self.assertEqual(info(p)['basis'],'API 选角建议')
        second=assets.request(p,['LOOK_2'])['payload']['assets'][0]
        self.assertNotIn('casting_owner_id',second)
        self.assertIn('female',second['render_rules'])
        self.assertEqual(p['asset_prompts']['LOOK_1']['text'],first)
        self.assertEqual(p['assets'],initial)

    def test_unresolved_or_conflicting_casting_does_not_block_publication(self):
        for value in ('female','male','','unknown',None):
            p,c,a,b=kit()
            text='Dress a visitor wearing her brother’s jacket. He is tall.'
            j={'id':'test','kind':'asset_prompts','input_snapshot':copy.deepcopy(p),'asset_ids':['LOOK_1']}
            receipt={'asset_id':'LOOK_1','image_prompt':text}
            if value is not None:receipt['casting_gender']=value
            flow_prompts.publish(None,p,j,flow_prompts.parse(j,{'prompts':[receipt]},False))
            self.assertEqual(p['asset_prompts']['LOOK_1']['text'],text)
            self.assertEqual(assets.prompt_row(p,'LOOK_1')['status'],'current')
