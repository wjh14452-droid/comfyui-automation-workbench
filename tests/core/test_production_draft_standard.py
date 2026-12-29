"""Public R52 production manuscript shape, shared by import, roles and scenes."""
import re
import unittest
from backend import native
from backend.source_content import stated_role
from backend.catalog_system_screen import _evidence
from production_source_projection import VISUAL_ROLES_POLICY, MARKED_DIALOGUE_POLICY
from production_draft_format import split_document, template_text


class ProductionDraftStandardTests(unittest.TestCase):
    def test_same_two_zones_and_scene_layout_in_both_languages(self):
        def lines(language):
            text = template_text(language)
            self.assertEqual((text.count('【分析资料】'), text.count('【正式剧情】')), (1, 1))
            notes = split_document(text)['analysis_materials']
            self.assertIn('关键道具', notes)
            self.assertNotIn('▲', notes)
            body = text.split('【正式剧情】')[1]
            self.assertEqual(re.findall(r'^\d+-\d+', body, re.M), ['1-1','1-2','2-1'])
            self.assertNotIn('BIND_', body)
            self.assertNotIn('10秒', body)
            return re.sub(r'：〈[^〉]*〉', '：', body)
        self.assertEqual(lines('zh'), lines('en'))
        self.assertIn('Original English', template_text('en'))
        self.assertNotIn('Original English', template_text('zh'))

    def test_roles_are_exact_declarations_only(self):
        for line in ('方遥：女主，车站值班员。', '女主：方遥（成年），车站值班员。', '方遥 (英文名)：女主'):
            with self.subTest(line=line):
                self.assertEqual(stated_role('方遥', line), ('LEAD','female_lead'))
        self.assertEqual(stated_role('周衡', '周衡：重要配角，方遥的同事。'), ('IMPORTANT',None))
        self.assertEqual(stated_role('方遥', '普通配角：方遥'), ('ORDINARY',None))
        for line in ('方遥：女主的同事。', '方遥：女主 的同事。','女主：方遥遥。','方遥：女主\n方遥：普通配角',
                     '▲方遥：女主','方遥：\n女主','原稿人物关系中，方遥：女主'):
            self.assertIsNone(stated_role('方遥',line), line)

    def test_display_and_speaker_are_distinct_and_old_projection_is_stable(self):
        body = ('第1集\n1-1 站台 日 外\n系统面板：准备完毕\n系统（VO）：请确认。\n方遥：好的。\n'
                '机械音：注意。\n门禁系统：禁止入内。\nQ版方遥：好的。\n方遥（Q版）：我知道了。\n')
        current = native.structure(body, VISUAL_ROLES_POLICY)['blocks']
        frozen = native.structure(body, MARKED_DIALOGUE_POLICY)['blocks']
        self.assertEqual([(r['id'], r['text']) for r in current], [(r['id'], r['text']) for r in frozen])
        self.assertEqual((current[2]['kind'], frozen[2]['kind']), ('action','dialogue'))
        self.assertTrue(current[2]['source_screen_label'])
        self.assertEqual([b['speaker'] for b in current if b.get('voice_source')=='device_voice'],
                         ['系统（VO）','机械音','门禁系统'])
        self.assertEqual([b['speaker'] for b in current[-2:]],['Q版方遥','Q版方遥'])
        self.assertEqual(frozen[-1]['speaker'], '方遥')
        self.assertEqual(''.join(b['text'] for b in current), body)

    def test_device_and_quoted_text_do_not_establish_a_floating_panel(self):
        def source(eid,text):
            return {'episode_id':eid,'draft':native.structure(text, VISUAL_ROLES_POLICY)}
        a = source('EP001','第1集\n1-1 站台 日 外\n门禁系统：请刷卡。\n方遥：屏幕上写着签到成功。\n')
        b = source('EP002','第2集\n2-1 站台 日 外\n▲方遥眼前浮出一块悬浮系统面板。\n系统（VO）：任务完成。\n')
        c = source('EP003','第3集\n3-1 站台 日 外\n系统（VO）：宿主，请领取任务奖励。\n')
        refs, visible, voices = _evidence([a,b,c])
        self.assertEqual(set(refs),{'EP002','EP003'})
        self.assertEqual(visible,{'EP002':{'P000003'}})
        self.assertEqual(len(voices),3)
