"""Decode complete JSON; tolerate only identical repeated root objects."""
import json
import re

CONFLICTING_ROOTS = '响应包含不同的多个JSON结果，未自动选择；原始回执已保留。'
_SPACE = re.compile(r'\s*')
_COLON = re.compile(r'\s*:\s*')


def closed_object_members(raw, start, allowed, decoder, *, before=None):
    """Read complete members of an interrupted object from just after its opening brace."""
    seen=set()
    cursor=_SPACE.match(raw,start).end()
    while cursor < len(raw) and raw[cursor]!='}':
        try:
            key,end=decoder.raw_decode(raw,cursor)
            if not isinstance(key,str) or key not in allowed or key in seen:
                raise ValueError('回执对象包含未请求或重复的字段。')
            colon=_COLON.match(raw,end)
            if not colon:
                return
            if key==before:
                yield key,colon.end()
                return
            value,end=decoder.raw_decode(raw,colon.end())
        except json.JSONDecodeError:
            return
        seen.add(key)
        yield key,value
        cursor=_SPACE.match(raw,end).end()
        if cursor>=len(raw) or raw[cursor]=='}':
            return
        if raw[cursor]!=',':
            raise ValueError('回执字段之间缺少分隔符。')
        cursor=_SPACE.match(raw,cursor+1).end()


def _consistent_pairs(pairs):
    result={}
    for key,value in pairs:
        if key in result and json.dumps(result[key],ensure_ascii=False,sort_keys=True)!=json.dumps(value,ensure_ascii=False,sort_keys=True):
            raise ValueError('响应中同一字段存在不同结果：'+str(key))
        result[key]=value
    return result


def decode_response(raw):
    roots = iter_response_objects(raw)
    obj = next(roots)
    canonical = None
    count = 1
    for count,extra in enumerate(roots,start=2):
        if canonical is None:
            canonical=json.dumps(obj,sort_keys=True,ensure_ascii=False)
        if json.dumps(extra,sort_keys=True,ensure_ascii=False)!=canonical:
            raise ValueError(CONFLICTING_ROOTS)
    return obj, count


_PROLOGUE = re.compile(r'^(?:我会|我将|下面(?:是|给出)|以下(?:是|为|给出)|Here is\b|Here are\b|I will\b|I.ll\b)',re.I)
_REFUSAL = re.compile(r'抱歉|无法|不能|拒绝|不提供|不能完成|not able|cannot|can.t|refus|sorry',re.I)


def response_prologue(raw):
    """Recognize a bounded, plain introductory sentence. Do not hunt through text for JSON."""
    if not isinstance(raw,str):return ''
    value=raw.strip().lstrip('\ufeff').lstrip()
    if not _PROLOGUE.match(value):return ''
    at=value.find('{')
    if not 0<at<=320:return ''
    prefix=value[:at].strip()
    if (not prefix or _REFUSAL.search(prefix) or any(c in prefix for c in '{}[]'+chr(96))
            or not re.search(r'[。.!！:：]$',prefix)):
        return ''
    return value[:at]


def strict_wire_object(raw,*,object_pairs_hook):
    """Apply the normal bounded preamble rule to a single complete wire value."""
    value=raw.strip().lstrip('\ufeff').lstrip()
    if value.startswith('```'):
        lines=value.splitlines()
        if lines[-1].strip()=='```' and lines[0].strip().casefold() in ('```','```json'):
            value='\n'.join(lines[1:-1]).strip()
    prefix=response_prologue(value)
    def reject(value):
        raise ValueError('non-finite number: '+value)
    obj=json.loads(value[len(prefix):].lstrip(),object_pairs_hook=object_pairs_hook,parse_constant=reject)
    if not isinstance(obj,dict):raise ValueError('根节点必须是唯一的JSON对象')
    return obj


def iter_response_objects(raw):
    """Yield consecutive JSON objects, keeping duplicate-key checks for each object."""
    if not isinstance(raw, str):
        raise ValueError('raw必须为文本')
    value = raw.strip().lstrip('\ufeff').lstrip()
    if value.startswith('```'):
        lines = value.splitlines()
        if lines[-1].strip() == '```':
            value = '\n'.join(lines[1:-1])
    prefix=response_prologue(value)
    if prefix:
        value=value[len(prefix):].lstrip()
    decoder = json.JSONDecoder(object_pairs_hook=_consistent_pairs)
    obj, end = decoder.raw_decode(value)
    if not isinstance(obj, dict):
        raise ValueError('根节点必须是JSON对象')
    if prefix and value[end:].strip():
        raise ValueError('带前置说明的响应必须只包含一个完整JSON对象。')
    yield obj
    while value[end:].strip():
        tail = value[end:].lstrip()
        extra, consumed = decoder.raw_decode(tail)
        if not isinstance(extra, dict):
            raise ValueError(CONFLICTING_ROOTS)
        yield extra
        end = len(value) - len(tail) + consumed
