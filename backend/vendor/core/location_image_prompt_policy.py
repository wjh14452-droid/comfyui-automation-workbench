"""Environment-only instructions for newly AI-written LOCATION image prompts.

The text model remains responsible for the environment design.  The finalizer is
a conservative, deterministic cleanup of explicit stage directions and source
commentary, not a general natural-language person detector or an image review.
Callers must not apply it to saved manual edits, queued requests or other assets.
"""
from __future__ import annotations

import re
from collections.abc import Iterable


POLICY_VERSION = 'LOCATION_EMPTY_ENVIRONMENT_V1'
EMPTY_CONSTRAINT = (
    'Empty, unoccupied environment only. '
    'No people, human figures, faces, silhouettes, or human reflections.'
)
SYSTEM_INSTRUCTION = (
    'LOCATION IMAGE PROMPT — ENVIRONMENT ONLY. Write one final English prompt '
    'for an empty, unoccupied location reference image. Describe only the '
    'source-supported era, concrete location, architecture, spatial layout, '
    'materials, fixed furnishings, lighting and supported objects. Preserve '
    'explicitly unspecified details as unspecified; do not invent a venue, '
    'calendar year or historical setting. Do not include character names, ages, '
    'relationships, dialogue, actions, positions, conversation staging, space '
    'for actors, shot coverage or explanations of what the screenplay establishes. '
    'Convert relevant design facts into direct environment descriptions: an '
    'empty chair may remain, but the person who sits there must not. Keep '
    'supported object brands and physical writing attached to real signs or '
    'objects; do not confuse their quoted wording with spoken dialogue. Windows, '
    'mirrors and reflective materials may remain with environmental reflections '
    'only. The final prompt must explicitly state empty/unoccupied, no people '
    'and no human reflections. Do not add a separate paid review or generation '
    'request. This LOCATION rule overrides generic character/wardrobe language '
    'such as real human, natural skin texture, portrait or a white studio backdrop.'
)


_EN_ACTION = (
    r'(?:say(?:s|ing)?|said|speak(?:s|ing)?|spoke|ask(?:s|ing|ed)?|'
    r'answer(?:s|ing|ed)?|reply|replies|replied|whisper(?:s|ing|ed)?|'
    r'shout(?:s|ing|ed)?|stand(?:s|ing)?|stood|sit(?:s|ting)?|sat|'
    r'walk(?:s|ing|ed)?|enter(?:s|ing|ed)?|leave(?:s|ing)?|left|'
    r'look(?:s|ing|ed)?|watch(?:es|ing|ed)?|listen(?:s|ing|ed)?|'
    r'hold(?:s|ing)?|held|carry|carries|carrying|carried|'
    r'open(?:s|ing|ed)?|close(?:s|ing|d)?|turn(?:s|ing|ed)?|'
    r'face(?:s|d)?|facing|nod(?:s|ding|ded)?|smile(?:s|d)?|smiling|'
    r'cry|cries|crying|cried|run(?:s|ning)?|ran|kneel(?:s|ing|ed)?|'
    r'lie|lies|lying|lay|embrace(?:s|d)?|embracing|talk(?:s|ing|ed)?)'
)
_ZH_ACTION = (
    r'(?:说|问|回答|答道|低语|大喊|站|坐|走|推开|推门|拉开|抬头|'
    r'看向|望向|注视|握|拿|敲|点头|摇头|开口|听|笑|哭|转身|'
    r'伸手|弯腰|靠|进入|离开|冲|蹲|躺|拥抱|对视)'
)
_SOURCE_PREFIX = re.compile(
    r'^(?:the\s+)?(?:source|screenplay|script|original\s+(?:source|script))\s+'
    r'(?:establishes|states|says|describes|specifies|mentions|requires|leaves)\b|'
    r'^(?:根据|依据|来自)?(?:原稿|原文|剧本|来源)(?:中|里)?'
    r'(?:写|描|说|提|确|设|仅|只|未|没有|要求|表明)|'
    r'^(?:source\s+(?:note|explanation)|来源说明|原稿说明|剧情说明)\s*[:：]',
    re.I,
)
_GENERIC_ACTOR = re.compile(
    r'^(?:(?:a|an|the|one|two|three|several|some)\s+)?'
    r'(?:(?:young|old|elderly|older|adult|male|female)\s+)*'
    r'(?:man|men|woman|women|person|people|couple|characters?|guests?|'
    r'pedestrians?|occupants?|he|she|they)\s+'
    r'(?:(?:is|are|was|were|can|will|would|continues?\s+to)\s+)?'
    + _EN_ACTION + r'\b|'
    r'^(?:(?:一名|一个|两名|两个|几名|多名|年轻|年老|中年)\s*)?'
    r'(?:人物|男人|女人|男子|女子|男主|女主|路人|客人|行人|人群|他们|她们|他|她)'
    r'(?:正在|正|在|继续|缓缓|慢慢|突然)?' + _ZH_ACTION,
    re.I,
)
_SPEECH_LABEL = re.compile(
    r'^(?:dialogue|spoken\s+words?|voice[- ]?over|inner\s+(?:voice|monologue)|'
    r'对白|台词|画外音|内心\s*OS|内心独白)\s*[:：]', re.I,
)
_QUOTED = re.compile(r'"[^"\n]*"|“[^”\n]*”|「[^」\n]*」|『[^』\n]*』')


def _names_pattern(character_names: Iterable[str]) -> str:
    # Never guess people from capitalization: Paris and Chrysler can be design
    # facts. Only explicitly supplied project character names are recognized.
    values = {str(value).strip() for value in character_names if str(value).strip()}
    return '|'.join(re.escape(value) for value in sorted(values, key=lambda x: (-len(x), x)))


def _strip_purpose_phrases(text: str, names: str) -> str:
    # Run before clause splitting so "a long, silent exchange" is one purpose,
    # without treating unrelated architectural commas as disposable narrative.
    modifiers = r'(?:(?:a|an|the|private|quiet|intimate|long|silent|tense|afternoon|evening|nighttime|Wednesday-night|front-seat|two-person)\b[\s,]*)*'
    purpose = modifiers + r'(?:conversation|dialogue(?:\s+coverage)?|exchange|interaction|meeting)\b'
    participants = (r'(?:\s+between\s+(?:' + names + r')(?:\s+and\s+(?:' + names + r'))*)?') if names else ''
    text = re.sub(r'\b(?:used|intended|designed)\s+for\s+' + purpose + participants + r'\s+and\s+', 'with ', text, flags=re.I)
    return re.sub(r'\b(?:suitable\s+for|used\s+for|intended\s+for|designed\s+for|for)\s+' + purpose + participants, '', text, flags=re.I)


def _clean_fragment(fragment: str, names: str) -> str:
    text = fragment.strip()
    if not text:
        return ''
    if _SOURCE_PREFIX.search(text) or _SPEECH_LABEL.search(text):
        return ''
    # Negative constraints and ordinary material descriptions are not actors.
    if re.match(r'^(?:no\b|without\b|avoid\b|exclude\b|never\b|禁止|无人|没有|不含|不要)', text, re.I):
        return text
    if _GENERIC_ACTOR.search(text):
        return ''
    if names:
        actor = r'(?<![\w])(?:' + names + r')(?![\w])'
        zh_actor = r'(?:' + names + r')'
        if re.search(actor + r'\s*(?:\([^)]*\)|（[^）]*）)?\s*[:：]', text, re.I):
            return ''
        if re.search(zh_actor + r'(?:正在|正|在|继续|缓缓|慢慢|突然)?' + _ZH_ACTION, text):
            return ''
        if re.search(actor + r'(?:\s+(?:and|with)\s+(?:' + names + r'))*\s+'
                     r'(?:(?:is|are|was|were|continues?\s+to)\s+)?' + _EN_ACTION + r'\b', text, re.I):
            # Keep any environment prefix before an explicitly introduced actor.
            marker = re.search(r'\b(?:with|where|while|as)\s+' + actor, text, re.I)
            return text[:marker.start()].strip() if marker else ''
        if re.search(r'\b(?:supports?|supporting|hosts?)\b.*' + actor + r'.*\b(?:conversation|dialogue|exchange)\b', text, re.I):
            return ''
        text = re.sub(actor + r"(?:['’]s)\s*", '', text, flags=re.I)
        text = re.sub(zh_actor + r'的', '', text)

    # Remove story-purpose phrases, retaining the environment on either side.
    text = _strip_purpose_phrases(text, names)
    text = re.sub(r'\benough\s+unobstructed\s+standing\s+space\s+for\s+(?:one|two|three|\d+)\s+adults?\b',
                  'unobstructed floor space', text, flags=re.I)
    text = re.sub(r'\bof\s+(?:an?\s+)?(?:(?:older|old|elderly|young|American|Chinese|British)\s+)*couple\b', '', text, flags=re.I)
    text = re.sub(r'(?:用于|供)(?:人物|两人|二人|双方)?(?:私下|长时间|安静)?(?:对话|交谈|交流|对白)(?:使用)?', '', text)
    text = re.sub(r'(?:足够|可供)?(?:两名|两个|两位|二人|两人)(?:成年人)?站立(?:的)?(?:空间|位置)', '空置地面空间', text)
    text = re.sub(r'\s+are\s+design\s+suggestions\b', '', text, flags=re.I)
    return re.sub(r'\s+', ' ', text).strip(' ,，;；')


def finalize_location_prompt(prompt: str, *, character_names: Iterable[str] = ()) -> str:
    """Return a lightly cleaned, explicitly unoccupied environment prompt.

    No scene is invented and names are never inferred. Unknown or complicated
    narrative phrasing may remain: upstream environment-only instructions are
    the main protection. A blank/invalid response remains blank so this helper
    cannot turn a missing image prompt into a superficially valid result.
    """
    if not isinstance(prompt, str) or not prompt.strip():
        return ''
    text = prompt.strip()
    while text.endswith(EMPTY_CONSTRAINT):
        text = text[:-len(EMPTY_CONSTRAINT)].rstrip()
    # These are standalone script metadata lines, never environmental facts.
    # Remove the complete line before commas could detach trailing cast names.
    # Quoted writing after a physical carrier ("A sign reads ...") is untouched.
    text = re.sub(
        r'^[ \t]*(?:characters?|cast|action|人物|角色|演员|动作)[ \t]*[:：][^\r\n]*(?:\r?\n|$)',
        '', text, flags=re.I | re.M,
    )
    quoted: list[str] = []
    def protect(match: re.Match[str]) -> str:
        quoted.append(match.group())
        marker = '\ufff0QUOTE' + str(len(quoted) - 1) + '\ufff1'
        # Spoken punctuation inside quotation marks still ends its sentence.
        # Otherwise removing "Alex says: QUOTE" could swallow the next room fact.
        if re.search(r'[.!?。！？]["”」』]$', match.group()) and re.match(r'\s+[A-Z]', text[match.end():]):
            marker += '.'
        return marker
    text = _QUOTED.sub(protect, text)
    names = _names_pattern(character_names)
    text = _strip_purpose_phrases(text, names)
    # Split small clauses, not paragraphs. Commas between a removed actor clause
    # and an independent architectural clause do not discard the latter.
    tokens = re.split(r'([,，;；。!！?？\n]|(?<!\d)\.(?!\d))', text)
    kept: list[str] = []
    for index in range(0, len(tokens), 2):
        cleaned = _clean_fragment(tokens[index], names)
        if cleaned:
            punctuation = tokens[index + 1] if index + 1 < len(tokens) else ''
            kept.append(cleaned + (punctuation if punctuation != '\n' else ' '))
    result = ' '.join(kept)
    result = re.sub(r'\s+([,，;；。.!！?？])', r'\1', result).strip(' ,，;；')
    for index, original in enumerate(quoted):
        result = result.replace('\ufff0QUOTE' + str(index) + '\ufff1', original)
    if not result:
        return ''
    if result and not result.endswith(('.', '。', '!', '！', '?', '？')):
        result += '.'
    return (result + '\n\n' + EMPTY_CONSTRAINT).lstrip()
