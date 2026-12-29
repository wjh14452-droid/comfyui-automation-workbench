"""Verify frozen source labels and preserved visual requirements in catalog patches."""

import re
import unicodedata

from .missing_look import _evidence, _name_key, _source_blocks, definition


CHARACTER_ALIAS_RULE = ('每个人物的CHARACTER.definition.source_name只写一个真实原稿称谓；'
    '同一人物的其他原稿对白标签分别写进definition.aliases字符串数组。不要在source_name用分号拼接，'
    '也不要从对白正文提取别人名字当别名。同称谓仍按各段对白的出处区分，不自动合并不同人物。')


def restore_grounded_character_aliases(candidate, sources):
    """Interpret the model's explicit legacy label list only at its own cited turns."""
    import copy

    blocks = None
    rows = []
    audit = []
    for asset in candidate.get('new_assets', ()):
        rows.append(asset)
        if asset.get('asset_type') != 'CHARACTER':
            continue
        details = definition(asset)
        packed = details.get('source_name')
        if not isinstance(packed, str) or not re.search('[；;]', packed):
            continue
        variants = [part.strip() for part in re.split('[；;]', packed)]
        if len(variants)>8 or any(not v or len(v)>64 or re.search(r'[，,。！？!?：:\r\n]', v) for v in variants):
            continue
        if blocks is None:
            blocks = _source_blocks(sources)
        anchored = set()
        for ref in _evidence(asset, blocks):
            eid,pid = ref.split(':', 1)
            block = blocks[eid][pid]
            if block.get('kind')=='dialogue' and not (block.get('uncertain') or block.get('analysis_only')):
                anchored.add(_name_key(block.get('speaker')))
        supported = [name for name in variants if _name_key(name) in anchored]
        if not supported:
            continue
        aliases = details.get('aliases')
        if aliases is not None and not isinstance(aliases, list):
            continue
        # Keep the original wording in the receipt; only anchored forms are installed.
        output=copy.deepcopy(asset)
        output['definition']={**details,
            'source_name':supported[0],
            'aliases':list(dict.fromkeys([*(aliases or []), *supported]))}
        rows[-1]=output
        audit.append({'code':'grounded_character_alias_field_recovered',
                      'asset_id':asset['asset_id'],'aliases':supported})
    return ({**candidate,'new_assets':rows},audit) if audit else (candidate,[])


LOCATION_SCOPE_REFS = 'source_evidence_ids'
LOCATION_AUTHORITY_ADDITIVE = 2
LOCATION_ALIAS_FIELD = 'aliases'
LOCATION_ALIAS_RULE = ('同一物理空间的不同原稿称谓写入LOCATION.definition.aliases，'
    '使用字符串数组；不要放入usage_rules或_extra_fields。各称谓必须能用该资产的原稿直接出处定位。')
LOCATION_SCOPE_RULE = ('已有地点的范围增补只返回asset_id和source_evidence_ids。'
    '补缺请求提供location_write_evidence时，编号及对应段落以此为准；未给可复用编号的场标题不得借用另一地点。'
    '只填能证明该地点且在location_write_evidence中获准增补的集号:段落号，后台从编号推导集数并保留旧范围。'
    '同名仅作复用线索，结合原文判断是否为同一物理空间。动作里的走廊尽头、楼梯口等相对位置从属于本场，不凭局部同名跨建筑复用。')


def location_write_evidence(targets):
    """One scoped permission table for prompt, schema and apply."""
    allowed = {}
    for target in targets:
        refs = target.get('source_evidence_ids') or ()
        for aid in target.get('reusable_asset_ids') or ():
            allowed.setdefault(aid, set()).update(refs)
    return {aid: sorted(refs) for aid, refs in sorted(allowed.items()) if refs}


def restore_grounded_location_aliases(candidate, sources):
    """Promote only misplaced aliases already grounded at this same place.

    Historic model replies sometimes store aliases in usage_rules. No name is
    inferred, no evidence is added, and none of the existing designs are edited.
    """
    import copy
    from .catalog_evidence import resolve_reference

    blocks = None
    rows = []
    audit = []
    related_zone = re.compile(r'(?:前|后|旁|边|上|下|左侧|右侧|一侧|(?:led)?大屏(?:前|旁|边))$', re.I)
    mode = re.compile(r'[（(](内|外|内/外|外/内)[）)]$')
    for asset in candidate.get('new_assets', ()):
        rows.append(asset)
        if asset.get('asset_type') != 'LOCATION':
            continue
        details = definition(asset)
        usage = details.get('usage_rules')
        nested = usage.get(LOCATION_ALIAS_FIELD) if isinstance(usage, dict) else None
        canonical = details.get(LOCATION_ALIAS_FIELD)
        if (not isinstance(nested, list) or not nested
                or any(not isinstance(x, str) or not x.strip() for x in nested)
                or canonical not in (None, [], nested)):
            continue
        if canonical != nested:
            if blocks is None:
                blocks = _source_blocks(sources)
            names = {physical_key(details.get('source_name')), physical_key(asset.get('name'))} - {''}
            misplaced = {physical_key(x) for x in nested}
            primary = names - misplaced
            if not primary or not misplaced or '' in misplaced:
                continue
            if not all(any(alias.startswith(name) and related_zone.fullmatch(
                    alias[len(name):].replace('·', '').strip()) for name in primary) for alias in misplaced):
                continue
            evidence = set(asset.get('evidence') or ()) | set(usage.get('evidence_paragraph_ids') or ())
            seen = {}
            for ref in evidence:
                resolved = resolve_reference(ref, blocks)
                if not resolved:
                    continue
                episode, paragraph = resolved.split(':', 1)
                block = blocks[episode][paragraph]
                if block.get('kind') != 'scene':
                    continue
                for label in _heading_places(block,blocks[episode]):
                    kind = mode.search(label)
                    seen.setdefault(physical_key(label), set()).update([kind[1]] if kind else [])
            if not primary.intersection(seen) or not misplaced.issubset(seen):
                continue
            modes = set().union(*(seen[key] for key in (primary | misplaced) & seen.keys()))
            if len(modes) > 1:
                continue
        output = copy.deepcopy(asset)
        output['definition'][LOCATION_ALIAS_FIELD] = list(nested)
        output['definition']['usage_rules'].pop(LOCATION_ALIAS_FIELD, None)
        rows[-1] = output
        audit.append({'code': 'grounded_location_alias_field_recovered', 'asset_id': asset['asset_id'],
                      'aliases': list(nested)})
    return ({**candidate, 'new_assets': rows}, audit) if audit else (candidate, [])



def location_scope_update(row, *, allowed_refs=None):
    from .catalog_evidence import is_reference
    aid, refs = row.get('asset_id'), row.get(LOCATION_SCOPE_REFS)
    if (set(row) != {'asset_id', LOCATION_SCOPE_REFS} or not isinstance(aid, str) or not aid
            or not isinstance(refs, list) or not refs
            or any(not isinstance(ref, str) or not is_reference(ref) for ref in refs)
            or (allowed_refs is not None and set(refs)-allowed_refs)):
        raise ValueError('地点范围增补须使用已提供的资产编号及本批冻结原文证据。')
    return {'asset_id': aid, 'evidence_paragraph_ids': list(dict.fromkeys(refs)),
            'episode_ids': list(dict.fromkeys(ref.split(':', 1)[0] for ref in refs))}


def saved_location_scope_update(row, targets, issued_asset, audit):
    """Recover a legacy update only when its usable evidence proves the selected ID."""
    aid = row['asset_id']
    allowed = {ref for target in targets if aid in target['reusable_asset_ids']
               for ref in target['source_evidence_ids']}
    if not allowed:
        return row
    historical = set((issued_asset or {}).get('evidence') or ())
    paragraphs = row.get('evidence_paragraph_ids') or []
    if not isinstance(paragraphs, list) or not all(isinstance(ref, str) for ref in paragraphs):
        return row
    from .catalog_evidence import is_reference
    evidence = row.get('evidence') or []
    if not isinstance(evidence, list) or not all(isinstance(ref, str) for ref in evidence):
        return row
    refs = [*paragraphs, *(ref for ref in evidence if is_reference(ref))]
    usable = list(dict.fromkeys(ref for ref in refs if ref in allowed))
    if not usable or set(refs)-allowed-historical:
        return row
    recovered = location_scope_update({'asset_id': aid, LOCATION_SCOPE_REFS: usable})
    if recovered != row:
        audit.append({'code': 'location_scope_from_saved_evidence', 'asset_id': aid,
                      LOCATION_SCOPE_REFS: usable})
    return recovered


_ALTERED_LOCATION = re.compile(r'灾后|震后|火灾后|坍塌|倒塌|废墟|collapsed|destroyed|ruined', re.I)

_NUMBERED_PLACE = re.compile(
    r'^\s*\d+\s*[-－—]\s*\d+\s*[、.:：]?\s*'
    r'(?:[【\[（(](?:闪回|回忆|梦境|过去|现在)[】\]）)]\s*)?'
    r'(?:白天|晚上|清晨|黄昏|傍晚|黎明前|黎明|凌晨|日|夜|晨|晚)'
    r'\s*[/／|｜\s]\s*(?:内外|外内|内|外)\s*(?:[|｜/／]\s*)?'
    r'(?P<place>[^：:\n]+)$')
# A numbered, scope-last title may name only a recollection or a pre-dawn
# time. Do not infer a time for recollections or treat cast/dialogue as a place.
_SCOPED_PLACE = re.compile(
    r'^\s*\d+\s*[-－—]\s*\d+\s*[、.．:：]?\s*'
    r'(?P<place>[^：:\n。！？【】\[\]]+?)'
    r'(?:\s+黎明前|\s*[（(](?:回忆|闪回|梦境|过去|现在)[）)])\s+'
    r'(?P<scope>内/外|外/内|内|外)$')
_SPEECH_HEADING = re.compile(r'^\s*(?P<label>[^：:\n]+)[：:]\s*\S')
_NONVISUAL_LABEL = re.compile(
    r'[（(][^）)]*(?:画外|旁白|内心|心声|电话|\b(?:O\.?S|V\.?O|off.screen|voice.over)\b)[^）)]*[）)]',
    re.IGNORECASE)
_DASH = re.compile(r'[‐‑‒–—―−]')
_SPACE = re.compile(r'\s+')
_PLACE_MODE = re.compile(r'\((?:内|外|内/外|外/内|中性参考)\)$')
# Strip a standalone narrative marker only when reading a scene/asset
# label. Keep the original title, geography, physical state and scope intact.
_FLASHBACK = re.compile(
    r'[（(]\s*(?:短?闪回|回忆(?:画面)?|flashback)\s*[）)](?=$|\s|[（(内外日夜/／|｜])'
    r'|(?<=[内外])\s*[（(][一二两三四五六七八九十百\d]+(?:年|个月|天|日)前[）)]\s*$', re.I)


def without_flashback_marker(text):
    return _FLASHBACK.sub('', text)


_PLACE_TIME = re.compile(r'[（(](?:日景|夜景|白天|夜晚|day|night)[）)]$', re.I)
_PLACE_ZONE = re.compile(r'[·・/](?:长桌区|餐桌区|座位区|窗边|窗前|桌边|床边|讲台旁|吧台旁)$')
_LABEL_SEPARATOR = re.compile(r'[、,，;；]')


def _place_key(value):
    if not isinstance(value,str):
        return ''
    value=_DASH.sub('-',unicodedata.normalize('NFKC',value).casefold())
    value=_PLACE_MODE.sub('',value.strip())
    return _SPACE.sub('',value).strip('·-。')


def physical_key(label):
    """Normalize only equivalent labels and camera zones within the same place."""
    key=_place_key(without_flashback_marker(label) if isinstance(label,str) else label).replace('・','·')
    return _PLACE_ZONE.sub('',_PLACE_TIME.sub('',key))


def _location_names(asset):
    details=definition(asset)
    aliases=details.get('aliases')
    parts=set()
    for value in [asset.get('name'), details.get('source_name'), details.get('location_name'),
                  *(aliases if isinstance(aliases,list) else [])]:
        if not isinstance(value,str):
            continue
        # Historical catalogs can carry several explicit source labels in one field.
        parts.update(_LABEL_SEPARATOR.split(value))
    return {physical_key(part) for part in parts}-{''}


def qualified_place_alias(heading, labels):
    """A shortened title may match the end of a qualified catalog label."""
    return len(heading)>=3 and '·' not in heading and any(
        name!=heading and name.endswith(heading) for name in labels)


def place_mode(value):
    if not isinstance(value,str):
        return None
    value=unicodedata.normalize('NFKC',value).strip()
    m=re.search(r'\(\s*(内|外|内/外|外/内)\s*\)$',value)
    if m:return m[1]
    m=re.match(r'^(INT|EXT)\.\s',value,re.I)
    return ('内' if m[1].upper()=='INT' else '外') if m else None


def location_modes(asset):
    fields=definition(asset)
    verified=fields.get('source_space_mode')
    if isinstance(verified,str) and verified in {'内','外'}:return {verified}
    return {mode for label in (asset.get('name'),fields.get('source_name'),fields.get('location_name'))
            if (mode:=place_mode(label)) in {'内','外'}}


def location_source_modes(asset, blocks):
    return location_modes(asset) or _witness_location_modes(asset,blocks)


def _witness_location_modes(asset,blocks):
    names=_location_names(asset)
    primary={physical_key(definition(asset).get('source_name')),physical_key(asset.get('name'))}-{''}
    result=set()
    for ref in _evidence(asset,blocks):
        eid,pid=ref.split(':',1)
        row=blocks[eid][pid]
        if row.get('kind')!='scene' or row.get('analysis_only') or row.get('uncertain'):continue
        labels=_heading_places(row,blocks[eid])
        if len(labels)!=1:continue
        label=labels[0]; key=physical_key(label)
        if key in (primary or names) and (mode:=place_mode(label)) in {'内','外'}:result.add(mode)
    return result


def record_location_source_modes(catalog,blocks,new_ids):
    for asset in catalog:
        if asset['asset_id'] not in new_ids or asset.get('asset_type')!='LOCATION':continue
        fields=definition(asset)
        fields.pop('source_space_mode',None)
        modes=_witness_location_modes(asset,blocks)
        declared=location_modes({**asset,'definition':fields})
        if len(modes)==1 and (not declared or declared==modes):
            fields['source_space_mode']=next(iter(modes))
        asset['definition']=fields


def mode_permits(modes,label):
    mode=place_mode(label)
    return not modes or mode not in {'内','外'} or mode in modes


def eligible_location_ids(choices, modes, label):
    return {aid for aid in choices if mode_permits(modes.get(aid,()),label)}


def location_index(catalog, blocks):
    """Resolve headings without treating a later range update as original location evidence."""
    from collections import defaultdict
    from .catalog_evidence import resolve_reference
    names=defaultdict(set)
    evidence=defaultdict(set)
    direct_evidence=defaultdict(set)
    relative=defaultdict(set)
    for asset in catalog:
        if asset.get('asset_type')!='LOCATION':
            continue
        aid=asset['asset_id']
        own_names=_location_names(asset)
        modes=location_source_modes(asset,blocks)
        for label in own_names:
            names[label].add(aid)
        original={resolve_reference(ref,blocks) for ref in asset.get('evidence') or ()
                  if isinstance(ref,str)}
        anchors=[]
        for ref in _evidence(asset,blocks):
            eid,pid=ref.split(':',1)
            row=blocks[eid][pid]
            if row.get('kind')!='scene' or row.get('uncertain') or row.get('analysis_only'):
                continue
            labels=_heading_places(row,blocks[eid])
            if len(labels)==1 and mode_permits(modes,labels[0]) and (key:=physical_key(labels[0])):
                anchors.append((eid,pid,key))
        # A short alias may acquire the precise qualified name only from a source
        # heading this asset explicitly cited. Never strip a source's geography globally.
        for _,_,key in anchors:
            if re.split(r'[·・]',key)[-1] in own_names:
                relative[key].add(aid)
        original_keys={key for eid,pid,key in anchors if eid+':'+pid in original}
        description=_place_key(definition(asset).get('description') or asset.get('description'))
        for eid,pid,key in anchors:
            region,separator,leaf=key.partition('·')
            same_area=separator and leaf in description and any(name.startswith(region+'·') for name in own_names)
            # A cited heading for a visibly different location state cannot turn
            # an unaffected space into that state through the fallback alone.
            if _ALTERED_LOCATION.search(key) and not any(_ALTERED_LOCATION.search(name) for name in own_names):
                continue
            if (key in own_names or aid in relative[key] or same_area
                    or qualified_place_alias(key,own_names)
                    or (eid+':'+pid in original and len(original_keys)==1)):
                evidence[eid,pid,key].add(aid)
                if eid+':'+pid in original:
                    direct_evidence[eid,pid,key].add(aid)
    bound={}
    for ref,owners in evidence.items():
        key=ref[2]
        declared=names.get(key) or relative.get(key)
        eligible=owners & declared if declared else owners
        # A generic alias can be shared by multiple places. An accepted
        # range extension cannot override an exact original heading citation.
        if len(eligible)>1:
            direct=eligible & direct_evidence[ref]
            if len(direct)==1:
                eligible=direct
        if len(eligible)==1:
            bound[ref]=next(iter(eligible))
    for label,owners in relative.items():
        if label not in names:
            names[label]=owners
    # A later batch may add an alias that makes an old heading ambiguous.
    # Use only original, in-scene visual evidence for an exact matching name.
    # A range extension, dialogue mention or another scene is insufficient.
    ambiguous={label for label,owners in names.items() if len(owners)>1}
    if ambiguous:
        scenes=source_scene_index(blocks)
        witnessed=defaultdict(set)
        for asset in catalog:
            aid=asset.get('asset_id')
            if asset.get('asset_type')!='LOCATION' or not _location_names(asset)&ambiguous:
                continue
            modes=location_source_modes(asset,blocks)
            for ref in asset.get('evidence') or ():
                canonical=resolve_reference(ref,blocks) if isinstance(ref,str) else None
                if not canonical:continue
                eid,pid=canonical.split(':',1)
                rows=blocks[eid]
                row=rows[pid]
                hid=scenes[canonical][1]
                if not hid or row.get('kind')!='action' or row.get('analysis_only') or row.get('uncertain'):continue
                places=_heading_places(rows[hid],rows)
                if len(places)!=1 or not mode_permits(modes,places[0]):continue
                key=physical_key(places[0])
                if key in ambiguous and aid in names[key] and (eid,hid,key) not in evidence:
                    witnessed[eid,hid,key].add(aid)
        for ref,owners in witnessed.items():
            if len(owners)==1:bound[ref]=next(iter(owners))
    return names,bound


def _person_names(asset):
    details=definition(asset)
    aliases=details.get('aliases')
    return {_name_key(name) for name in [asset.get('name'),details.get('source_name'),
            *(aliases if isinstance(aliases,list) else [])]}-{''}


_CONTEXTUAL_ROLE = re.compile(
    r'(?:保安|门卫|卫兵|警察|警员|民警|辅警|特警|侍卫|护卫|医生|护士|医护人员|主持人|助理|秘书|司机|'
    r'店员|服务员|服务生|工作人员|核查人员|审查人员|调查员|检验员|财务|会计|供应商|采购员|'
    r'老板|店长|管家|伙计|家丁|丫鬟|村民|岛民|渔民|游客|观众|路人|记者|群众|农户|乡亲|食客|'
    r'guard|security guard|police officer|officer|doctor|nurse|driver|assistant|waiter|clerk|staff)'
    r'(?:[甲乙丙丁戊己庚辛壬癸一二三四五六七八九\d]+|\s+[a-d])?', re.I)


def contextual_role(label):
    return bool(_CONTEXTUAL_ROLE.fullmatch(_name_key(label)))


def source_scene_index(blocks):
    """Index each frozen source row by episode and opening scene paragraph."""
    scenes={}
    for episode,rows in blocks.items():
        scene=None
        for pid,row in rows.items():
            if row.get('kind')=='scene':scene=pid
            scenes[episode+':'+pid]=(episode,scene)
    return scenes


def person_anchor(row, names):
    """Use only a typed speaker, cast label or an action starting with this identity."""
    if row.get('analysis_only') or row.get('uncertain'):
        return False
    if row.get('kind') == 'dialogue':
        return _name_key(row.get('speaker')) in names
    text = str(row.get('text') or '').strip()
    if row.get('kind') == 'action':
        text = text.lstrip('▲△◆ ').casefold()
        starts = [sentence.lstrip() for sentence in re.split(r'[。！？；;.!?]',text)]
        return any(len(name)>=2 and any(re.match(re.escape(name)+r'(?![甲乙丙丁戊己庚辛壬癸\d])',part)
                                       for part in starts) for name in names)
    if row.get('kind') == 'context':
        cast = re.match(r'^(?:人物(?:名单|表)?|出场人物|cast|characters)\s*[:：]\s*(.*)', text, re.I)
        return bool(cast and names.intersection(_name_key(item) for item in re.split(r'[,，、;；]',cast[1])))
    return False


def _heading_places(block, episode_rows=()):
    """Resolve a slash joining places already established by this episode.

    Require a separate same-mode heading for every place. Recover a shared
    prefix only at a word/zone boundary and only from one unambiguous title.
    Unresolved headings remain intact, including mixed interior/exterior modes.
    """
    literal=_literal_places(block)
    if (len(literal)!=1 or not episode_rows or block.get('kind')!='scene'
            or block.get('uncertain') or block.get('analysis_only')):
        return literal
    title=literal[0]
    if '/' not in title and '／' not in title:
        return literal
    mode=place_mode(title)
    if mode not in ('内','外'):
        return literal
    def body(label):
        return _PLACE_MODE.sub('',unicodedata.normalize('NFKC',label).strip()).strip()
    parts=[p.strip() for p in body(title).split('/')]
    if len(parts)<2 or not all(parts) or any(place_mode(p) for p in parts):
        return literal
    known={}
    rows=episode_rows.values() if isinstance(episode_rows,dict) else episode_rows
    for row in rows:
        if row is block or (block.get('id') and row.get('id')==block['id']):
            break
        if row.get('kind')!='scene' or row.get('uncertain') or row.get('analysis_only'):
            continue
        labels=_literal_places(row)
        if len(labels)!=1 or place_mode(labels[0])!=mode:
            continue
        name=body(labels[0])
        if name and '/' not in name:
            known.setdefault(_place_key(name),labels[0])
    resolved=[]
    for part in parts:
        key=_place_key(part)
        exact=known.get(key)
        if not exact and resolved and len(key)>=2:
            # A / B may abbreviate the common area in the second title.
            suffix=re.compile(r'^(.*?[\s·・—-])'+re.escape(part)+r'$',re.I)
            candidates=[label for label in known.values()
                        if (m:=suffix.match(body(label))) and
                        body(resolved[0]).casefold().startswith(m[1].casefold())]
            if len(candidates)==1:
                exact=candidates[0]
        if not exact or exact in resolved:
            return literal
        resolved.append(exact)
    return resolved


def _literal_places(block):
    from scene_titles import numbered_scene_locations

    original=str(block.get('text') or '').strip()
    text=without_flashback_marker(original).strip()
    place=block.get('location') or block.get('scene')
    if isinstance(place,str) and place.strip():
        place=without_flashback_marker(place).strip()
        if place_mode(place):
            return [place]
        parsed=numbered_scene_locations(text,include_time_first=True)
        if not parsed and (scoped:=_SCOPED_PLACE.fullmatch(original)):
            parsed=[scoped['place'].strip()+'（'+scoped['scope']+'）']
        if len(parsed)==1 and physical_key(parsed[0])==physical_key(place):
            return parsed
        return [place] if place else []
    parsed=numbered_scene_locations(text,include_time_first=True)
    if parsed:
        return list(dict.fromkeys(parsed))
    # A heading such as “书房（回忆） 内” has no day/night word.
    match=_SCOPED_PLACE.fullmatch(original)
    if match and match['place'].strip():
        return [match['place'].strip()+'（'+match['scope']+'）']
    match=_NUMBERED_PLACE.fullmatch(text)
    return [match['place'].strip()] if match else []


def _location_targets(catalog, blocks, refs, *, room_review=False):
    names,bound=location_index(catalog,blocks)
    labels={asset['asset_id']:_location_names(asset) for asset in catalog if asset.get('asset_type')=='LOCATION'}
    modes={a['asset_id']:location_source_modes(a,blocks) for a in catalog if a.get('asset_type')=='LOCATION'}
    batch_floors=() if not room_review else tuple({
        level for rows in blocks.values() for block in rows.values()
        if block.get('kind')=='scene' and not (block.get('uncertain') or block.get('analysis_only'))
        for title in _heading_places(block,rows) if (level:=_floor_room(physical_key(title)))})
    targets={}
    for ref in refs:
        episode,pid=ref.split(':',1)
        block=blocks.get(episode,{}).get(pid,{})
        for label in _heading_places(block,blocks.get(episode)):
            name=physical_key(label)
            if not name:
                continue
            owner=bound.get((episode,pid,name))
            choices={owner} if owner else eligible_location_ids(names.get(name,()),modes,label)
            if not choices:
                choices=eligible_location_ids({aid for aid, aliases in labels.items()
                                               if qualified_place_alias(name,aliases)},modes,label)
            review=set()
            if not choices and room_review:
                review={aid for aid,aliases in labels.items() if modes.get(aid)=={'内'}
                        and same_room_review(name,aliases,label,batch_floors=batch_floors)}
                choices=review
            choices=tuple(sorted(choices))
            key=(episode,name,place_mode(label),choices)
            target=targets.setdefault(key,{'episode_id':episode,'place':label,
                'source_evidence_ids':[], 'reusable_asset_ids':list(choices),
                **({'room_review_asset_ids':sorted(review)} if review else {})})
            if ref not in target['source_evidence_ids']:target['source_evidence_ids'].append(ref)
    return list(targets.values())


_ROOM_FLOOR = re.compile(
    r'^(?P<building>.+?)[·・]?(?:第)?(?P<level>[一二两三四五六七八九十0-9]+)(?:楼|层)'
    r'(?P<room>客厅|起居室|会议室|餐厅|大厅|玄关|书房|休息室)$')
_WALL_ZONE = re.compile(r'^(?P<room>.+(?:玄关|客厅|走廊|大厅|房间|餐厅|卧室))(?:墙边|墙旁|墙角)$')


def _floor_room(name):
    match=_ROOM_FLOOR.fullmatch(name)
    if not match:return None
    building=match['building'].rstrip('·・')
    level=match['level'].translate(str.maketrans('一二两三四五六七八九','1223456789'))
    return building,match['room'],level


def _named_corridor_review(name,names):
    # Retain the complete building, wing and floor. A bare "hallway" or
    # the same room type in another building is not a location identity.
    for suffix,alternate in (('hallway','corridor'),('corridor','hallway')):
        prefix=name.removesuffix(suffix)
        if prefix!=name and len(prefix)>=3 and prefix not in {'the','main','side','back','long'}:
            return prefix+alternate in names
    return False


def same_room_review(name, names, heading, *, batch_floors=()):
    """Propose only structural refinements to a named indoor room, never choose one."""
    if place_mode(heading)!='内':return False
    if _named_corridor_review(name,names):return True
    level=_floor_room(name)
    if level:
        building,room,_=level
        if len(building)<2 or not {building+room,building+'·'+room}.intersection(names):
            return False
        # If multiple floors are asserted, the unfloored ID is only a clue.
        qualified=[x for q in names if (x:=_floor_room(q)) and x[:2]==level[:2]]
        return not any(x!=level for x in [*qualified,*batch_floors] if x[:2]==level[:2])
    match=_WALL_ZONE.fullmatch(name)
    return bool(match and match['room'] in names)


def preserve_approved_room_aliases(catalog,prior,updates,sources):
    """A model choice accepted by the issued scope anchors an actual source alias."""
    if not updates:return []
    by_id={a['asset_id']:a for a in catalog}
    rows={a['asset_id']:a for a in prior if a['asset_type']=='LOCATION'}
    blocks=_source_blocks(sources)
    exact_refs={}
    scenes=source_scene_index(blocks)
    # An explicitly delivered independent set (for instance a damaged
    # variant) takes precedence over inferring a name via the action text.
    reserved={ref for asset in catalog if asset.get('asset_type')=='LOCATION' and asset['asset_id'] not in rows
              for ref in _evidence(asset,blocks)}
    for row in updates:
        aid=row['asset_id']
        if aid not in rows:continue
        for ref in [*(row.get('evidence_paragraph_ids') or []),*(row.get('evidence') or [])]:
            if not isinstance(ref,str) or ':' not in ref:continue
            ep,pid=ref.split(':',1)
            block=blocks.get(ep,{}).get(pid,{})
            if block.get('kind') in ('action','narration'):
                scene=scenes.get(ref)
                if not scene or block.get('uncertain') or block.get('analysis_only'):continue
                heading=blocks[ep].get(scene[1],{})
                places=_heading_places(heading,blocks[ep])
                if len(places)!=1 or heading.get('uncertain') or heading.get('analysis_only'):continue
                aliases=_location_names(rows[aid])
                if not _named_corridor_review(physical_key(places[0]),aliases):continue
                text=physical_key(block.get('text'))
                if not any(len(alias)>=3 and alias in text for alias in aliases):continue
                ref=ep+':'+scene[1]
            if ref not in reserved:
                exact_refs.setdefault(ref,set()).add(aid)
    targets=_location_targets(list(rows.values()),blocks,sorted(exact_refs),room_review=True)
    audit=[]
    for item in targets:
        allowed=set(item.get('room_review_asset_ids',()))
        if not allowed:continue
        for ref in item['source_evidence_ids']:
            owners=exact_refs[ref]
            if len(owners)!=1:continue
            aid=next(iter(owners))
            if aid not in allowed:continue
            asset=by_id[aid]
            fields=definition(asset)
            alias=physical_key(item['place'])
            if alias not in _location_names(asset):
                fields['aliases']=list(dict.fromkeys([*(fields.get('aliases') or []),alias]))
                asset['definition']=fields
                audit.append({'code':'room_alias_from_approved_location','asset_id':aid,
                              'source_ref':ref,'alias':alias})
    return audit


def location_scope_targets(catalog, sources, *, room_review=True):
    blocks = _source_blocks(sources)
    refs = [episode+':'+pid for episode, rows in blocks.items() for pid, row in rows.items()
            if row.get('kind') == 'scene' and not (row.get('analysis_only') or row.get('uncertain'))]
    return _location_targets(catalog, blocks, refs,room_review=room_review)


def shared_heading_targets(catalog,blocks):
    # Use the same per-place references as the catalog. One paragraph may
    # establish two locations, never two alternative names for a third one.
    refs=[eid+':'+pid for eid,rows in blocks.items() for pid,row in rows.items()
          if row.get('kind')=='scene' and not (row.get('uncertain') or row.get('analysis_only'))
          and re.search(r'[/／]',str(row.get('text') or row.get('location') or row.get('scene') or ''))
          and len(_heading_places(row,rows))>1]
    if not refs:
        return {}
    shared={}
    for target in _location_targets(catalog,blocks,refs):
        for ref in target['source_evidence_ids']:
            shared.setdefault(ref,[]).append({'place':target['place'],
                                               'location_refs':target['reusable_asset_ids']})
    return shared


# Relative labels describe the current set. A unique string match elsewhere
# in the series is not an identity for a hallway, landing or doorway.
_RELATIVE_POSITION = re.compile(
    r'(?:走廊|长廊|过道|通道|楼道|廊道|楼梯)(?:的)?(?:尽头|末端|拐角|转角|入口|出口|口|间|旁|边)'
    r'|(?:大门|房门|窗户|电梯|楼梯间)(?:口|前|边|旁|外|内)'
    r'|(?:the)?(?:far)?(?:end|corner|entrance|exit)of(?:the)?(?:hallway|corridor|passage|stairs)'
    r'|(?:the)?(?:hallway|corridor|passage|staircase)(?:end|corner|entrance|exit|landing)')


def _position_only(names,text,headings):
    matches={name for name in names if len(name)>=3 and name in text}
    return (bool(matches) and all(_RELATIVE_POSITION.fullmatch(name) for name in matches)
            and not names.intersection(headings))


def grounded_location_scopes(catalog,blocks):
    """Remove only ungrounded range extensions. Keep original design evidence immutable."""
    scenes=None
    audit=[]
    result=list(catalog)
    for i,row in enumerate(catalog):
        if row.get('asset_type')!='LOCATION':continue
        names=_location_names(row)
        if not any(_RELATIVE_POSITION.fullmatch(name) for name in names):continue
        fields=definition(row)
        usage=fields.get('usage_rules') or {}
        refs=usage.get('evidence_paragraph_ids') if isinstance(usage,dict) else None
        if not isinstance(refs,list) or not refs:continue
        original=set(ref for ref in row.get('evidence') or [] if isinstance(ref,str))
        rejected=set()
        for ref in refs:
            if not isinstance(ref,str) or ref in original or ':' not in ref:continue
            eid,pid=ref.split(':',1)
            rows=blocks.get(eid,{})
            action=rows.get(pid,{})
            if action.get('kind') not in ('action','narration'):continue
            if scenes is None:scenes=source_scene_index(blocks)
            header=rows.get(scenes[ref][1],{})
            headings={physical_key(x) for x in _heading_places(header,rows)}
            if headings and _position_only(names,physical_key(action.get('text')),headings):
                rejected.add(ref)
        if not rejected:continue
        kept=[ref for ref in refs if ref not in rejected]
        other_proof={ref.split(':',1)[0] for ref in [*original,*kept] if isinstance(ref,str)}
        removed={ref.split(':',1)[0] for ref in rejected}-other_proof
        revised={**usage,'evidence_paragraph_ids':kept}
        if removed and isinstance(usage.get('episode_ids'),list):
            revised['episode_ids']=[ep for ep in usage['episode_ids'] if ep not in removed]
        result[i]={**row,'definition':{**fields,'usage_rules':revised}}
        audit.append({'code':'relative_location_scope_removed','asset_id':row['asset_id'],
                      'source_evidence_ids':sorted(rejected)})
    return result,audit


def initial_location_authority(catalog,sources,targets,*,excluded=None,new_associations_only=False):
    """Exact prior IDs per heading and directly grounded action, not by episode alone."""
    from collections import defaultdict
    base=location_write_evidence(targets)
    authority=defaultdict(set,{aid:set(refs) for aid,refs in base.items()})
    blocks=_source_blocks(sources)
    explicit=defaultdict(set)
    labels=defaultdict(set)
    own={}
    saved={}
    catalog,_=grounded_location_scopes(catalog,blocks)
    for asset in catalog:
        if asset.get('asset_type')!='LOCATION':continue
        aid=asset['asset_id']
        own[aid]=_location_names(asset)
        known=_evidence(asset,blocks)
        if new_associations_only:
            usage=definition(asset).get('usage_rules') or {}
            episodes=usage.get('episode_ids') if isinstance(usage,dict) else None
            covered=set(episodes) if isinstance(episodes,list) else set()
            saved[aid]={ref for ref in known if ref.split(':',1)[0] in covered}
        for ref in known:
            explicit[ref].add(aid)
        for name in own[aid]:
            if len(name)>=3:labels[name].add(aid)
    for ep,rows in blocks.items():
        headings=set()
        for pid,row in rows.items():
            if row.get('kind')=='scene':
                headings={physical_key(x) for x in _heading_places(row,rows)}
            if row.get('kind') not in ('action','narration') or row.get('analysis_only') or row.get('uncertain'):
                continue
            ref=ep+':'+pid
            text=physical_key(row.get('text'))
            matched={name for name in labels if name in text}
            # Do not assign a short generic place inside a more specific name.
            direct={aid for name in matched if not any(name!=other and name in other for other in matched)
                    and len(labels[name])==1 for aid in labels[name]}
            for aid in direct|explicit.get(ref,set()):
                if headings and aid not in explicit.get(ref,()) and _position_only(own[aid],text,headings):
                    if excluded is not None:excluded.setdefault(aid,set()).add(ref)
                    continue
                authority[aid].add(ref)
    if new_associations_only:
        if excluded is not None:
            for aid,refs in excluded.items():refs.difference_update(saved.get(aid,()))
        return {aid:sorted(new) for aid,refs in sorted(authority.items())
                if (new:=refs.difference(saved.get(aid,())))}
    return {aid:sorted(refs) for aid,refs in sorted(authority.items())}


def catalog_reuse_scope(assets, sources, location_targets):
    """Project old designs for lookup and issue only source-relevant writable IDs."""
    blocks=_source_blocks(sources)
    episodes=set(blocks)
    speakers={_name_key(row.get('speaker')) for rows in blocks.values() for row in rows.values()
              if row.get('kind')=='dialogue' and row.get('speaker')}
    text='\n'.join(physical_key(row.get('text')) for rows in blocks.values() for row in rows.values()
                   if row.get('kind') in ('scene','action','context','narration','dialogue'))
    referenced_locations={aid for target in location_targets for aid in target['reusable_asset_ids']}
    by_id={a['asset_id']:a for a in assets}
    relevant=set()
    has_source=any(blocks.values())
    evidence_by_id={}
    for aid,row in by_id.items():
        kind=row.get('asset_type')
        values=definition(row)
        usage=values.get('usage_rules') or {}
        declared=usage.get('episode_ids',[]) if isinstance(usage,dict) else []
        if not has_source or aid in referenced_locations:
            relevant.add(aid)
            continue
        evidence_by_id[aid]=_evidence(row,blocks)
        if evidence_by_id[aid]:
            relevant.add(aid)
        elif isinstance(declared,list) and episodes.intersection(declared):
            relevant.add(aid)
        elif kind=='CHARACTER':
            names=_person_names(row)
            if names.intersection(speakers) or any(name and name in text for name in names):
                relevant.add(aid)
        elif kind=='PROP':
            # All existing props are candidates for source-grounded reuse, including
            # anaphoric actions and dialogue-only naming. Do not decide ownership here.
            relevant.add(aid)
        elif kind=='LOCATION':
            names=_location_names(row)
            if any(len(name)>=2 and name in text for name in names):
                relevant.add(aid)
    relevant.update(aid for aid,row in by_id.items()
                    if row.get('asset_type')=='LOOK' and row.get('parent_asset_id') in relevant)
    identity_fields=('source_name','aliases','form_identity','visual_form','representation','source_character_ref',
                     'role_tier','lead_role','age_form','look_slot','look_kind','location_name','building',
                     'parent_location','continuity_image_required','visual_reference_required','crowd_reference',
                     'group_visual_policy')
    design_fields=('description','face_description','stable_visual_attributes','clothing','wardrobe',
                   'setting_context','environment','start_event','end_event','key_features')
    projected=[]
    for aid,row in by_id.items():
        values=definition(row)
        minimal={k:row[k] for k in ('asset_id','asset_type','name','parent_asset_id','scope','definition_status')
                 if row.get(k) is not None}
        details={k:values[k] for k in identity_fields if values.get(k) is not None}
        if aid not in relevant:
            identity_keys=('source_name','aliases','form_identity','visual_form','representation',
                           'source_character_ref','location_name','building','parent_location')
            details={key: details[key] for key in identity_keys if key in details}
        usage=values.get('usage_rules')
        if aid in relevant and isinstance(usage,dict):
            kept={k:usage[k] for k in ('episode_ids','phases','start_event','end_event') if k in usage}
            if kept:details['usage_rules']=kept
        if aid in relevant:
            details.update({k:values[k] for k in design_fields if k in values})
            from .catalog_system_screen import ENTITY_KIND
            if row.get('asset_type')=='PROP' and values.get('entity_kind')==ENTITY_KIND:
                details['entity_kind']=ENTITY_KIND
            if row.get('description') and not details.get('description'):
                details['description']=row['description']
            evidence=evidence_by_id[aid] if aid in evidence_by_id else _evidence(row,blocks)
            if evidence:minimal['evidence']=evidence
        if details:minimal['definition']=details
        projected.append(minimal)
    return projected,sorted(relevant)


def constrain_catalog_updates(request, candidate, existing, sources):
    """Retain authorized additive updates and record discarded references."""
    if not request.get('catalog_update_scope_contract'):
        return candidate,[]
    allowed=set(request['payload'].get('writable_existing_asset_ids',()))
    location_ids={a['asset_id'] for a in existing if a.get('asset_type')=='LOCATION'}
    scoped_people={a['asset_id']:names for a in existing if a.get('asset_type')=='CHARACTER'
                   and (names:=_person_names(a)) and any(contextual_role(name) for name in names)}
    blocks=_source_blocks(sources)
    targets=request['payload'].get('location_scope_targets',[])
    heading_choices={}
    for item in targets:
        for ref in item['source_evidence_ids']:
            heading_choices.setdefault(ref,set()).update(item['reusable_asset_ids'])
    from .catalog_evidence import resolve_reference
    evidence_fields=('evidence','evidence_paragraph_ids')
    heading_refs={canonical for row in candidate['existing_updates'] if row['asset_id'] in location_ids
                  for key in evidence_fields for ref in row.get(key,())
                  if (canonical := resolve_reference(ref,blocks)) is not None and
                      blocks[canonical.split(':',1)[0]][canonical.split(':',1)[1]].get('kind')=='scene'}
    compatible={}
    for target in _location_targets(existing,blocks,sorted(heading_refs)):
        for ref in target['source_evidence_ids']:
            compatible.setdefault(ref,set()).update(target['reusable_asset_ids'])
    excluded={}
    authority={}
    if request.get('catalog_location_authority_contract'):
        computed=location_scope_targets(existing,sources,room_review=bool(request.get('catalog_room_review_contract')))
        # A review suggestion is only writable if the frozen request actually
        # offered it. Direct matches and action evidence are still mandatory.
        offered=location_write_evidence(targets)
        for target in computed:
            if not target.get('room_review_asset_ids'):continue
            target['reusable_asset_ids']=[aid for aid in target['reusable_asset_ids']
                                         if set(target['source_evidence_ids'])<=set(offered.get(aid,()))]
        authority=initial_location_authority(existing,sources,computed,excluded=excluded,
            new_associations_only=request['catalog_location_authority_contract']==LOCATION_AUTHORITY_ADDITIVE)
        issued=request['payload'].get('location_write_evidence')
        # A stored receipt may carry exactly the now-excluded positional references.
        # Never add permissions, forgive missing evidence, or accept unrelated changes.
        if issued!=authority:
            before={k:sorted(set(authority.get(k,()))|excluded.get(k,set()))
                    for k in authority.keys()|excluded.keys() if authority.get(k) or excluded.get(k)}
            if issued!=before:
                raise ValueError('首轮地点许可表与冻结目录或原文范围不一致。')
    merged={}
    audit=[]
    for row in candidate['existing_updates']:
        aid=row['asset_id']
        supplied=[ref for key in evidence_fields for ref in row.get(key,[])]
        kept=set()
        for ref in supplied:
            canonical=resolve_reference(ref,blocks)
            if canonical is None:
                continue
            if aid in location_ids:
                allowed_at_heading=compatible.get(canonical, heading_choices.get(canonical, set()))
                if request.get('catalog_location_authority_contract'):
                    if canonical not in authority.get(aid,()):
                        continue
                elif canonical in heading_refs and aid not in allowed_at_heading:
                    continue
            kept.add(ref)
        if aid in scoped_people:
            anchored=set()
            for ref in kept:
                canonical=resolve_reference(ref,blocks)
                eid,pid=canonical.split(':',1)
                if person_anchor(blocks[eid][pid],scoped_people[aid]):
                    anchored.add(ref)
            kept=anchored
        if aid not in allowed or not kept:
            audit.append({'code':'catalog_update_outside_scope','asset_id':aid,
                          'source_evidence_ids':supplied})
            continue
        if any(ref not in kept for ref in supplied):
            audit.append({'code':'catalog_update_evidence_outside_scope','asset_id':aid,
                          'source_evidence_ids':list(dict.fromkeys(ref for ref in supplied if ref not in kept))})
        if aid in merged:
            audit.append({'code':'catalog_repeated_update_combined','asset_id':aid})
        output=merged.setdefault(aid,{'asset_id':aid})
        for key in (*evidence_fields,'episode_ids','phases'):
            if key=='episode_ids':
                values=[ref.split(':',1)[0] for ref in supplied if ref in kept]
            elif key in evidence_fields:
                values=[ref for ref in row.get(key,[]) if ref in kept]
            else:
                values=row.get(key,[])
            if values:output[key]=list(dict.fromkeys(output.get(key,[])+values))
    return {**candidate,'existing_updates':list(merged.values())},audit


def prune_conflicting_location_updates(candidate, existing_catalog, sources):
    """Preserve only defensible associations when a single heading was reused for several locations."""
    existing={row['asset_id']:row for row in existing_catalog if row.get('asset_type')=='LOCATION'}
    if not existing:
        return candidate,[]
    blocks=_source_blocks(sources)
    evidence_fields=('evidence','evidence_paragraph_ids')
    headings={episode+':'+paragraph for episode,rows in blocks.items() for paragraph,row in rows.items()
              if row.get('kind')=='scene' and len(_heading_places(row,rows))==1}
    by_ref={}
    for row in candidate.get('existing_updates',[]):
        aid=row.get('asset_id')
        if aid not in existing:
            continue
        for field in evidence_fields:
            for ref in row.get(field) or ():
                if ref in headings:
                    by_ref.setdefault(ref,set()).add(aid)
    duplicates={ref for ref,owners in by_ref.items() if len(owners)>1}
    new_locations=[row for row in candidate.get('new_assets',[])
                   if row.get('asset_type')=='LOCATION' and row.get('asset_id') not in existing]
    original_refs={ref for row in new_locations for ref in row.get('evidence') or ()
                   if isinstance(ref,str) and ref in by_ref}
    disputed=duplicates | original_refs
    if not disputed:
        return candidate,[]
    catalog=[*existing.values(), *new_locations]
    targets=_location_targets(catalog,blocks,sorted(disputed))
    choices={ref:set(t['reusable_asset_ids']) for t in targets for ref in t['source_evidence_ids']}
    allowed={}
    for ref in disputed:
        owners=choices.get(ref,set())
        if len(owners)==1:
            allowed[ref]=owners
        elif ref in duplicates:
            allowed[ref]=set()
    audit=[]
    cleaned=[]
    for row in candidate['existing_updates']:
        aid=row.get('asset_id')
        rejected={ref for field in evidence_fields for ref in row.get(field) or ()
                  if aid in existing and ref in allowed and aid not in allowed[ref]}
        if not rejected:
            cleaned.append(row)
            continue
        update={**row}
        for field in evidence_fields:
            if field in row:
                update[field]=[ref for ref in row[field] if ref not in rejected]
        kept_episodes={ref.split(':',1)[0] for field in evidence_fields for ref in update.get(field) or ()
                       if isinstance(ref,str) and ':' in ref}
        rejected_episodes={ref.split(':',1)[0] for ref in rejected}
        if 'episode_ids' in update:
            update['episode_ids']=[ep for ep in update['episode_ids'] if ep not in rejected_episodes or ep in kept_episodes]
        if any(value for key,value in update.items() if key!='asset_id'):
            cleaned.append(update)
        audit.extend({'code':'catalog_conflicting_location_heading','asset_id':aid,'source_ref':ref}
                     for ref in sorted(rejected))
    return {**candidate,'existing_updates':cleaned},audit


def prepare_scope_evidence(sources, coverage, hints, catalog, *, room_review=False):
    """Issue exact location choices and preserve existing visual proof during splits."""
    from script_adapter import dialogue

    blocks=_source_blocks(sources)
    refs=(ref for issue in coverage if issue['code']=='MISSING_LOCATION_SCOPE'
          for ref in issue.get('source_evidence_ids', []))
    targets=_location_targets(catalog, blocks, refs,room_review=room_review)
    audited={issue.get('asset_id') for issue in coverage+hints
             if issue['code'] in ('MISSING_LOOK','ROLE_IDENTITY_NEEDS_EVIDENCE','NON_OWNER_SPEECH_EVIDENCE')}
    visual=[]
    for asset in catalog:
        if asset.get('asset_type')!='CHARACTER' or asset['asset_id'] not in audited:
            continue
        fields=definition(asset)
        if fields.get('visual_reference_required') is not True:
            continue
        names=_person_names(asset)
        for ref in _evidence(asset,blocks):
            episode,pid=ref.split(':',1)
            block=blocks[episode][pid]
            speaker=block.get('speaker')
            if block.get('kind')!='dialogue' or _name_key(speaker) not in names:
                continue
            text=block.get('text','')
            line=dialogue(text,production_draft=True)
            heading=_SPEECH_HEADING.match(text)
            # The confirmed structure labels the speaker on mixed action/talk
            # lines even when the simple standalone dialogue parser cannot.
            # Preserve the candidate's stated visual obligation on that own
            # source line unless its speaker tag explicitly puts it off camera.
            own_heading=heading and _name_key(heading['label'])==_name_key(speaker)
            if (line and line.get('voice_mode')=='onscreen') or (
                    not line and own_heading and not _NONVISUAL_LABEL.search(heading['label'])):
                visual.append({'asset_id':asset['asset_id'],'source_name':speaker,
                               'source_evidence_id':ref})
    return {'model_facts':{
        'location_scope_targets':targets,
        'preserve_visual_evidence':visual,
    }}


def _scope(row, update=False):
    usage=row if update else definition(row).get('usage_rules') or {}
    evidence=set()
    for values in (row.get('evidence'), usage.get('evidence_paragraph_ids')):
        if isinstance(values,(list,set)):
            evidence.update(value for value in values if isinstance(value,str))
    episodes=usage.get('episode_ids') or []
    return set(ep for ep in episodes if isinstance(ep,str)),evidence


def _check_location_scope(asset_id, names, old, new, targets, *, update=False, existing=False):
    old_episodes,old_refs=_scope(old,update)
    new_episodes,new_refs=_scope(new,update)
    episodes=new_episodes-old_episodes
    evidence=new_refs-old_refs
    for episode,rows in targets.items():
        anchor_evidence={ref for row in rows for ref in row['source_evidence_ids']}
        additions=evidence&anchor_evidence
        if episode not in episodes and not additions:
            continue
        compatible={ref for row in rows if (asset_id in row['reusable_asset_ids'] if existing
                    else physical_key(row['place']) in names) for ref in row['source_evidence_ids']}
        if not compatible or additions-compatible or (episode in episodes and not compatible&new_refs):
            places='、'.join(row['place'] for row in rows)
            raise ValueError(f'地点 {asset_id} 与 {episode} 原稿地点 {places} 不符或缺少同地点证据。')


def check_scope_evidence(before, after, scope):
    """Reject wrong bindings in a patch, independently of whether other gaps remain."""
    evidence=scope.get('evidence_policy') or {}
    facts=evidence.get('model_facts') or {}
    targets={}
    for row in facts.get('location_scope_targets',[]):
        targets.setdefault(row['episode_id'],[]).append(row)
    old={asset['asset_id']:asset for asset in before['new_assets']}
    new={asset['asset_id']:asset for asset in after['new_assets']}
    for aid,asset in new.items():
        if targets and asset.get('asset_type')=='LOCATION' and old.get(aid)!=asset:
            _check_location_scope(aid,_location_names(asset),old.get(aid,{}),asset,targets,existing=aid in old)
    if targets:
        from .catalog_repair import _location_updates
        previous_updates=_location_updates(before['existing_updates'])
        for aid,row in _location_updates(after['existing_updates']).items():
            if aid in (scope.get('speaker_scope_ids') or {}):continue
            prior=previous_updates.get(aid,{})
            if row!=prior:
                _check_location_scope(aid,(),prior,row,targets,update=True,existing=True)
    people={aid:(asset,_scope(asset)[1]) for aid,asset in new.items() if asset.get('asset_type')=='CHARACTER'}
    for item in facts.get('preserve_visual_evidence',[]):
        aid=item['asset_id'];ref=item['source_evidence_id']
        if aid not in old:
            continue  # frozen identities are never replaced by these operations
        label=_name_key(item['source_name'])
        owners=[person for person,(asset,refs) in people.items()
                if ref in refs and (person==aid or label in _person_names(asset))]
        if len(owners)!=1 or definition(people[owners[0]][0]).get('visual_reference_required') is not True:
            raise ValueError(f'人物 {aid} 的出镜证据 {ref} 必须保留给一个需要画面造型的身份。')
        for look in new.values():
            if (look.get('asset_type')=='LOOK' and look.get('parent_asset_id')==aid
                    and aid!=owners[0] and ref in _scope(look)[1]):
                raise ValueError(f'造型 {look["asset_id"]} 仍引用已拆给其他人物的证据 {ref}。')
