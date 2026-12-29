"""Series-level projection is deterministic and independent of the title and IDs."""
import copy
import unittest
from backend import wardrobe_phase as wp
from backend.planning_batches import digest
from backend.catalog_wardrobe import check_wardrobe
from backend.catalog_task_contract import CatalogValidationError


def sample(second='▲昔日的总督Mira蜷缩在阴暗的牢房里。', *, first='▲Mira站在办公室窗前。',
           second_place='拘留所', tier='IMPORTANT', first_style='礼服', bridge='',
           layer='PRESENT', visible=True, extra=0):
    owner='CHR_212'
    person=dict(asset_id=owner, asset_type='CHARACTER',name='Mira', definition_status='LOCKED',
                definition=dict(role_tier=tier,visual_reference_required=True,source_name='Mira',
                                wardrobe_look_count=1+extra))
    clothes=[dict(asset_id='LOOK_%03d'%(40+i),asset_type='LOOK',parent_asset_id=owner,
                  name=first_style+str(i),definition_status='LOCKED',
                  definition=dict(look_slot='LOOK_A',wardrobe_base='灰色'+first_style+str(i),
                                  usage_rules={'episode_ids':['EP011']}),
                  evidence=['EP011:P000002'])for i in range(1+extra)]
    cat=[person]+clothes
    ss=[];batches=[];versions={}
    for i,(place,action) in enumerate([('办公室',first),(second_place,second)]):
        eid='EP%03d'%(11+i);sid=eid+'_SC001'
        items=[dict(id='P000001',kind='scene',text=place+' 日 内',speaker=''),
               dict(id='P000002',kind='action',text=action,speaker='')]
        versions[eid]=digest(items)
        ss.append(dict(episode_id=eid,locked_version=versions[eid],draft={'blocks':items}))
        r=dict(person_ref=owner,presence_type=('visible' if not i or visible else 'mentioned'),
               look_refs=[] if i else ['LOOK_040'],location_refs=['LOC_00'+str(i+1)],
               presence_rule=bridge if i else '')
        ep=dict(scenes=[dict(scene_id=sid,people=[r],place=place,time_layer=layer if i else 'PRESENT',
                 location_refs=r['location_refs'],source_paragraph_ids=['P000001','P000002'],
                 source_evidence_ids=['P000002'],source_end_id='P000002',return_to=None,prop_refs=[])],
                 unresolved=[dict(kind='MISSING_LOOK',target_ref=owner,source_evidence_ids=['P000002'],
                                  description='出镜人物缺少适用的造型。')] if i else [])
        batches.append(dict(source_versions={eid:versions[eid]},catalog_sha256=digest(cat),
                            relationships={'episodes':{eid:ep}}))
    return dict(frozen=dict(catalog=cat,source_versions=versions,catalog_sha256=digest(cat)),batches=batches),ss


class VerifiedPhase(unittest.TestCase):
    def test_detention_design_is_not_a_source_fact(self):
        stage,sources=sample()
        before=copy.deepcopy(stage)
        result=wp._project(stage,sources)
        self.assertEqual(len(result),1)
        a=stage['frozen']['catalog'][-1]
        self.assertEqual(a['parent_asset_id'],'CHR_212')
        self.assertEqual(a['definition']['description_origin'],'design_suggestion')
        self.assertEqual(a['evidence'],['EP012:P000002'])
        self.assertEqual(a['definition']['usage_rules']['episode_ids'],['EP012'])
        self.assertEqual(before['batches'][0]['relationships'],stage['batches'][0]['relationships'])
        self.assertEqual(wp._project(stage,sources),[])
        with self.assertRaises(CatalogValidationError):
            check_wardrobe(before['frozen']['catalog'],stage['frozen']['catalog'],sources,scene_repair=True)

    def test_empty_scope_stale_or_unconfirmed_never_publishes(self):
        stage,sources=sample()
        before=copy.deepcopy(stage)
        sources[0]['locked_version']='stale'
        self.assertEqual(wp._project(stage,sources),[])
        self.assertEqual(stage,before)
        stage,sources=sample()
        stage['frozen']['catalog'][0]['name']='Changed'
        self.assertEqual(wp._project(stage,sources),[])

    def test_no_trigger_or_negative_evidence(self):
        for action in ['▲Mira的外套沾了泥。','▲Mira披头散发地站在车站。','▲Mira在牢房里探视犯人。',
                       '▲昔日的总督Mira在牢房里探监，披头散发。','▲Mira想象自己越狱。','▲Nina逃狱了，Mira仍在门外。',
                       '▲Mira说自己并未越狱。','▲Mira在牢房里巡视。','▲Mira计划越狱。']:
            with self.subTest(action=action):
                stage,sources=sample(action)
                self.assertEqual(wp._project(stage,sources),[])

    def test_wrong_layer_and_missing_quota(self):
        for kwargs in [dict(layer='FLASHBACK'),dict(layer='DREAM'),dict(visible=False),
                       dict(tier='ORDINARY',extra=1)]:
            stage,sources=sample(**kwargs)
            self.assertEqual(wp._project(stage,sources),[])

    def test_visible_actor_carries_one_outfit_between_locations(self):
        stage,sources=sample('▲Mira一把推开楼梯间的铁门。',second_place='楼梯间',
                             first_style='深灰夹克',bridge='承接上一场追逐，仍向前冲。')
        r=wp._project(stage,sources)
        self.assertEqual(len(r),1)
        self.assertEqual((r[0]['look_ref'],r[0]['phase']),('LOOK_040','continuous_action'))
        self.assertEqual(len(stage['frozen']['catalog']),2)

    def test_carry_stops_at_new_costume_or_time(self):
        for action in ('▲Mira换上白色病号服。','▲次日，Mira来到办公室。','▲Mira乔装为酒店服务员。',
                       '▲Mira变身成狼。','▲Mira穿着礼服。','▲Mira被捕入狱。'):
            with self.subTest(action=action):
                stage,sources=sample(action,bridge='承接上一场。')
                self.assertFalse(wp._project(stage,sources))

    def test_ordinary_outfit_is_preferred_when_usable(self):
        stage,sources=sample(first_style='亚麻便服')
        r=wp._project(stage,sources)
        self.assertEqual(r[0]['look_ref'],'LOOK_040')
        self.assertEqual(len(stage['frozen']['catalog']),2)

    def test_disallow_ambiguous_identity_and_unproven_carry(self):
        stage,sources=sample('▲Mira拉开车门。',second_place='路边')
        self.assertEqual(wp._project(stage,sources),[])
        stage,sources=sample('▲Mira拉开车门。',bridge='承接前场。')
        stage['batches'][0]['relationships']['episodes']['EP011']['scenes'][0]['people'][0]['look_refs']=['LOOK_999']
        self.assertEqual(wp._project(stage,sources),[])

    def test_explicit_removal_and_later_role_change(self):
        stage,sources=sample('▲卸任后被撤职的Mira拖着行李走来。',first='▲Mira脱下制服。',first_style='执勤制服')
        entries=wp._project(stage,sources)
        self.assertEqual(entries[0]['role_loss'],'EP011:P000002')
        self.assertEqual(entries[0]['phase'],'civilian')

    def test_actor_specific_escape(self):
        stage,sources=sample('▲Mira越狱后在巷子里奔跑。',first_style='仪仗制服')
        rows=wp._project(stage,sources)
        self.assertEqual(rows[0]['phase'],'flight')
        self.assertEqual(rows[0]['scene_id'],'EP012_SC001')

