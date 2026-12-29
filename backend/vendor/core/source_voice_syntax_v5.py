"""Opt-in source-exact inline performance syntax for new projects."""
import re
from source_voice_syntax_v4 import *  # Preserve the established speaker/voice grammar.
import source_voice_syntax_v4 as previous
_meaning=previous._meaning

POLICY='SOURCE_SPEAKER_DIRECTIONS_V5'
_LEADING_ACTION_MARKS = re.compile(r'^\s*[▲△◆]+')
CAST_LABEL = re.compile(r'^\s*(?:Cast|Characters|人物|出场人物|人物表|人物名单)\s*[：:]\s*(.+)$', re.I)
_ACTION=re.compile(
    r'转身|出门|起身|站起|踮起|抬手|低头|抬头|点头|摇头|走向|跑向|推开|拥抱|亲吻|挥手|放下|拿起|坐下|起立|'
    r'眼神|目光|神情|表情|语气|嗓音|声线|声音|低声|哑声|小声|一字一顿|咬牙切齿|'
    r'翻下|跟上|靠近|逼近|塞到|塞进|眨眸|眨眼|拍拍|轻哄|威胁|搓手|攥|握拳|停顿|看向|看手表|指着|离开|'
    r'上前|抵在|手指|手机|拇指|拉链|撞开|冲向|跺脚|拉着|瞪|关门|拍了|滑落|挂断|下楼|搂住|喘气|掀开|'
    r'后退|躲开|捏紧|蹭|跳下|揉了|杯子|扣住|牵住|甩开|跳进|张望|瞳孔|皱眉|想起|犹豫|递给|大哭|伸手|扑向|'
    r'嘴角|被打断|枪口|大叫|手势|握紧|抱起|从.{1,20}倒|离去|走开|回头|吻住|吻下|笑出|哭出|'
    r'亲.{0,15}(?:脸|下去)|脚.{0,12}移|追随.{0,12}身影|转向|拉扯|拿出|敲.{0,12}键|抱住|冲出去|偏了偏头|^(?:疑惑|感慨)$'
)

def mask_action_marks(text):
    """Keep all character offsets and the original paragraph intact."""
    marks = _LEADING_ACTION_MARKS.match(text)
    return ' ' * marks.end() + text[marks.end():] if marks else text


def marked_speaker_view(text, known_names=(), *, numbered=False):
    """Recognize an explicit sound cue or a known speaker after a marker."""
    view = mask_action_marks(text)
    if view == text:
        return None
    prefix = PREFIX.match(view)
    if not prefix or view[prefix.end(1):prefix.end(1) + 1] not in ('：', ':'):
        return None
    try:
        parsed = parse_label(prefix[1], numbered=numbered)
    except ValueError:
        return None
    if not parsed or not prefix[2].strip():
        return None
    from asset_source_speaker_policy import _METADATA_HEADERS, _PHYSICAL_HEADERS, _GENERIC_VOICES
    name = parsed['name'].casefold()
    if name in _METADATA_HEADERS or name in _PHYSICAL_HEADERS or name in ('cast', '人物表', '出场', '人物名单'):
        return None
    if parsed['voice_mode'] or name in known_names or name in _GENERIC_VOICES:
        return view
    return None


def line(text, *, numbered=False):
    def direction_candidate(content):
        # Retain explicit questions, quoted text and mixed-language speech;
        # ambiguous brackets stay in the immutable source for the model.
        return not re.search(r'[?？“”「」『』"：:]|(?:吗|呢)\s*$',content) and not re.search(r'[A-Za-z]{2,}',content)
    return previous.line(text,numbered=numbered,inline_pattern=_ACTION,inline_filter=direction_candidate)

def units(text, *, numbered=False):
    if not isinstance(text,str):raise ValueError('SOURCE_TEXT_NOT_STRING')
    rows=[];offset=0
    for index,raw in enumerate(text.splitlines(keepends=True)):
        value=raw.rstrip('\r\n')
        if value.strip():
            parsed=line(value,numbered=numbered)
            if parsed is None:raise ValueError('MULTILINE_SOURCE_STRUCTURE_UNRESOLVED')
            for key in ('performance_spans','speech_fragments'):
                parsed[key]=[{**item,'start':item['start']+offset,'end':item['end']+offset} for item in parsed[key]]
            rows.append({**parsed,'line_index':index,'speech_start':parsed['speech_start']+offset,'speech_end':parsed['speech_end']+offset})
        offset+=len(raw)
    return rows
