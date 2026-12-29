"""Verify relationship wire labels against the frozen scene where they were cited."""

from collections import Counter, defaultdict
import re

from .source_evidence_refs import local_evidence_ids

_NUMBER = r"(?:[一二两三四五六七八九十百数几零0-9]+(?:多|余)?(?:名|个|位|组|队|群)|众|全体)"
_GROUP_HEAD = r"(?:保镖|警察|警员|保安|审计员|顶级造型师|造型师|摄像师|跟拍|股东|村民|大妈|员工|记者|主播|打手|地痞|宾客|学生|观众|随从|侍卫|护卫|士兵)"
_GROUP = re.compile(_NUMBER + r"(?:[\u4e00-\u9fff]{1,9}的)?" + _GROUP_HEAD)
_GROUP_ALIAS = re.compile(r"(?:%s)?(%s)(?:们|群体|群)?" % (_NUMBER, _GROUP_HEAD))
_JOIN = re.compile(r"(?:以及|与|及|和)")
_UNASSIGNED = re.compile(r"[^\n]{0,24}(?:踹|推|拽|甩|扔|撞|拖|打)[^\n]{0,20}的人")
_PASSIVE = re.compile(r"被(?:一脚|一把|人)?(?:狠狠|用力|重重)?(?:踹|推|拽|甩|扔|撞|拖|打)")
_SUBJECT_STOP = re.compile(r"没有|未见|未出场|并非|假如|提到|提及|请来|喊着")


def _clean(block):
    if block.get("uncertain") or block.get("analysis_only"):
        return ""
    return str(block.get("text") or "")


def _literal_matches(label, blocks, refs):
    for ref in refs:
        block = blocks[ref]
        body = _clean(block)
        if label in body or label == block.get("speaker") and body:
            yield ref


_REPORTED = re.compile(r'["“”「」『』：:]|提到|提及|据说|听说|假如|如果|想象|以为|并非|不是|并未|没有|不在|未见')


def _grounding_text(block):
    if block.get("kind") not in ("scene","action","context"):
        return ""
    text=_clean(block)
    return "" if _REPORTED.search(text) else text


def _spelling_variant(label, blocks, refs):
    if not re.fullmatch(r"[\u4e00-\u9fff]{3,20}", label):
        return None
    variants={label[:i]+"的"+label[i:] for i in range(1,len(label))}
    matches={word for ref in refs for word in variants if (word in _grounding_text(blocks[ref]) or
             blocks[ref].get("kind")=="dialogue" and _clean(blocks[ref]) and blocks[ref].get("speaker")==word)}
    return next(iter(matches)) if len(matches)==1 else None


def _group_alias(label, blocks, refs):
    alias = _GROUP_ALIAS.fullmatch(label)
    if not alias:
        return None
    head = alias[1]
    # Numbered roles need to match the original head and count. Collective
    # wording may use the original noun when the cited source shows the group.
    counted = re.match(_NUMBER, label)
    if counted and counted[0] not in ("众", "全体"):
        return None
    for ref in refs:
        block = blocks[ref]
        if block.get("kind") in ("action", "context") and head in _clean(block):
            return head
    return None



# Each projection still needs the model's stated landmark and quotation of
# an actual place. A direction next to a person or a prop is insufficient.
_PLACE_HEAD=re.compile(r'(走廊|长廊|廊道|通道|过道|楼道|楼梯间|楼梯|门厅|大厅|房间|房门|房|室|厅|庭院|院子)$')
_RELATIVE_LANDMARK=re.compile(r'((?:房门|大门|门|窗|墙|楼梯|廊)[内外]|(?:楼|楼梯)[上下])'
                              r'([\u4e00-\u9fff]{0,10}?)'+_PLACE_HEAD.pattern)


def _location_anchor(label, blocks, refs):
    """Return only a quoted place noun, never an inferred location binding.

    An adjoining space can be described with its position in one action and
    named in another. Keep the full evidence for review. Do not combine
    scenes, directions, speakers or ambiguous place names.
    """
    usable={ref:_grounding_text(blocks[ref]) for ref in refs if blocks[ref].get('kind') in ('action','scene')}
    if not usable or any(not text or re.search(r'另一|另外|不同|对面',text) for text in usable.values()):
        return None
    tokens=_RELATIVE_LANDMARK.fullmatch(label)
    if literal:=_spelling_variant(label,blocks,list(usable)):
        if tokens or _PLACE_HEAD.search(label):return literal
    if not tokens:return None
    side,qualifier,head=tokens.groups()
    if not any(side in text for text in usable.values()):return None
    opposite=side[:-1]+{'内':'外','外':'内','上':'下','下':'上'}[side[-1]]
    if any(opposite in text for text in usable.values()):return None
    # The literal noun is the only place asserted by this projection. A
    # descriptor may be separated by a particle, or by an actual movement.
    occurrences=[text for text in usable.values() for _ in re.finditer(re.escape(head),text)]
    if len(occurrences)!=1:return None
    text=occurrences[0]
    if qualifier+head in text:return qualifier+head
    if not qualifier:return None
    described=re.search(re.escape(qualifier)+r'(?:们)?(?:专用|使用|通行|出入)?的?'+re.escape(head),text)
    if described:return described[0]
    clause=next(part for part in re.split(r'[，,。！？；;\n]',text) if head in part)
    if re.search(re.escape(qualifier)+r'(?:们)?(?:沿着?|经过|穿过|走进|进入|走出|从)'
                 r'[^，,。！？；;\n]{0,12}?'+re.escape(head),clause):
        return head
    return None


def _normalize_gap_objects(eid, entry, blocks, writable):
    spans = {pid: scene["scene_id"] for scene in entry["scenes"]
             for pid in scene["source_paragraph_ids"]}
    audit = []
    normalized = []
    for hint in entry.get("unresolved") or []:
        label = hint.get("target_ref") if isinstance(hint, dict) else None
        refs = (local_evidence_ids(hint.get("source_evidence_ids") or [], eid, list(spans))
                if isinstance(label, str) and label else [])
        if not (label and refs and hint.get("kind") in ("MISSING_GROUP", "MISSING_CHARACTER", "MISSING_LOCATION")
                and all(ref in blocks for ref in refs)
                and (writable is None or {spans[ref] for ref in refs} <= writable)):
            normalized.append(hint)
            continue
        by_scene = defaultdict(list)
        for ref in refs:
            by_scene[spans[ref]].append(ref)
        if all(list(_literal_matches(label, blocks, part)) for part in by_scene.values()):
            normalized.append(hint)
            continue
        if hint["kind"] == "MISSING_LOCATION":
            literal = _location_anchor(label, blocks, refs) if len(by_scene) == 1 else None
            if literal:
                audit.append({"operation": "ground_relationship_claim", "episode_id": eid,
                              "scene_id": next(iter(by_scene)), "original": label,
                              "target_ref": literal, "source_evidence_ids": refs})
                hint = {**hint, "target_ref": literal,
                        "description": (hint.get("description") or "") + f" 原回包称“{label}”，其方位、用途及是否需要独立地点待核对。"}
            normalized.append(hint)
            continue
        if (hint["kind"] == "MISSING_CHARACTER" and not list(_literal_matches(label, blocks, refs))
                and _UNASSIGNED.fullmatch(label) and any(
            blocks[ref].get("kind") == "action" and _PASSIVE.search(_clean(blocks[ref])) for ref in refs
        )):
            audit.append({"operation": "retain_unassigned_actor_action", "episode_id": eid,
                          "original": label, "source_evidence_ids": refs})
            continue
        labels = _JOIN.split(label) if hint["kind"] == "MISSING_GROUP" else [label]
        covered = set()
        candidate = []
        for sid, part in by_scene.items():
            for named in labels:
                literal = (named if list(_literal_matches(named, blocks, part))
                           else _spelling_variant(named, blocks, part))
                if literal is None and hint["kind"] == "MISSING_GROUP":
                    literal = _group_alias(named, blocks, part)
                if not literal:
                    continue
                matches = list(_literal_matches(literal, blocks, part))
                if not matches:
                    continue
                covered.add(named)
                candidate.append((sid, {**hint, "target_ref": literal,
                                       "source_evidence_ids": matches}))
        # Every claimed object and cited scene must still be represented.
        if covered != set(labels) or {sid for sid, _ in candidate} != set(by_scene):
            normalized.append(hint)
            continue
        for sid, replacement in candidate:
            if replacement not in normalized:
                normalized.append(replacement)
            audit.append({"operation": "ground_relationship_claim", "episode_id": eid, "scene_id": sid,
                          "original": label, "target_ref": replacement["target_ref"],
                          "source_evidence_ids": replacement["source_evidence_ids"]})
    if audit:
        entry["unresolved"] = normalized
    return audit


_AGE_MODIFIER=re.compile(r'^(?:年(?:少|轻|幼|长|迈)|(?:幼|童|青|中|老|少)年)(?:时)?的')
_VISIBLE_PREDICATE=re.compile(r'(?:(?:正在|正|仍然|依然|静静地?|缓缓地?|缓步|独自|猛地|轻轻地?|端|稳|挺|蹲))?'
                              r'(?:坐|站|走|跑|跪|蹲|躺|倚|靠|推|拉|拿|捧|举|抬|低头|转身|伸手|睁眼|闭眼|望|看向|盯|哭|笑)')


def _visible_anchor(block,names,subject_names):
    from .catalog_scope_evidence import person_anchor
    if block.get('kind')!='action':
        return person_anchor(block,names)
    text=_clean(block).strip().lstrip('▲△◆ ').casefold()
    if subject_names is None or re.search(r'["“”「」『』]',text):return False
    # A comma can introduce a new visible subject, but speech, an imagined
    # scene or the person's picture is not that person's on-camera action.
    for sentence in re.split(r'[。！？；;.!?\n]',text):
        if _REPORTED.search(sentence) or _SUBJECT_STOP.search(sentence):continue
        for clause in re.split(r'[,，]',sentence):
            subject=clause.strip()
            match=subject_names.match(subject)
            if not match:
                subject=_AGE_MODIFIER.sub('',subject)
                match=subject_names.match(subject)
            if match and match[0] in names and _VISIBLE_PREDICATE.match(subject,match.end()):
                return True
        # Preserve direct sentence-opening anchors for actions outside the
        # predicate subset, without borrowing a possessive or quoted subject.
        first=sentence.strip()
        match=subject_names.match(first)
        if (match and match[0] in names and not first[match.end():].startswith(('的','说','提到','提及'))
                and person_anchor({**block,'text':first}, {match[0]})):
            return True
    return False


def record_empty_looks(eid, entry, blocks, catalog, writable):
    from .catalog_scope_evidence import _person_names

    names = {row["asset_id"]: _person_names(row) for row in catalog if row["asset_type"] == "CHARACTER"}
    counts=Counter(name for aliases in names.values() for name in aliases)
    unique={aid:{name for name in aliases if counts[name]==1} for aid,aliases in names.items()}
    ordered=sorted((name for name in counts if len(name)>=2),key=lambda name:(-len(name),name))
    subject_names=re.compile('|'.join(map(re.escape,ordered))) if ordered else None
    audit = []
    for scene in entry["scenes"]:
        sid = scene["scene_id"]
        if writable is not None and sid not in writable:
            continue
        evidence = scene["source_paragraph_ids"]
        for person in scene["people"]:
            aid = person["person_ref"]
            if aid not in names or person["presence_type"] != "visible" or person["look_refs"] != []:
                continue
            exact = [pid for pid in evidence if _visible_anchor(blocks[pid], unique[aid], subject_names)]
            if not exact:
                continue
            hints = entry.setdefault("unresolved", [])
            if any(h.get("kind") == "MISSING_LOOK" and h.get("target_ref") == aid
                   and local_evidence_ids(h.get("source_evidence_ids") or [], eid, evidence)
                   for h in hints):
                continue
            hints.append({"kind": "MISSING_LOOK", "target_ref": aid, "source_evidence_ids": exact,
                          "description": "原文确认该人物出镜，回包没有关联现有造型。先核对已有适用LOOK，确无适用时按原文补齐。"})
            audit.append({"operation": "record_empty_visible_look", "episode_id": eid, "scene_id": sid,
                          "person_ref": aid, "source_evidence_ids": exact})
    return audit


def recover_wire_references(eid, entry, blocks, catalog, writable):
    """Resolve grounded labels after typed references and scene spans. Keep all original text."""
    issued = {row["asset_id"] for row in catalog if row["asset_type"] == "CHARACTER"}
    audit = []
    for scene in entry["scenes"]:
        sid = scene["scene_id"]
        if writable is not None and sid not in writable:
            continue
        people = scene["people"]
        evidence = scene["source_paragraph_ids"]
        grounded_people = []
        for row in people:
            ref = row["person_ref"]
            if ref in issued:
                grounded_people.append(row)
                continue
            if (row["presence_type"] == "visible" and _GROUP_ALIAS.fullmatch(ref) and
                    (anchors := [pid for pid in evidence if blocks[pid].get("kind") == "action"
                                 and not _SUBJECT_STOP.search(_clean(blocks[pid]))
                                 and any(ref in m[0] for m in _GROUP.finditer(_clean(blocks[pid]))) ])):
                entry.setdefault("unresolved", []).append({
                    "kind": "MISSING_GROUP", "target_ref": ref, "source_evidence_ids": anchors,
                    "description": "原回包将有原文证据的可见群体写成未登记的画面引用。需要核对群体身份和造型。",
                })
                audit.append({"operation": "unissued_visible_group_to_gap", "episode_id": eid,
                              "scene_id": sid, "target_ref": ref, "source_evidence_ids": anchors})
                continue
            grounded_people.append(row)
        scene["people"] = grounded_people
    audit.extend(_normalize_gap_objects(eid, entry, blocks, writable))
    return audit

