"""Project explicit source location and day/night evidence into storyboard checks."""

import re
from collections import defaultdict

LEGACY_CONTRACT = 'ISSUED_SCENE_REFERENCE_INTEGRITY_V1'
CONTRACT = 'ISSUED_SCENE_REFERENCE_INTEGRITY_V2'
EVIDENCE_KEY = 'issued_scene_evidence'
TIME_PREFIX_CONTRACT = 'REQUIRED_SCENE_TIME_PREFIX_V1'

_NUMBER = re.compile(r'^\s*[【\[]?\s*(\d{1,3})\s*[-—－]\s*(\d{1,3})(?!\d)')
_CONTINUATION = re.compile(
    r'^\s*[△▲●]?\s*[【\[（(]?\s*(?:承接|接|切回|返回|continues?\s+(?:from\s+)?(?:scene\s+)?)'
    r'\s*[【\[（(]?\s*(\d{1,3})\s*[-—－]\s*(\d{1,3})(?=\s|[。,.，、：:）)】\]]|$)', re.I)
_SINGLE_FLASHBACK = re.compile(r'^\s*[△▲●]?\s*闪回\s*(\d{1,3})\s*[-—－]\s*(\d{1,3})(?!\d)[^。！？\n]*画面\s*[。！!]?\s*$')
_DAY_NIGHT_TRANSITION = re.compile(r'(夜(?:晚|间)?\s*(?:转|到|至|变为)\s*(?:日|晨|白天|早晨)|(?:日|白天)\s*(?:转|到|至|变为)\s*夜(?:晚|间)?)')
_DAY = r'(?:日间|白天|白日|白昼|次日晨|次日午|当日晨|当日午|清晨|早晨|上午|中午|下午|晨间|早间|日|晨|早)'
_NIGHT = r'(?:黎明前|夜晚|深夜|半夜|午夜|夜间|夜里|当晚|昨晚|次日晚|晚上|夜|晚)'
_TIME = rf'(?P<time>{_DAY}|{_NIGHT})'
_TIME_AFTER_PLACE = re.compile(rf'(?:^|\s){_TIME}\s*(?:[/／]\s*)?(?:内外|外内|内|外)\s*[】\]]?\s*$', re.I)
_TIME_BEFORE_PLACE = re.compile(rf'^\s*[【\[]?\s*{_TIME}\s*(?:[/／]\s*|\s+)(?:内外|外内|内|外)\s+', re.I)
_TIME_ENGLISH = re.compile(r'^(?:INT\.?|EXT\.?|INT\.?/EXT\.?)\s+(.+?)\s+[-–—]\s+(DAY|NIGHT|MORNING|AFTERNOON)\s*[】\]]?\s*$', re.I)
_UNFIXED_TIME = re.compile(r'\s+(?:黎明|黄昏|傍晚|拂晓|凌晨|夜转(?:晨|日)|日转夜|晨昏|次日)\s*$')
_TIME_SHOT = re.compile(
    rf'^\s*(?:\[\s*(?:Time|日夜)\s*[:：]\s*)?{_TIME}(?:\s*[／/]?\s*(?:内外|外内|内|外))?'
    r'(?=\s*(?:[,，:：。\]]|$))', re.I)
_TIME_SHOT_ENGLISH = re.compile(r'^\s*(?:\[\s*Time\s*:\s*)?(DAY|NIGHT|MORNING|AFTERNOON)(?=\s*[,.:\]]|$)', re.I)
_INTERIOR = re.compile(r'(?:^|\s)(?:内外|外内|内|外)\s*[】\]]?\s*$|^(?:INT\.?|EXT\.?|INT\.?/EXT\.?)\s+', re.I)
_TRANSITION = re.compile(
    r'^(?:次日|翌日|翌晨|翌晚|一夜后|天亮后|日落后|夜转|日转|梦境|闪回|回忆|白天转夜间|'
    r'(?:(?:the\s+)?next day|later that night|at dawn|day to night|night to day|flashback)\b)', re.I)
_ACTION_TRANSITION = re.compile(
    r'^\s*[△▲●]?\s*[【\[（(]?\s*(?:次日(?:清晨|早晨|中午|下午|夜晚)?|翌日|翌晨|翌晚|一夜后|'
    r'天亮后|日落后|夜转(?:晨|日)|日转夜|闪回(?:结束)?|回忆结束|梦境(?:结束)?|(?:the\s+)?next day|later that night|at dawn|'
    r'day to night|night to day|flashback)(?=\s*(?:[】\]）)。,，.：:]|$))', re.I)
_SOURCE_TWILIGHT = re.compile(
    r'^\s*[△▲●]?\s*[【\[（(]?\s*(?:暮色四合|暮色渐(?:浓|深|沉|暗)|暮色降临|黄昏(?:时分|降临)?|'
    r'傍晚(?:时分)?|天色渐暗|夜幕渐(?:降|垂)|(?:at\s+)?dusk|twilight)(?=[\s，,。.:：】\]）)]|$)'
    r'|[（(]\s*(?:仰头)?(?:望|瞥|看)(?:了)?(?:一眼|眼)?(?:渐暗的天色|天色渐暗)(?=[\s/／，,）)])'
    r'|从(?:日头正中|正午|白天)[^。！？；]{0,12}?(?:到|至)夕阳西下', re.I)
_SHOT_SUNSET = re.compile(r'^\s*(?:白天(?:，|,|至|到)\s*)?(?:夕阳西下|夕阳暖光|日落|黄昏)')
_MONTAGE = re.compile(r'(?:^|[。；;])\s*(?:日夜更替|昼夜交替)\s*[。；;]?\s*$')
_EXPLICIT_ACTION_TIME = re.compile(
    r'^\s*[△▲●]?\s*(?:【|\[)?(当夜|当晚|当天晚上|次日夜晚|同日深夜|当天白天|翌日清晨|次日清晨|次日上午|次日下午|天刚亮|'
    r'later that night|the next morning)(?=[，,。:：】\]\s]|$)',re.I)

_PLAYBACK_TRIGGER = re.compile(r'按(?:下|了|动)?(?:了)?播放键|(?:对|朝|冲)[^。；]{0,18}打(?:了)?(?:个|一记)?响指')
_SCREEN_MEDIA = re.compile(r'(?:巨幕|大屏|屏幕|画面中|显示屏)[^。；]{0,14}(?:播出|播放|回放|亮起|出现)')
_SCREEN_INTERIOR = re.compile(r'(?:切(?:进|入|到|至)|镜头进入|特写)[^。；]{0,14}(?:巨幕(?:上|内)?的?(?:视频|画面)|屏幕内|录像中|审讯室)|(?:视频中|录像中|屏幕内|画面内)[^。；]{0,20}(?:坐在|坐着|站在|面对镜头)')
_INSIDE_RECORDING = re.compile(
    r'(?:切(?:入|进|至|到)|进入|全屏(?:显示)?|全画幅|直接拍)[^。；]{0,22}(?:录像(?:内容|画面|中)|回放(?:内|中|画面)|监控画面|屏幕内)'
    r'|(?:^|[，。；])(?:录像|回放|监控画面)(?:中|内|里)[，：]|(?:cut to|inside|full.frame)\s+(?:the\s+)?(?:recording|footage|playback)',re.I)
_STAGE_PLAYBACK = re.compile(r'按(?:下|了|动)?(?:了)?播放键|打(?:了)?(?:个|一记)?响指|(?:巨幕|大屏|屏幕)[^。；]{0,7}(?:亮起|亮度变化|启动)|屏幕光映')
_INSTRUCTION = (
    '\n场景来源约束：issued_scene_evidence.locations 为原稿明确站位或结构化地点编号；当镜实际展示该段落时，'
    '直接使用对应地点编号，不能用同场的邻近地点。电话对端、被望向的房间或画外空间不等于当前画面地点。'
    '同一段确实展示多个明确地点时按发生先后拆镜，人物特写也写实际所在地点。'
    '同一段标有recorded_locations时，现场镜用locations，明确切入回放内容的镜头用recorded_locations。两个空间分开选人，不把屏中人放到现场。'
    'issued_scene_evidence.times 给出源场标题或明确承接场的日夜范围。'
    '源段落明确且属于同一日夜时，工作台从场次继承日夜，无须重复输出固定前缀。director_plan保留镜内光线变化；如主动写日夜，不得与源证据冲突。'
    '无另一个原稿转场或时间变化时，连续镜头与不同视频段保持同一日夜；变化以原稿明确时间为准。'
    '原稿明确进入暮色、黄昏等过渡时，按原词延续到下一个明确时间点，不强填白天或夜晚。'
    '无确定日夜证据时依据原文处理，未知可不写，不能用参照图的光照替换原稿日夜。'
    '同一原文段落从按播放键触发到播放屏幕内容时可由两镜共用编号：实际触发的一镜用现场空间，切入画面内的一镜用录像空间。'
    '不要把录像地点套在台上操作的人身上；也不要把录像内拍摄当作现场。'
    '这些字段是输入约束，不要复制进输出结构。\n'
)


def _normal(text):
    return ''.join(text.casefold().split()) if isinstance(text, str) else ''


def _time(value):
    return 'night' if re.fullmatch(_NIGHT, value) or value.casefold() == 'night' else 'day'


def _action_time(text):
    match = _EXPLICIT_ACTION_TIME.match(text)
    if match:
        token = match[1].lower()
        return 'night' if '晚' in token or '夜' in token or 'night' in token else 'day'
    return None


def shot_time(direction):
    match=_TIME_SHOT.match(direction or '') or _TIME_SHOT_ENGLISH.match(direction or '')
    return _time(match[1]) if match else None


_SPACE_MARKER = {'内': 'interior', '外': 'exterior', 'int': 'interior', 'ext': 'exterior'}


def heading_space(text):
    """Read only an explicit single interior/exterior marker from a scene heading."""
    text = (text or '').strip()
    prefix = _NUMBER.match(text)
    title = (text[prefix.end():].lstrip(' 　.、:：-') if prefix else text).lstrip('【[')
    english = re.match(r'^(INT|EXT)\.?\s+(?![/／])', title, re.I)
    if english:
        return _SPACE_MARKER[english[1].lower()]
    if re.search(r'(?:内外|外内|内\s*[/／]\s*外|外\s*[/／]\s*内)', title):
        return None
    after = re.search(rf'(?:^|\s){_TIME}\s*(?:[/／]\s*)?(?P<space>内|外)\s*[】\]]?\s*$', title)
    before = re.match(rf'^{_TIME}\s*(?:[/／]\s*|\s+)(?P<space>内|外)(?=\s|[|｜])', title)
    separated = re.match(rf'^{_TIME}\s*[|｜]\s*(?P<space>内|外)\s*[|｜]', title)
    match = after or before or separated
    return _SPACE_MARKER[match['space']] if match else None


def scene_enclosures(source_units, relationships):
    """Give the main location its source heading's enclosure, scoped to its own paragraphs."""
    headers = {row['paragraph_id']: heading_space(row.get('text')) for row in source_units
               if row.get('kind') == 'scene' and row.get('paragraph_id')}
    grouped = defaultdict(set)
    for scene in relationships:
        locations, source = scene.get('location_refs') or [], scene.get('source_paragraph_ids') or []
        formats = {headers[ref] for ref in source if headers.get(ref)}
        if len(formats) != 1 or not locations:
            continue
        # A secondary sublocation can be on the other side of a door.
        for paragraph in source:
            grouped[locations[0], paragraph].update(formats)
    return {pair: next(iter(values)) for pair, values in grouped.items() if len(values) == 1}


def heading_number(text):
    match = _NUMBER.match(text or '')
    return tuple(map(int, match.groups())) if match else None


def continuation_ref(text):
    match = _CONTINUATION.match(text or '')
    return tuple(map(int, match.groups())) if match else None


def _heading(text):
    text = text.strip()
    number = _NUMBER.match(text)
    title = text[number.end():].lstrip(' 　.、:：-') if number else text
    english = _TIME_ENGLISH.fullmatch(title)
    last = _TIME_AFTER_PLACE.search(title)
    first = _TIME_BEFORE_PLACE.match(title)
    if english:
        place, time = english.groups()
    elif last:
        place, time = title[:last.start()], last['time']
    elif first:
        place, time = title[first.end():], first['time']
    else:
        place, time = _INTERIOR.sub('', title), None
        place = _UNFIXED_TIME.sub('', place)
    ambiguous_time = bool(re.search(r'日转夜|夜转(?:日|晨)|夜到早晨|day\s+to\s+night|night\s+to\s+(?:day|dawn)', title, re.I))
    return place.strip(' 　【】[]'), _time(time) if time and not ambiguous_time else None


def _previous_time(project, current_episode, link):
    if not project or not isinstance(current_episode, str) or not re.fullmatch(r'EP\d+', current_episode):
        return None
    if link[0] != int(current_episode[2:]) - 1:
        return None
    heading_times = []
    for episode in project.get('episodes', ()):
        if episode.get('id') != f'EP{link[0]:03d}':
            continue
        for line in episode.get('text', '').splitlines():
            if heading_number(line) == link:
                heading_times.append(_heading(line)[1])
    return heading_times[0] if len(heading_times) == 1 else None


def _asset_names(assets):
    result = {}
    for asset in assets:
        if asset.get('asset_type') != 'LOCATION':
            continue
        definition = asset.get('definition') or {}
        if not isinstance(definition, dict):
            definition = {}
        aliases = definition.get('aliases')
        result[asset.get('asset_id')] = {
            name for name in (asset.get('name'), definition.get('source_name'),
                              *(aliases if isinstance(aliases, list) else []))
            if isinstance(name, str) and name.strip()
        }
    return result


def _source_location(text, candidate_ids, asset_names, heading_place):
    # Match exact asset names or unique room labels from the explicit heading.
    # A room merely mentioned, looked toward or heard from cannot fix camera space.
    names = defaultdict(set)
    short_names = [_normal(part) for part in re.split(r'[/／]', heading_place)]
    short_names.extend(_normal(part.rsplit(maxsplit=1)[-1]) for part in re.split(r'[/／]', heading_place) if part.strip())
    for ref in candidate_ids:
        for name in asset_names.get(ref, ()):
            normalized = _normal(name)
            names[normalized].add(ref)
            for short in short_names:
                if len(short) > 1 and normalized.endswith(short):
                    names[short].add(ref)
    if not names or not isinstance(text, str):
        return None
    valid = [name for name, refs in names.items() if len(refs) == 1]
    if not valid:
        return None
    alternatives = '|'.join(re.escape(name) for name in sorted(valid, key=lambda name: (-len(name), name)))
    text = _normal(text)
    established = re.findall(
        rf'(?:站在|坐在|留在|待在|身处)({alternatives})(?:里|内)?(?=[，,。.!！；;]|$)'
        rf'|(?:^[△▲●]?|[。.!！；;])({alternatives})(?:里|内)[，,：:]', text)
    refs = {next(iter(names[position or prefix])) for position, prefix in established}
    if len(refs) != 1:
        return None
    # A named sightline is context, while a position or movement may set the shot location.
    physical_text = re.sub(
        rf'(?:看向|望向|瞥向|看了(?:一眼|眼)|望了(?:一眼|眼)|听见|听到|提到)'
        rf'(?:{alternatives})(?:的方向)?(?=[，,。.!！；;]|$)',
        '', text)
    possible = {next(iter(names[name])) for name in re.findall(alternatives, physical_text)}
    if possible != refs or re.search(rf'(?:走进|进入|退进|转入|返回|走到|离开)(?:{alternatives})(?:里|内)?(?=[，,。.!！；;]|$)', text):
        return None
    return next(iter(refs))


def _scene_times(units, timing, first_action, lookup):
    """Partition a source heading by explicit return or transition markers."""
    start = 0
    ranges = []
    for index, unit in enumerate(units[1:], 1):
        kind, text = unit.get('kind'), unit.get('text') or ''
        if kind not in ('action', 'narration', 'unknown'):
            continue
        flashback = _SINGLE_FLASHBACK.fullmatch(text)
        if flashback:
            if timing and start <= index - 1:
                ranges.append((start, index - 1, timing))
            flashback_time = lookup((int(flashback.group(1)), int(flashback.group(2))))
            if flashback_time:
                ranges.append((index, index, flashback_time))
            start = index + 1
            continue
        link = continuation_ref(text)
        if link and unit is not first_action:
            if timing:
                ranges.append((start, index - 1, timing))
            timing = lookup(link)
            start = index
        elif explicit := _action_time(text):
            if timing:
                ranges.append((start, index - 1, timing))
            start, timing = index, explicit
        elif _SOURCE_TWILIGHT.search(text):
            if timing:
                ranges.append((start,index-1,timing))
            start,timing=index,None
        elif _ACTION_TRANSITION.match(text) or _MONTAGE.search(text):
            if timing:
                ranges.append((start, index - 1, timing))
            start, timing = index + 1, None
    if timing and start < len(units):
        ranges.append((start, len(units) - 1, timing))
    return ranges, timing


def recorded_locations(payload,locations):
    """A recording may share the room's source line, but needs its own issued place."""
    episode=(payload.get('formal_scene_relationships') or {}).get('episode') or {}
    screens={u.get('paragraph_id') for u in payload.get('source_units') or ()
             if u.get('kind')=='action' and not u.get('analysis_only') and not u.get('uncertain')
             and _SCREEN_MEDIA.search(u.get('text') or '')}
    out=defaultdict(set)
    if not screens:return {}
    for scene in episode.get('scenes') or ():
        places=scene.get('location_refs') or []
        if len(places)<2:continue
        anchors=screens.intersection(scene.get('source_paragraph_ids') or ())
        for entry in scene.get('location_evidence') or ():
            child=entry.get('location_ref')
            if child not in places[1:]:continue
            for pid in anchors.intersection(entry.get('source_evidence_ids') or ()):
                if locations.get(pid)==places[0]:
                    out[pid].add(child)
    return {pid:next(iter(choices)) for pid,choices in out.items() if len(choices)==1}


def _recording_view(payload, anchor, child, shot):
    """Honor a separately issued playback camera and its exclusive on-screen cast."""
    direction = shot.get('director_plan') or ''
    if _INSIDE_RECORDING.search(direction):
        return True
    # A shot can name a cutaway in the short description and describe the
    # recorded action in the plan. Do not infer it from the chosen location.
    description = shot.get('description') or ''
    if not (_INSIDE_RECORDING.search(description) or re.search(
            r'(?:^|[。；，])(?:只|仅|直接)?(?:呈现|展示|拍摄|显示)(?:主屏|屏幕|大屏)?(?:上|里|内)?的?(?:监控)?(?:回放|录像)(?:内容|画面)', direction)):
        return False
    visible = {v.get('binding_ref') for v in shot.get('visible_characters') or []}
    if not visible or None in visible:
        return False
    scenes = (payload.get('formal_scene_relationships') or {}).get('episode') or {}
    matches = [s for s in scenes.get('scenes') or () if anchor in (s.get('source_paragraph_ids') or ())
               and child in (s.get('location_refs') or [])[1:]]
    if len(matches) != 1:
        return False
    cast = matches[0].get('people') or []
    recorded_only = {b for p in cast if p.get('presence_type') == 'visible'
                     and set(p.get('location_refs') or ()) == {child} for b in p.get('binding_refs') or ()}
    return visible <= recorded_only


def prepare(request, project=None):
    """Freeze small, paragraph-addressable facts from the actual input."""
    request['scene_reference_contract'] = CONTRACT
    payload = request.get('payload') or {}
    payload.pop(EVIDENCE_KEY, None)
    request.pop('scene_time_prefix_contract', None)
    system = request.get('system', '').replace(_INSTRUCTION, '')
    request['system'] = system
    roster = payload.get('source_scene_roster') or []
    source_units = payload.get('source_units') or []
    if not roster or not source_units:
        return
    candidate_ids = defaultdict(set)
    for row in roster:
        if row.get('scene_ref') in (row.get('location_asset_ids') or []):
            for paragraph in row.get('source_paragraph_ids', ()):
                candidate_ids[paragraph].add(row['scene_ref'])
    hinted_headers = {row.get('paragraph_id') for row in payload.get('source_scene_header_hints', ())}
    heading_indices = [index for index, unit in enumerate(source_units)
                       if unit.get('kind') == 'scene' or unit.get('paragraph_id') in hinted_headers]
    asset_names = _asset_names(payload.get('asset_roster', ()))
    resolved_headings = {}
    def lookup(link):
        local = resolved_headings.get(link, ())
        if len(local) == 1:
            return local[0]
        if not local:
            return _previous_time(project, payload.get('episode_id'), link)
        return None

    times = []
    locations = {unit['paragraph_id']:unit['location_ref'] for unit in source_units
                 if unit.get('location_ref') in candidate_ids[unit.get('paragraph_id')]}
    established = defaultdict(set)
    episode = ((payload.get('formal_scene_relationships') or {}).get('episode') or {})
    for scene in episode.get('scenes') or ():
        for row in scene.get('location_evidence') or ():
            if row.get('source_grounded') is not True:
                continue
            aid = row.get('location_ref')
            for paragraph in row.get('source_evidence_ids') or ():
                if aid in candidate_ids[paragraph]:
                    established[paragraph].add(aid)
    for paragraph, refs in established.items():
        if len(refs)==1:
            locations.setdefault(paragraph, next(iter(refs)))
    for start, stop in zip(heading_indices, heading_indices[1:] + [len(source_units)]):
        header = source_units[start]
        title = header.get('text') or ''
        number = heading_number(title)
        place, timing = _heading(title)
        units = source_units[start:stop]
        first_action = next((unit for unit in units[1:] if unit.get('kind') == 'action'), None)
        continued_from = continuation_ref(first_action.get('text')) if first_action else None
        if not timing and continued_from and not _TRANSITION.match(place) and not _UNFIXED_TIME.search(_INTERIOR.sub('', title)):
            timing = lookup(continued_from)
        ranges, final_timing = _scene_times(units, timing, first_action, lookup)
        if number:
            resolved_headings.setdefault(number, []).append(final_timing)
        times.extend({'from_ref': units[a]['paragraph_id'], 'through_ref': units[b]['paragraph_id'],
                      'time': value} for a, b, value in ranges)
        for unit in units:
            paragraph = unit.get('paragraph_id')
            refs = candidate_ids[paragraph]
            if paragraph not in locations and unit.get('kind') == 'action' and len(refs) > 1:
                ref = _source_location(unit.get('text'), refs, asset_names, place)
                if ref:
                    locations[paragraph] = ref
    if locations or times:
        payload[EVIDENCE_KEY] = {'locations': locations, 'times': times}
        if recorded:=recorded_locations(payload,locations):
            payload[EVIDENCE_KEY]['recorded_locations']=recorded
        request['system'] = system + _INSTRUCTION
        if times:
            request['scene_time_prefix_contract'] = TIME_PREFIX_CONTRACT


def _time_by_paragraph(evidence, source_units):
    order = [unit.get('paragraph_id') for unit in source_units]
    indexes = {ref: index for index, ref in enumerate(order)}
    timings = {}
    for row in evidence.get('times', ()):
        start, end = indexes.get(row.get('from_ref')), indexes.get(row.get('through_ref'))
        if start is not None and end is not None and row.get('time') in ('day', 'night'):
            timings.update(dict.fromkeys(order[start:end + 1], row['time']))
    # Older receipts may carry a stale heading range across an explicit
    # change. Honor the original marker through the next transition.
    override = None
    for unit in source_units:
        text = unit.get('text') or ''
        kind = unit.get('kind')
        if kind == 'scene':
            override = None
        elif kind in ('action', 'narration', 'unknown'):
            if explicit := _action_time(text):
                override = explicit
            elif _SOURCE_TWILIGHT.search(text):
                override = 'twilight'
            elif continuation_ref(text) or _ACTION_TRANSITION.match(text) or _MONTAGE.search(text) or _SINGLE_FLASHBACK.fullmatch(text):
                override = None
        paragraph = unit.get('paragraph_id')
        if override == 'twilight':
            timings.pop(paragraph, None)
        elif override:
            timings[paragraph] = override
    return timings


def inherit_scene_time(obj, request):
    """Compile a uniquely issued scene clock without rewriting shot lighting."""
    if (request.get('scene_reference_contract') != CONTRACT
            or request.get('scene_time_prefix_contract') != TIME_PREFIX_CONTRACT):
        return []
    payload = request['payload']
    units = payload.get('source_units') or []
    timings = _time_by_paragraph(payload.get(EVIDENCE_KEY) or {}, units)
    visual = {u.get('paragraph_id'): u.get('text') or '' for u in units
              if not u.get('analysis_only') and u.get('kind') not in ('episode', 'blank')}
    changes = []
    for si, item in enumerate(obj.get('segments', [])):
        for hi, shot in enumerate(item.get('segment', item).get('shots') or []):
            anchors = set(shot.get('source_paragraph_ids') or []) & visual.keys()
            times = {timings.get(ref) for ref in anchors}
            direction = shot.get('director_plan') or ''
            if (times not in ({'day'}, {'night'}) or not direction
                    or shot_time(direction) or _DAY_NIGHT_TRANSITION.search(direction)
                    or _SHOT_SUNSET.match(direction)
                    or any(_SOURCE_TWILIGHT.search(visual[ref])
                           or _DAY_NIGHT_TRANSITION.search(visual[ref]) for ref in anchors)):
                continue
            time, = times
            shot['director_plan'] = ('白天，' if time == 'day' else '夜晚，') + direction
            changes.append({'segment_index': si, 'shot_index': hi, 'time': time,
                            'source_paragraph_ids': sorted(anchors)})
    return changes


def _screen_trigger_location(anchors, locations, refs, shot, source_by_id):
    # A trigger and the recorded action can share exactly one paragraph,
    # but cannot share the recording's location as their physical shot.
    direction=shot.get('director_plan') or ''
    if not _STAGE_PLAYBACK.search(direction) or _SCREEN_INTERIOR.search(direction):
        return None
    found=set()
    for anchor in anchors:
        child=locations.get(anchor)
        text=source_by_id.get(anchor,'')
        trigger=_PLAYBACK_TRIGGER.search(text)
        spaces={place for place, paragraphs in refs.items() if anchor in paragraphs}
        if not trigger or not _SCREEN_MEDIA.search(text,trigger.end()) or len(spaces)!=2 or child not in spaces:
            return None
        found.update(spaces-{child})
    return next(iter(found)) if len(found)==1 else None

def check(obj, request):
    contract = request.get('scene_reference_contract')
    if contract not in (LEGACY_CONTRACT, CONTRACT):
        return
    payload=request.get('payload') or {};roster=payload.get('source_scene_roster')
    if not isinstance(roster,list) or not roster:raise ValueError('缺少已签发的场景引用目录。')
    refs={}
    for row in roster:
        if not isinstance(row,dict):continue
        ref=row.get('scene_ref');locations=row.get('location_asset_ids');paragraphs=row.get('source_paragraph_ids')
        if isinstance(ref,str) and isinstance(locations,list) and ref in locations and isinstance(paragraphs,list):
            refs.setdefault(ref,set()).update(p for p in paragraphs if isinstance(p,str))
    units=payload.get('source_units') or []
    visual={u.get('paragraph_id') for u in units if isinstance(u,dict) and not u.get('analysis_only')
            and u.get('kind') not in ('episode','blank') and isinstance(u.get('paragraph_id'),str)}
    evidence = (payload.get(EVIDENCE_KEY) or {}) if contract == CONTRACT else {}
    locations = evidence.get('locations', {})
    recorded = recorded_locations(payload,locations)
    timings = _time_by_paragraph(evidence, units)
    action_anchors = {u.get('paragraph_id') for u in units if u.get('kind') == 'action'}
    source_by_id = {u.get('paragraph_id'): u.get('text') or '' for u in units if isinstance(u, dict)}
    for index,item in enumerate(obj.get('segments',[]),1):
        segment=item.get('segment',item)
        for shot_index,shot in enumerate(segment.get('shots',[]),1):
            ref=shot.get('scene_ref');anchors=set(shot.get('source_paragraph_ids') or []) & visual
            if ref not in refs:
                raise ValueError(f'第{index}段第{shot_index}镜场景引用未关联已签发LOCATION：{ref}。')
            if anchors and not anchors.intersection(refs[ref]):
                raise ValueError(f'第{index}段第{shot_index}镜场景引用{ref}与该镜来源段落所属场次不一致。')
            current_action = anchors & action_anchors
            exact_refs = {locations[a] for a in (current_action or anchors) if a in locations}
            if len(exact_refs) == 1:
                exact_anchors = {a for a in (current_action or anchors) if a in locations}
                expected = (_screen_trigger_location(exact_anchors,locations,refs,shot,source_by_id)
                            or next(iter(exact_refs)))
                if recorded and len(exact_anchors)==1 and current_action==exact_anchors:
                    anchor=next(iter(exact_anchors))
                    child=recorded.get(anchor)
                    if child and anchor in refs.get(child,()) and _recording_view(payload,anchor,child,shot):
                        expected=child
                if ref != expected:
                    raise ValueError(f'第{index}段第{shot_index}镜场景引用{ref}与原稿明确位置{expected}不一致。')
            direction=shot.get('director_plan') or ''
            if shot_time(direction)=='day' and not _SHOT_SUNSET.match(direction) and any(
                    _SOURCE_TWILIGHT.search(source_by_id.get(a,'')) for a in current_action):
                raise ValueError(f'第{index}段第{shot_index}镜把原稿明确的暮色过渡写成白天。')
            expected_times = {timings.get(a) for a in anchors}
            if len(expected_times) == 1 and None not in expected_times:
                source_transitions = [_DAY_NIGHT_TRANSITION.search(source_by_id.get(a, '')) for a in anchors]
                shot_transition = _DAY_NIGHT_TRANSITION.search(direction)
                if shot_transition and any(m and (m.group(0).startswith('夜') == shot_transition.group(0).startswith('夜')) for m in source_transitions):
                    continue
                explicit = _TIME_SHOT.match(direction) or _TIME_SHOT_ENGLISH.match(direction)
                if not explicit and request.get('scene_time_prefix_contract') == TIME_PREFIX_CONTRACT:
                    expected = '白天' if 'day' in expected_times else '夜晚'
                    raise ValueError(f'第{index}段第{shot_index}镜缺少原稿明确的{expected}日夜前缀，请在director_plan起首保留。')
                if explicit and _time(explicit[1]) not in expected_times:
                    expected = '白天' if 'day' in expected_times else '夜晚'
                    raise ValueError(f'第{index}段第{shot_index}镜日夜与原稿明确的{expected}不一致。')
