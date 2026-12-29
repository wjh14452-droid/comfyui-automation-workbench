"""Conservative separation of explicit stage directions from audible dialogue.

Only complete, unquoted parenthetical clauses from a finite vocabulary qualify
for automatic relocation. Unknown/nested clauses require review; literal quoted
parentheses remain speech. No inference of new actions, speaker or timing.
"""
import copy
import re

POLICY = 'DIALOGUE_STAGE_DIRECTION_SEPARATION_V1'
RULE = '''DIALOGUE / PERFORMANCE SEPARATION:
Before constructing shots, separate source speaker labels, voice modes, stage
directions and audible words. dialogue[].text and <d>...</d> contain ONLY the
words actually heard, never parenthetical movement, expression, delivery notes,
OS labels or camera directions. Preserve all real spoken words and their order.
Example: 苏晚（OS）：（伸懒腰）装瞎真是太好了。
=> shot action: 苏晚伸懒腰; speaker: 苏晚; voice_mode: internal;
dialogue.text and <d>: 装瞎真是太好了。 The stretch is a visible action, not
an inner-voice utterance; her mouth remains closed. Preserve source parentheses
when they are literally spoken/quoted, and do not blindly delete all parentheses.
Keep source action order in description/video_direction and detailed_description.
Fit actions and dialogue to the actual available time; do not squeeze an entire
multi-action scene into the opening few seconds or rush speech to fit a segment.
Use the existing continuation/cursor mechanism for remaining source content.
'''

_PARENS = re.compile(r'（([^（）\r\n]{1,80})）|\(([^()\r\n]{1,80})\)')
_ACTIONS = frozenset('伸懒腰 伸了个懒腰 伸个懒腰 伸腰 摇头 摇了摇头 点头 点了点头 '
    '转身 起身 坐下 站起 站起来 蹲下 抬手 抬头 低头 回头 挥手 摆手 拍手 '
    '握拳 松手 闭眼 睁眼 眨眼 翻白眼 擦泪 擦眼泪 擦汗 捂嘴 捂脸 扶额 '
    '叹气 叹了口气 深呼吸 吸气 呼气 咳嗽 清嗓子 冷笑 苦笑 微笑 大笑 哭泣 '
    '哽咽 轻声 小声 低声 大声 喊 叫 喃喃 自言自语 咬牙 怒吼 疑惑 惊讶 '
    'stretches stretch nods nod sighs whispers laughs'.split())
_EN_PHRASES = {'shakes head', 'shakes her head', 'shakes his head', 'stretches her arms', 'stretches his arms'}
_PREFIX = re.compile(r'^(?:稍稍|轻轻|缓缓|慢慢|突然|用力|不住地|默默地|默默|一边|边)')


def _quoted(text, position):
    closing = None
    pairs = {'“': '”', '‘': '’', '「': '」', '『': '』', '"': '"'}
    for char in text[:position]:
        if closing:
            if char == closing:
                closing = None
        elif char in pairs:
            closing = pairs[char]
    return closing is not None


def _known(value):
    value = value.strip().rstrip('。.!！')
    if value.casefold() in _EN_PHRASES:
        return True
    parts = re.split(r'[，,、；;]|然后|同时|并且', value)
    return bool(parts) and all(_PREFIX.sub('', p.strip()).casefold() in _ACTIONS for p in parts)


def inspect_text(text):
    if not isinstance(text, str):
        raise ValueError('对白正文必须是文本。')
    spans, directions, uncertain, literal = [], [], [], []
    for match in _PARENS.finditer(text):
        if _quoted(text, match.start()):
            literal.append(match.group(0))
        elif _known(match.group(1) or match.group(2)):
            spans.append(match.span())
            directions.append(match.group(1) or match.group(2))
        else:
            uncertain.append(match.group(0))
    masked = list(text)
    for match in _PARENS.finditer(text):
        masked[match.start():match.end()] = ' ' * (match.end()-match.start())
    if any(c in ''.join(masked) for c in '（）()'):
        uncertain.append('括号不成对或嵌套，需核对原稿。')
    clean = text
    for lo, hi in reversed(spans):
        clean = clean[:lo] + clean[hi:]
    return {'text': clean.strip() if spans else text, 'directions': directions,
            'review': uncertain, 'literal_parentheses': literal}


def require_clean(segment):
    shots = segment.get('shots') or []
    if isinstance(shots, str):
        import json
        shots = json.loads(shots)
    for shot in shots:
        for line in shot.get('dialogue') or []:
            result = inspect_text(line.get('text'))
            if result['directions']:
                raise ValueError('DIALOGUE_STAGE_DIRECTION_IN_SPEECH: 对白正文混入动作或表演说明；'
                    '请将括号动作移到镜头动作，保留实际台词、说话人和OS类型。')


def relocated_shots(shots):
    result, changes = copy.deepcopy(shots), []
    for number, shot in enumerate(result, 1):
        for index, line in enumerate(shot.get('dialogue') or []):
            value = inspect_text(line.get('text'))
            if value['review']:
                raise ValueError('对白含未能明确分类的括号说明，需人工核对，未自动删除。')
            if not value['directions']:
                continue
            if not value['text'] or not value['text'].strip('，。！？、,.!?;；:： '):
                raise ValueError('该条只有动作而无实际台词，需人工核对镜头与声音时间。')
            if not isinstance(shot.get('video_direction'), str) or not shot['video_direction'].strip():
                raise ValueError('缺少镜头动作描述，无法安全迁移动作。')
            notes = line.get('stage_directions', [])
            if not isinstance(notes, list):
                raise ValueError('已有表演说明结构需人工核对。')
            line['text'] = value['text']
            event = {'shot': number, 'dialogue_index': index, 'speaker': line['speaker'],
                'start': line['start'], 'end': line['end'], 'directions': value['directions'],
                'before_text': shots[number-1]['dialogue'][index]['text'],
                'after_text': value['text']}
            line['stage_directions'] = notes + [{'policy': POLICY, 'text': x} for x in value['directions']]
            shot['video_direction'] += '\n' + action_instruction(event)
            changes.append(event)
    return result, changes


def action_instruction(event):
    directions = '；'.join(event['directions'])
    return (f"Shot {event['shot']}, within {event['start']:g}–{event['end']:g} seconds: "
        f"source performance direction for {event['speaker']}: {directions}. "
        'This clarifies the existing performance: perform it once as an action/delivery cue; '
        'do not speak the stage-direction words. Preserve the original voice mode and closed-mouth OS.')
