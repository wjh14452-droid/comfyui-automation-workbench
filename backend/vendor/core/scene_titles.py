"""Strict scene-heading parsing, with opt-in support for time-first scripts."""
import re
_PREFIX=re.compile(r'^\s*\d+\s*[-－]\s*\d+\s*[、.．:：]?\s*(?P<body>.+?)\s*$')
_TIME=r'白天|黑夜|夜晚|晚上|黎明|凌晨|清晨|上午|中午|下午|傍晚|黄昏|日|夜|晨|早|晚|昏'
_SCOPE=r'内/外|外/内|内|外'
_PLACE_LAST=re.compile(r'^(?P<place>.+?)(?:\s+|/)(?P<time>'+_TIME+r')\s+(?P<scope>'+_SCOPE+r')$')
# These suffixes describe timing or continuity after an already explicit scope.
_SCOPE_SUFFIX = re.compile(r'(?<=[内外])\s*[（(](?:续|闪回|接上场|接前场|'
                           r'(?:次日|当日|同日|翌日|隔天|第二天)(?:清晨|早晨|早上|上午|中午|下午|傍晚|夜间|夜晚|凌晨)?'
                           r'|当晚|次晨)[）)]$')
_TIME_FIRST=re.compile(r'^(?P<time>'+_TIME+r')\s+(?P<scope>'+_SCOPE+r')\s+(?P<place>.+?)$')
_WRAPPED=re.compile(r'^(?:【[^【】\n]+】|\[[^\[\]\n]+\])(?:\s*/\s*(?:【[^【】\n]+】|\[[^\[\]\n]+\]))*$')
_CAST_METADATA_HEADING=re.compile(
    r'^\s*(?:\d+\s*[-－]\s*\d+\s*[.、:]?\s*)?'
    r'(?:出场人物|人物|角色|演员|CHARACTERS|CAST)\s*(?:[:：]|$)', re.IGNORECASE)
def numbered_scene_locations(text, *, include_time_first=False):
    source=str(text).strip()
    if '\n' in source:return []
    # A cast list may be glued to a closed numbered heading in document extraction.
    # Recognize only its explicit metadata suffix, never arbitrary story prose.
    source=re.sub(r'(?<=[】\]])\s*人物[：:][^\n。！？：:]+$', '', source)
    if any(x in source for x in ('人物：','人物:')):return []
    prefix=_PREFIX.fullmatch(source)
    if not prefix:return []
    body=prefix['body']
    if body.startswith(('【','[')):
        if not _WRAPPED.fullmatch(body):return []
        parts=re.findall(r'【([^【】]+)】|\[([^\[\]]+)\]',body)
        bodies=[a or b for a,b in parts]
    else:bodies=[body]
    result=[]
    for value in bodies:
        heading=value.strip()
        match=_PLACE_LAST.fullmatch(_SCOPE_SUFFIX.sub('', heading))
        if match:
            place,scope=match['place'],match['scope']
        elif include_time_first and (time_first:=_TIME_FIRST.fullmatch(heading)):
            # New-format tasks opt into this exact numbered `夜 外 地点` form.
            # Historical tasks keep their prior parser and frozen statistics.
            place,scope=time_first['place'],time_first['scope']
        else:
            return []
        place=re.sub(r'\s+',' ',place).strip()
        if not place or any(x in place for x in ('【','】','[',']')):return []
        result.append(place+'（'+scope+'）')
    return result
def numbered_scene_location(text):
    locations=numbered_scene_locations(text)
    return ' / '.join(locations) if locations else None


def statistic_scene_locations(block, *, include_time_first=False):
    """Use the existing statistics' explicit title/metadata parsing, without inference.

    Returns each supplied space independently. Source text and block IDs stay
    untouched; this does not merge aliases or decide physical scene identity.
    """
    text = str(block.get('text') or '').strip()
    structured = block.get('location') or block.get('scene')
    locations = (numbered_scene_locations(text, include_time_first=include_time_first)
                 if not structured else [])
    structured = structured or (locations[0] if locations else None)
    if not structured and block.get('kind') == 'scene':
        # Preserve the statistics parser's cast/unsupported-numbered guard.
        if (not _CAST_METADATA_HEADING.match(text)
                and not re.match(r'^\s*\d+\s*[-－]\s*\d+\s*[、.．:：]?\s*(?:[【\[]|(?:日|夜|晨|晚|黎明|清晨|黄昏)\s+(?:内/外|外/内|内|外)\s+)', text)):
            value = re.sub(r'^\s*\d+\s*[-－]\s*\d+\s*[.、:]?\s*', '', text)
            value = re.sub(r'\b(?:INT|EXT|INTERIOR|EXTERIOR|I/E|DAY|NIGHT|MORNING|EVENING|DAWN|DUSK|CONTINUOUS)\b\.?', ' ', value, flags=re.I)
            value = re.sub(r'(^|[，,。.;；\s])(?:日|夜|晨|早|晚|黄昏|内|外)(?=([，,。.;；\s]|$))', ' ', value)
            value = re.sub(r'\s*[-—]\s*$', '', value)
            structured = re.sub(r'[，,。.;；:\s]+', ' ', value).strip(' .,:;-')
    if not structured or _CAST_METADATA_HEADING.match(str(structured)):
        return []
    return [re.sub(r'\s+', ' ', str(name or '')).strip(' .,:;-')
            for name in locations or [structured]
            if re.sub(r'\s+', ' ', str(name or '')).strip(' .,:;-')]
