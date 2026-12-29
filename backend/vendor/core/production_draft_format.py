"""Shared production-draft format, downloads and opt-in source projection.

The API arranges the story. Local validation checks readable fields and episode
structure only; it does not compare plot, judge translations or delete content.
Imported source and historical task parsing are outside this module's scope.
"""
from __future__ import annotations

import copy
import re
from typing import Any

import script_adapter as adapter
import script_format as fmt

FORMAT_VERSION = 'nailong-production-draft-v2'
PARSER_CONTRACT = 'production-draft-readable-v1'
ANALYSIS_HEADER = '【分析资料】'
STORY_HEADER = '【正式剧情】'

FORMAT_SPEC = '''奶龙工作台制作稿范式 v2

一、两个独立区域
【分析资料】保留剧名及原稿明确的时代、地域、人物、别名和角色等级。可补入原稿已有的特殊形态、换装节点、主要地点和关键道具。每人单独一行，如“方遥：女主，车站值班员。”未明确的信息不编造。资料供资产分析理解人物，独立保存，不生成镜头。
【正式剧情】只包含分集标题、场景、动作、普通对白、画外对白和内心OS。目录和资料中不要重复分集标题。

二、清理范围
删除目录、页码、页眉页脚、重复标题、阅读导航、独立编辑排版说明。
删除字幕式人物介绍、人物姓名条、字幕显示指令及其介绍内容。
“字幕：三年后”“字幕：上海”等整项删除，包括字幕中的时间地点内容；不得改写到动作、场景或剧情中补回。
剧情真实存在的手机消息、信件、招牌等实体文字继续保留，不能与叠加字幕混淆。
原稿永久保留，清理只发生在新的制作稿副本。

三、正式剧情行格式
第1集：归来
1-1 林家客厅 日 内
人物：林舟、沈宁
▲林舟推门进入客厅。
林舟：我回来了。
林舟（画外音）：请听我说完。
沈宁（内心）：他为什么现在回来？

集标题、场景、人物表、每项动作和每个说话回合分别独立一行。人物表只填实际出镜者和有明确声源标注的画外发声者。台词提名不构成出镜。场景编号采用“集数-本集场次”，原稿真实集数与顺序不变。
场景格式为“编号 地点 日/夜 内/外”；只用正式剧情明确的时空，不能从已删除字幕补回，也不能凭空补时空。原稿未交代的时空可省略。
动作用▲，不写成容易被误认成人物对白的“动作：”。长对白完整保留，不合并不同人物的回合。
姓名沿用原稿统一名称，已有英文名可保留，不擅自改名。画外音保留说话人；内心OS明确标“内心”，不改为开口对白。

明确的Q版发言用“Q版方遥：……”。系统播报用“系统（VO）：……”。画面原字用动作行，如“▲悬浮系统面板显示「签到成功」。”只显示时不登记为对白。人物提及、拿起衣物不等于穿上。相同物理地点沿用统一名称，真正换地点才分场。

四、语言
中文制作稿：人物声音正文、资料、场景、动作、类型标签均用中文，姓名沿用原稿。
英文对白制作稿：只有普通对白、画外对白、内心OS的完整正文用英文；人物资料、集标题、场景、动作、说话人和类型标签保持中文，原稿英文姓名仍可保留。
英文示例：林舟：I came back for you.
林舟（画外音）：Please hear me out.
沈宁（内心）：Why did he come back now?

五、整理边界与生效
除明确删除项外，忠实保留正式剧情、每句对白、每个动作、人物归属、发声模式及先后顺序。允许忠实翻译和格式整理，不增加剧情，不压缩长对白。
制作稿不拆10秒视频段，不添加景别、镜头数量、轴线、摄影机运动或视频提示词；这些由后续分镜流程完成。
仅以后新导入的剧本进入本流程。人工确认当前稿不调用API；API转换先预览并可编辑，确认后用于后续新任务。原稿、旧任务、旧结果与费用调用记录保留。
'''

_ZH_TEMPLATE = '''【分析资料】
剧名：〈剧名〉
故事背景：〈时代、地域、题材及影响剧情的设定〉
〈姓名〉：女主，〈原稿明确的年龄阶段、身份、别名及关系〉
〈姓名〉：男主，〈身份及关系〉
〈姓名〉：重要配角，〈身份及关系〉
〈姓名或称谓〉：普通配角，〈用于区分同名人物的身份〉
特殊形态：〈原型与Q版、童年等独立形态的对应关系及出场范围〉
造型变化：〈人物、换装或穿脱的剧情节点、原稿指定的衣着〉
主要地点：〈固定地点的统一名称、空间特征及重要变化〉
关键道具：〈物件名、归属、识别特征和必要原字〉

【正式剧情】
第1集

1-1 〈地点〉 日 内
人物：〈甲〉、〈乙〉
▲〈甲的动作、位置和结果。〉
〈甲〉：〈完整原对白〉
▲〈乙的反应。〉
〈乙〉：〈完整原对白〉
▲〈物件〉上显示“〈画面原字〉”。
〈甲〉（内心）：〈原内心独白〉

1-2 〈另一地点〉 夜 外
人物：〈甲〉、〈乙〉（电话声）
▲〈甲在本场的动作及状态。〉
〈乙〉（电话声）：〈原电话对白〉
〈甲〉：〈完整原对白〉

第2集

2-1 〈地点〉 夜 外
人物：〈甲〉
▲〈承接上一场的动作或原稿明确的新状态。〉
〈甲〉：〈完整原对白〉
'''

# One line grammar. Only the selected spoken-language examples change.
_EN_TEMPLATE = (_ZH_TEMPLATE
    .replace('〈完整原对白〉', '〈Complete English dialogue〉')
    .replace('〈原内心独白〉', '〈Original English inner monologue〉')
    .replace('〈原电话对白〉', '〈Original English telephone dialogue〉'))

RESPONSE_SCHEMA = {
    'type': 'object',
    'required': ['analysis_materials', 'production_text', 'non_story_only'],
    'additionalProperties': False,
    'properties': {
        'analysis_materials': {'type': 'string', 'description': '独立分析资料，不含正式分集剧情或目录'},
        'production_text': {'type': 'string', 'description': '正式剧情制作稿；纯资料或删除项段可为空'},
        'non_story_only': {'type': 'boolean', 'description': '原文片段只有资料、目录或必须删除项而没有正式剧情时为true'},
    },
}

CLEANUP_PROMPT = '''清理只在制作稿副本进行，原稿永远保留。删除目录及重复集名、页码、页眉页脚、重复标题、阅读导航和独立编辑排版说明。删除字幕式人物介绍、人物姓名条、字幕显示指令及内容；字幕中的“三年后”“上海”等时间地点内容也整项删除，不得作为新场景、动作或旁白补回。真实剧情物体上的文字（手机消息、信件、招牌等）按原稿保留，不当作字幕删除。人物身份、大纲和原稿明确重要配角名单放入独立analysis_materials，不放入正式剧情，不生成镜头。'''


def normalize_language(language: str) -> str:
    """Accept API/UI spellings while storing only two stable format values."""
    aliases = {'zh': 'zh', 'cn': 'zh', 'chinese': 'zh', '中文': 'zh',
               'en': 'en', 'en_dialogue': 'en', 'english': 'en', '英文': 'en'}
    if not isinstance(language, str) or language.lower() not in aliases:
        raise ValueError('请选择中文制作稿或英文对白制作稿')
    return aliases[language.lower()]


def template_text(language: str = 'zh') -> str:
    return _ZH_TEMPLATE if normalize_language(language) == 'zh' else _EN_TEMPLATE


_SECTION = re.compile(r'^\s*(?:#{1,6}\s*)?(?:【(?P<cn>分析资料|正式剧情)】|\[(?P<bracket>分析资料|正式剧情)\]|(?P<bare>分析资料|正式剧情))\s*[:：]?\s*$')


def split_document(text: str) -> dict[str, str]:
    """Separate explicit zones or a plain preface, without cleaning story lines.

    This is a structural projection of an immutable source. It never strips
    subtitles, guesses which headings are a table of contents or translates.
    """
    if not isinstance(text, str):
        raise ValueError('制作稿必须是文本')
    fmt.validate_text(text)
    lines = text.splitlines(keepends=True)
    headings = []
    offset = 0
    for line in lines:
        found = _SECTION.fullmatch(line.strip())
        if found:
            headings.append((offset, offset + len(line), found['cn'] or found['bracket'] or found['bare']))
        offset += len(line)
    if headings:
        analysis = []
        story = []
        if text[:headings[0][0]].strip():
            analysis.append(text[:headings[0][0]])
        for index, (_, right, kind) in enumerate(headings):
            end = headings[index+1][0] if index+1 < len(headings) else len(text)
            (analysis if kind == '分析资料' else story).append(text[right:end])
        return {'analysis_materials': ''.join(analysis), 'production_text': ''.join(story)}
    offset = 0
    for line in lines:
        if fmt.EPISODE.match(line):
            return {'analysis_materials': text[:offset], 'production_text': text[offset:]}
        offset += len(line)
    return {'analysis_materials': '', 'production_text': text}


def _readable(value: str, *, empty_allowed: bool = False) -> None:
    if not empty_allowed or value.strip():
        fmt.validate_text(value)


def validate_draft_result(payload: Any, expected_episode_number: int | None = None) -> dict[str, Any]:
    """Only field types, readable body and per-chunk episode shape are checked."""
    if not isinstance(payload, dict):
        raise ValueError('制作稿转换结果必须是JSON对象')
    if not all(isinstance(payload.get(key), str) for key in ('analysis_materials', 'production_text')):
        raise ValueError('制作稿转换结果需要analysis_materials和production_text文本字段')
    skip = payload.get('non_story_only', False)
    if not isinstance(skip, bool):
        raise ValueError('non_story_only必须为布尔值')
    materials, body = payload['analysis_materials'], payload['production_text']
    _readable(materials, empty_allowed=True)
    _readable(body, empty_allowed=skip)
    if skip:
        if body.strip():
            raise ValueError('纯资料或目录片段的production_text应为空')
    elif not body.strip():
        raise ValueError('未读取到正式剧情正文')
    else:
        lines = body.splitlines()
        headings = [line for line in lines if fmt.EPISODE.match(line)]
        if headings and not any(line.strip() and not fmt.EPISODE.match(line) for line in lines):
            raise ValueError('制作稿只有分集标题，没有可读取的剧情正文')
        if expected_episode_number is not None:
            if not isinstance(expected_episode_number, int) or isinstance(expected_episode_number, bool) or expected_episode_number < 1:
                raise ValueError('分集编号必须为正整数')
            # Optional range protection is for an explicit one-episode request.
            # A whole source converted by chunks must not infer episode identity
            # from raw table-of-contents headings or chunk order.
            numbers = [int(found[1]) for line in headings
                       if (found := re.match(r'^\s*(?:#{1,6}\s*)?第\s*(\d+)\s*集', line))]
            if numbers != [expected_episode_number]:
                raise ValueError('制作稿分集标题与请求集号不一致')
    return {'analysis_materials': materials, 'production_text': body, 'non_story_only': skip}


def build_structure(production_text: str, analysis_materials: str = '', language: str = 'zh',
                    *, source_projection: str | None = None) -> dict[str, Any]:
    """Freeze a readable draft projection without auditing or rewriting content."""
    lang = normalize_language(language)
    if not isinstance(production_text, str) or not isinstance(analysis_materials, str):
        raise ValueError('制作稿正文和分析资料必须为文本')
    _readable(production_text)
    _readable(analysis_materials, empty_allowed=True)
    blocks = fmt.blocks(production_text)
    from production_source_projection import CAST_POLICIES, MARKED_POLICIES
    labels = adapter.local_labels(blocks, production_draft=True,
                                  cast_roster=source_projection in CAST_POLICIES)
    records = []
    dialogue_lines = []
    characters = {}
    for block in blocks:
        label = labels.get(block['id'], {})
        if source_projection in MARKED_POLICIES and label.get('kind') not in ('scene', 'episode'):
            from source_voice_syntax_v5 import CAST_LABEL, mask_action_marks
            if CAST_LABEL.match(mask_action_marks(block['text'])):
                label = {'kind': 'context'}
        row = {**block, 'kind': label.get('kind', 'narration'),
               'speaker': label.get('speaker', ''), 'uncertain': False}
        # Unknown prose is still usable text. No paid labeling or local
        # semantic rejection is needed before an explicit human confirmation.
        line = (adapter.dialogue(block['text'], production_draft=True)
                if row['kind'] == 'dialogue' else None)
        if line:
            line.update(block_id=block['id'], identity=line['speaker'],
                        display_speaker=line['source_speaker'])
            # This confirmed draft already selected its language. Chinese
            # speech is not a deferred English-translation task.
            line['translation_needed'] = False
            row['production'] = line
            dialogue_lines.append(line)
            character = characters.setdefault(line['speaker'], {'name': line['speaker'], 'aliases': [],
                                                                 'identity': line['speaker']})
            if line['source_speaker'] not in character['aliases']:
                character['aliases'].append(line['source_speaker'])
        records.append(row)
    if source_projection is not None:
        from production_source_projection import parser_contract, project
        source_contract = parser_contract(source_projection)
        records = project(records, policy=source_projection)
        dialogue_lines = [block['production'] for block in records
                          if block.get('kind') == 'dialogue' and block.get('production')]
        characters = {}
        for line in dialogue_lines:
            characters.setdefault(line['speaker'], {'name': line['speaker'],
                'identity': line['speaker'], 'aliases': [line['source_speaker']]})
    structure = fmt.assemble(production_text, records)
    structure.update(format_version=FORMAT_VERSION, parser_contract=PARSER_CONTRACT,
                     production_mode=PARSER_CONTRACT, language=lang,
                     analysis_materials=analysis_materials, content_review='not_requested')
    if source_projection is not None:
        structure.update(parser_contract=source_contract, source_projection_contract=source_projection)
    structure['production'] = {'version': FORMAT_VERSION, 'language': lang,
                               'characters': list(characters.values()),
                               'dialogue_count': len(dialogue_lines),
                               'existing_english_count': sum(bool(row['english']) for row in dialogue_lines),
                               'translation_count': 0,
                               'voiceover_count': sum(row['voice_mode'] != 'onscreen' for row in dialogue_lines),
                               'issues': [], 'preview': dialogue_lines[:12]}
    return structure


def export_document(production_text: str, analysis_materials: str = '') -> str:
    """Return a copyable/downloadable two-zone screenplay, not shot prompts."""
    if not isinstance(production_text, str) or not isinstance(analysis_materials, str):
        raise ValueError('制作稿正文和分析资料必须为文本')
    return ANALYSIS_HEADER + '\n' + analysis_materials.rstrip('\r\n') + '\n\n' + STORY_HEADER + '\n' + production_text
