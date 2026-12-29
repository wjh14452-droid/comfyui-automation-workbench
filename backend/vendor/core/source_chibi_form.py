"""Project explicit chibi appearances and speaking identities in confirmed source."""
import re


FIELD = 'source_chibi_form'
_FORM = r'(?:[QqＱｑ][ \t]*版|chibi(?![A-Za-z]))'
_PREFIX = re.compile(r'^' + _FORM + r'[\s·・]*', re.IGNORECASE)
_TAG = re.compile(r'[（(]([^()（）]*)[）)]')
_VARIANT = re.compile(r'^' + _FORM + r'$', re.IGNORECASE)
_NAME = r'[\u3400-\u9fffA-Za-z][\u3400-\u9fffA-Za-z0-9·・ ._-]{0,31}?'
_SUBJECT = _FORM + r'[ \t·・]*(?P<name>' + _NAME + r')'
_ACTOR = r'(?:画面(?:里|中|上)?|镜头(?:里|中)?|屏幕(?:里|中)?)?\s*'
_PERSON = r'(?:有|是)?(?:一(?:个|名|位)|另一个)?\s*'
_VISIBLE = re.compile(r'^' + _ACTOR + _PERSON + _SUBJECT
                      + r'(?:独自|忽然|突然|缓缓|悄悄)?(?:出现|现身|入画|走入|走进|跑入|跑进|挥手|站在|坐在|开口|张口)', re.I)
_VISIBLE_FIRST = re.compile(r'^' + _ACTOR + r'(?:只|仅|突然|随后)?(?:出现|呈现|切到|显出|走进)\s*'
                            + _PERSON + _FORM + r'[ \t·・]*(?P<name>' + _NAME
                            + r')(?=[，。；：、\n]|$|(?:独自|缓缓)?(?:挥手|开口|张口|出现))', re.I)
_SPEAKS = re.compile(r'^' + _ACTOR + r'(?:只(?:有|见))?(?:由)?' + _SUBJECT
                     + r'(?:替(?:真人)?(?P=name))?(?:开口(?:说|道)?|张口(?:说|道)?|说话|接过话)[。！？：:]*$', re.I)
_NON_PERSON = re.compile(r'声音|音频|配音|旁白|画外|提到|听说|想起|台词|名字|玩偶|贴纸|挂件|截图|图案|头像|海报|照片|'
                         r'同框|并肩|一起|和真人|与真人|及真人|两人|没有|还没|尚未|并未|未曾|没能|不再|不会|拒绝|打算|准备|'
                         r'计划|想要|仿佛|似乎|预计')
_GENERIC = frozenset(('小人', '小角色', '角色', '人物', '卡通人', '卡通小人'))
_DIRECTION_KINDS = frozenset(('action', 'scene_action', 'stage_direction', 'narration'))


def chibi_name(name):
    """Return a canonical explicit Q-form name, excluding unmarked names."""
    match = _PREFIX.match(name) if isinstance(name, str) else None
    return 'Q版' + name[match.end():].strip() if match else None


def _direction_name(match):
    name = match['name'].strip() if match else ''
    return name if name and not _NON_PERSON.search(name) else None


def _speech_name(block, preceding):
    production = block.get('production') or {}
    name = production.get('speaker')
    if not isinstance(name, str) or not name:
        return None
    if explicit := chibi_name(name):
        return explicit
    if any(_VARIANT.fullmatch(part.strip()) for annotation in _TAG.findall(production.get('source_label', ''))
           for part in re.split('[，,、；;]', annotation)):
        return 'Q版' + name
    if production.get('voice_mode') == 'onscreen' and preceding == name and name not in _GENERIC:
        return 'Q版' + name
    return None


def project_forms(records):
    """Annotate rendered forms while preserving literal labels, offsets and speech."""
    preceding = None
    for block in records:
        next_speaker = None
        if not block.get('analysis_only') and not block.get('uncertain'):
            if block.get('kind') == 'dialogue':
                name = _speech_name(block, preceding)
                if name:
                    production = block['production']
                    old_name = production['speaker']
                    suffix = block['speaker'][len(old_name):] if block['speaker'].startswith(old_name) else ''
                    block['speaker'] = name + suffix
                    block[FIELD] = {'name': name, 'speaker': name}
                    production.update(speaker=name, source_speaker=name, identity=name, display_speaker=name)
                    for key in ('source_utterances', 'source_performance'):
                        for span in block.get(key) or ():
                            span['speaker'] = name
            elif block.get('kind') in _DIRECTION_KINDS and not block.get('speaker'):
                text = block.get('text', '').lstrip(' \t▲△◆').strip()
                next_speaker = _direction_name(_SPEAKS.fullmatch(text))
                apparent = next_speaker or _direction_name(_VISIBLE.match(text) or _VISIBLE_FIRST.match(text))
                if apparent:
                    block[FIELD] = {'name': 'Q版' + apparent, 'presence': 'visible'}
        preceding = next_speaker
    return records
