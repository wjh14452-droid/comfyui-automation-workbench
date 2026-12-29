"""Opt-in, source-exact speaker and direction grammar for new confirmations.

Chinese and ASCII parentheses may close each other, as often happens in an
edited screenplay. Every source span still indexes the unchanged input.
"""
import re

from source_voice_syntax import PERSON as LEGACY_PERSON, VOICE as LEGACY_VOICE
from source_voice_syntax_v3 import PREFIX as LEGACY_PREFIX

# These are explicit internal-voice spellings, not names or inferred thoughts.
VOICE = {**LEGACY_VOICE, '心中os':'internal', '心中惊呼':'internal',
         '心中想':'internal', '心想':'internal', '暗想':'internal',
         '电话声':'offscreen', '电话音':'offscreen',
         '画外声':'offscreen', '画外喊':'offscreen'}

POLICY = 'SOURCE_SPEAKER_DIRECTIONS_V4'

DEVICE_VOICE = 'device_voice'
OFF_CAMERA_PERSON = 'off_camera_person'
PERSON_DIALOGUE = 'person_dialogue'
_DEVICE_LABEL = re.compile(
    r'(?:系统(?:提示音?|播报)?|提示音|播报系统|(?:手机|设备|机器|到账|转账)(?:系统)?(?:提示音?|播报)|'
    r'(?:system|device|phone|mobile)(?: voice| notification| announcement)|system|notification)',
    re.IGNORECASE,
)


def voice_source(name, mode=None):
    """Classify an explicit spoken source independently of any visual appearance."""
    if _DEVICE_LABEL.fullmatch(name.strip()):
        return DEVICE_VOICE
    from asset_source_speaker_policy import _GENERIC_VOICES
    if mode in ('offscreen', 'internal') or name.strip().casefold() in _GENERIC_VOICES:
        return OFF_CAMERA_PERSON
    return PERSON_DIALOGUE


def block_voice_source(block):
    """Read the import classification or project a historical paragraph through the same grammar."""
    if block.get('kind') != 'dialogue':
        return None
    classified = block.get('voice_source')
    if classified in (DEVICE_VOICE, OFF_CAMERA_PERSON, PERSON_DIALOGUE):
        return classified
    speaker = block.get('speaker')
    if not isinstance(speaker, str) or not speaker.strip():
        return None
    try:
        label = parse_label(speaker, numbered=True)
    except ValueError:
        label = None
    if label is None:
        return PERSON_DIALOGUE
    classified = voice_source(label['name'], label['voice_mode'])
    if classified != PERSON_DIALOGUE:
        return classified
    text = block.get('text')
    if isinstance(text, str) and text.strip():
        try:
            source = line(text.strip().lstrip('▲△◆'), numbered=True)
        except ValueError:
            source = None
        if source and source['name'].casefold() == label['name'].casefold():
            return voice_source(source['name'], source['voice_mode'])
    return classified

def _person_label(value, pattern):
    # Explicit Q-form speaker syntax, not a mapping to its human counterpart.
    if pattern.fullmatch(value):return True
    q=re.fullmatch(r'[QqＱｑ]版[ ·\t]*(.+)',value)
    return bool(q and pattern.fullmatch(q[1]))

_OPEN = '（('
_CLOSE = '）)'
_VOICE_CLAIM = re.compile(
    r'声源|旁白|配音|解说|画外|场外|内心|心声|独白|电话|不明声音|未知声音|声音来自|声音来源|另一个声音|'
    r'(?<![A-Za-z])(?:O\.?S\.?|V\.?O\.?|offscreen|voiceover|internal)(?![A-Za-z])', re.I)
_NON_VOICE_DIRECTION = re.compile(r'画外(?:看|望|走|站|闪|传|伸)|(?:看|望|走|站|闪|传|伸)向画外|在场外(?=死死捂着)')
_SEPARATOR = re.compile(r'[，,、；;／/\s]+')
_ATTACHED = re.compile(r'(.+?)[ \t]+(V\.?O\.?|O\.?S\.?)\Z', re.I)
_ATTACHED_CJK = re.compile(r'([\u3400-\u9fff·]{1,24})(V\.?O\.?|O\.?S\.?)\Z', re.I)
_PHONE_ACTION = re.compile(r'(?:接过|接|拨通|拨打|打|拿起|拿着|抓着|抓住|挂断|挂掉|放下|接通|握着|看着|盯着|对着|对|按下|掏出)(?:了|起)?(?:手机|电话)')
# Explicit voice abbreviations are sometimes adjacent to Chinese directions.
# Latin word boundaries prevent treating e.g. "most" or "voice" as OS/VO.
_EMBEDDED_VOICE = re.compile(r'(?<![A-Za-z])(?:V\.?O\.?|O\.?S\.?)(?![A-Za-z])', re.I)
_TRAILING_VOICE = re.compile(r'\s*(V\.?O\.?|O\.?S\.?)\s*\Z', re.I)

def _parts(text):
    separated = _EMBEDDED_VOICE.sub(lambda m: ' '+m.group(0)+' ', text)
    return [part for part in _SEPARATOR.split(separated) if part]
# Unambiguous Chinese action directions embedded in otherwise English speech.
# Parentheses without an explicit physical-action verb remain audible text.
_INLINE_ACTION = re.compile(r'(?:转身|出门|起身|站起|踮起|抬手|低头|抬头|点头|摇头|走向|跑向|推开|拥抱|亲吻|吻|挥手|放下|拿起|坐下|起立)')
_INLINE_BRACKET = re.compile(r'（([^（）\r\n]+)）|\(([^()\r\n]+)\)')
_NO_COLON_SPEAKER = re.compile(r'^\s*([\u3400-\u9fff·]{1,24}\s*[（(][^（）()\r\n]{1,100}[）)])(?=\s*[A-Za-z])')


class _PrefixMatch:
    def __init__(self, text, delimiter, body_start=None):
        self.text, self.delimiter = text, delimiter
        self.body_start = delimiter + 1 if body_start is None else body_start

    def __getitem__(self, index):
        return self.text if index == 0 else self.text[:self.delimiter] if index == 1 else self.text[self.body_start:]

    def group(self, index=0):
        return self[index]

    def start(self, index=0):
        return self.body_start if index == 2 else 0

    def end(self, index=0):
        return self.delimiter if index == 1 else len(self.text)


class _Prefix:
    def match(self, text):
        if not isinstance(text, str):
            return None
        joined = _NO_COLON_SPEAKER.match(text)
        if joined:
            return _PrefixMatch(text, joined.end(1), joined.end(1))
        depth = 0
        for index, char in enumerate(text):
            if char in '\r\n':
                break
            if char in _OPEN:
                depth += 1
            elif char in _CLOSE:
                depth -= 1
            elif char in '：:' and depth == 0:
                return _PrefixMatch(text, index) if text[:index].strip() else None
        # Retain a locatable syntax error for an unclosed speaker annotation.
        return LEGACY_PREFIX.match(text) if depth else None


PREFIX = _Prefix()


def _key(value):
    return re.sub(r'[ \t_\-]+', '', value).casefold()


def annotations(value, offset=0, *, prefix_only=False):
    """Return exact balanced spans; tolerate only mixed glyphs, never missing glyphs."""
    result = []
    index = 0
    while index < len(value):
        while index < len(value) and value[index] in ' \t':
            index += 1
        if index == len(value):
            break
        if value[index] not in _OPEN:
            if prefix_only:
                break
            raise ValueError('SOURCE_LABEL_TRAILING_TEXT')
        start = index
        depth = 0
        while index < len(value):
            char = value[index]
            if char in _OPEN:
                depth += 1
                if depth > 8:
                    raise ValueError('SOURCE_DIRECTION_NESTING_LIMIT')
            elif char in _CLOSE:
                depth -= 1
                if depth < 0:
                    raise ValueError('SOURCE_DIRECTION_BRACKETS_UNBALANCED')
            if char in '\r\n' or ord(char) < 32 and char != '\t':
                raise ValueError('SOURCE_DIRECTION_CONTROL_CHARACTER')
            index += 1
            if depth == 0:
                break
        if depth:
            raise ValueError('SOURCE_DIRECTION_BRACKETS_UNBALANCED')
        inner = value[start + 1:index - 1]
        if not inner.strip() or len(inner) > 500:
            raise ValueError('SOURCE_DIRECTION_EMPTY_OR_TOO_LONG')
        result.append({'text': inner, 'source_text': value[start:index],
                       'start': offset + start, 'end': offset + index})
    return result, index


def _meaning(span):
    """One explicit voice token may share a bracket with performance text."""
    text = span['text'].strip()
    # Explicit inner speech with an audio reverb direction; keep its source span.
    if re.fullmatch(r'内心混响\s*O\.?S\.?', text, re.I):
        return 'internal', span
    direct = VOICE.get(_key(text))
    if direct:
        return direct, span if _key(text) in ('心中惊呼', '画外喊') else None
    parts = _parts(text)
    modes = [VOICE[_key(part)] for part in parts if _key(part) in VOICE]
    directions = [part for part in parts if _key(part) not in VOICE]
    if modes:
        if len(set(modes)) != 1:
            raise ValueError('CONFLICTING_SOURCE_VOICE_LABELS')
        if any(_unresolved_voice_claim(part)
               for part in directions):
            raise ValueError('AMBIGUOUS_SOURCE_VOICE_ANNOTATION')
        return modes[0], span if directions else None
    if _unresolved_voice_claim(text):
        raise ValueError('AMBIGUOUS_SOURCE_VOICE_ANNOTATION')
    return None, span


def _unresolved_voice_claim(text):
    # A phone-handling action does not assert that the sound comes from a
    # different owner. Remove only these explicit verb/object phrases before
    # checking the remainder for unknown voice ownership.
    # A connection tone is a sound cue, regardless of who says the following line.
    tone = r'(?:电话|手机)接通(?:提示)?音(?:[“「]?(?:嘟+|滴+)[”」]?)?(?:响起|响了)?(?=\s*(?:$|[，、,；;。]))'
    rest = _PHONE_ACTION.sub('', re.sub(tone, '', text))
    rest = _NON_VOICE_DIRECTION.sub('', rest)
    return bool(_VOICE_CLAIM.search(rest))


def voice_channel(spans):
    channels = []
    for span in spans:
        parts = _parts(span['text'].strip())
        phone = any(_key(part) in ('电话音','电话声') for part in parts)
        for part in parts:
            key = _key(part)
            mode = VOICE.get(key)
            if mode:
                channels.append('internal' if mode == 'internal' else
                    'voice_over' if not phone and key in ('vo', 'v.o.', 'v.o', 'voiceover') else 'off_screen')
    if len(set(channels)) > 1:
        raise ValueError('CONFLICTING_SOURCE_VOICE_LABELS')
    return channels[0] if channels else None


def parse_label(label, *, allow_plain=True, numbered=False):
    if not isinstance(label, str):
        return None
    if len(label) > 4096:
        raise ValueError('SOURCE_SPEAKER_LABEL_TOO_LONG')
    original = label
    stripped = label.strip()
    first = re.search('[（(]', stripped)
    if first:
        name = stripped[:first.start()].strip()
        # Do not interpret prose or production instructions as a speaker just
        # because they contain a bracket before a colon.
        if numbered:
            from source_numbered_speaker_compat import PERSON as person_pattern
        else:
            person_pattern=LEGACY_PERSON
        if not _person_label(name,person_pattern):
            return None
        tail = stripped[first.start():]
        trailing = _TRAILING_VOICE.search(tail)
        if trailing and trailing.start() > 0 and tail[:trailing.start()].rstrip().endswith(tuple(_CLOSE)):
            spans, _ = annotations(tail[:trailing.start()], first.start())
            start=first.start()+trailing.start(1)
            spans.append({'text':trailing.group(1),'source_text':trailing.group(1),
                          'start':start,'end':first.start()+trailing.end(1)})
        else:
            spans, _ = annotations(tail, first.start())
    else:
        if any(char in _CLOSE for char in stripped):
            # A lone closing bracket directly after an otherwise valid name is
            # a common typing error; retain the source and parse the name only.
            candidate=stripped[:-1].strip() if stripped[-1:] in _CLOSE else ''
            if candidate and not any(char in _CLOSE for char in candidate) and _person_label(candidate,LEGACY_PERSON):
                stripped=candidate
            else:
                raise ValueError('SOURCE_DIRECTION_BRACKETS_UNBALANCED')
        attached = _ATTACHED.fullmatch(stripped) or _ATTACHED_CJK.fullmatch(stripped)
        if attached:
            name = attached[1].strip()
            spans = [{'text': attached[2], 'source_text': attached[2],
                      'start': attached.start(2), 'end': attached.end(2)}]
        else:
            name, spans = stripped, []
    if numbered:
        from source_numbered_speaker_compat import PERSON
    else:
        PERSON = LEGACY_PERSON
    if not _person_label(name,PERSON):
        return None
    leading = len(original) - len(original.lstrip())
    modes, directions = [], []
    for span in spans:
        mode, direction = _meaning(span)
        if mode:
            modes.append(mode)
        if direction:
            directions.append({**direction, 'start': direction['start'] + leading,
                               'end': direction['end'] + leading})
    if len(set(modes)) > 1:
        raise ValueError('CONFLICTING_SOURCE_VOICE_LABELS')
    channel = voice_channel(spans)
    voice = modes[0] if modes else None
    if voice is None and not allow_plain:
        return None
    return {'name': name, 'voice_mode': voice, 'voice_channel': channel, 'label': original,
            'directions': [item['text'] for item in directions],
            'direction_spans': directions,
            'speaker': name + ('（OS）' if voice == 'internal' else
                               '（VO）' if voice == 'offscreen' else '')}


def line(text, *, numbered=False, inline_pattern=None, inline_filter=None):
    match = PREFIX.match(text) if isinstance(text, str) else None
    if not match:
        return None
    parsed = parse_label(match[1], numbered=numbered)
    if parsed is None:
        return None
    leading, used = annotations(match[2], match.start(2), prefix_only=True)
    modes, directions = [], []
    for span in leading:
        mode, direction = _meaning(span)
        if mode:
            modes.append(mode)
        if direction:
            directions.append(direction)
    if len(set(modes)) > 1 or parsed['voice_mode'] and modes and parsed['voice_mode'] != modes[0]:
        raise ValueError('CONFLICTING_SOURCE_VOICE_LABELS')
    mode = parsed['voice_mode'] or (modes[0] if modes else None)
    channel = voice_channel(leading) or parsed['voice_channel']
    if parsed['voice_channel'] and voice_channel(leading) and parsed['voice_channel'] != voice_channel(leading):
        raise ValueError('CONFLICTING_SOURCE_VOICE_LABELS')
    speech_start = match.start(2) + used
    while speech_start < len(text) and text[speech_start] in ' \t':
        speech_start += 1
    speech_end = len(text.rstrip(' \t'))
    performance = [{**span, 'start': span['start'] + match.start(1),
                    'end': span['end'] + match.start(1), 'location': 'speaker_label'}
                   for span in parsed['direction_spans']]
    performance.extend({**span, 'location': 'body_prefix'} for span in directions)
    inline=[]
    for match_inline in _INLINE_BRACKET.finditer(text,speech_start,speech_end):
        content=match_inline.group(1) if match_inline.group(1) is not None else match_inline.group(2)
        prefix=text[speech_start:match_inline.start()]
        quoted=(prefix.count('"') % 2 != 0 or prefix.count('“') > prefix.count('”')
                or prefix.count('「') > prefix.count('」') or prefix.count('『') > prefix.count('』'))
        if (not quoted and re.search(r'[A-Za-z]', prefix)
                and re.search(r'[\u3400-\u9fff]',content) and (inline_pattern or _INLINE_ACTION).search(content)
                and (inline_filter is None or inline_filter(content))):
            inline.append({'text':content,'source_text':match_inline.group(0),
                           'start':match_inline.start(),'end':match_inline.end(),'location':'body_inline'})
    fragments=[];cursor=speech_start
    for span in inline:
        fragment=text[cursor:span['start']].strip()
        if fragment:
            left=cursor+len(text[cursor:span['start']])-len(text[cursor:span['start']].lstrip())
            fragments.append({'text':fragment,'start':left,'end':left+len(fragment)})
        cursor=span['end']
    fragment=text[cursor:speech_end].strip()
    if fragment:
        left=cursor+len(text[cursor:speech_end])-len(text[cursor:speech_end].lstrip())
        fragments.append({'text':fragment,'start':left,'end':left+len(fragment)})
    performance.extend(inline)
    return {**parsed, 'voice_mode': mode, 'voice_channel': channel,
            'speaker': parsed['name'] + ('（OS）' if mode == 'internal' else
                                         '（VO）' if mode == 'offscreen' else ''),
            'spoken_text': '\n'.join(item['text'] for item in fragments) if inline else text[speech_start:speech_end],
            'speech_start': speech_start, 'speech_end': speech_end,
            'speech_fragments': fragments if inline else [], 'performance_spans': performance}


def units(text, *, numbered=False):
    if not isinstance(text, str):
        raise ValueError('SOURCE_TEXT_NOT_STRING')
    rows, offset = [], 0
    for index, raw in enumerate(text.splitlines(keepends=True)):
        value = raw.rstrip('\r\n')
        if value.strip():
            parsed = line(value, numbered=numbered)
            if parsed is None:
                raise ValueError('MULTILINE_SOURCE_STRUCTURE_UNRESOLVED')
            parsed['performance_spans'] = [
                {**item, 'start': item['start'] + offset, 'end': item['end'] + offset}
                for item in parsed['performance_spans']]
            parsed['speech_fragments'] = [
                {**item, 'start':item['start']+offset, 'end':item['end']+offset}
                for item in parsed['speech_fragments']]
            rows.append({**parsed, 'line_index': index,
                         'speech_start': parsed['speech_start'] + offset,
                         'speech_end': parsed['speech_end'] + offset})
        offset += len(raw)
    return rows
