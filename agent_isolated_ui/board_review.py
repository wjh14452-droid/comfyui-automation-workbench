"""Shared final-review checks for Agent storyboards."""
import re

_HOLD = re.compile(
    r"\b(?:must|should) (?:remain uncommitted|not (?:be )?(?:commit(?:ted)?|submit(?:ted)?))\b"
    r"|\b(?:do not (?:commit|submit)|remaining timing concern|not ready (?:for|to) (?:submission|commit|submit))\b"
    r"|暂缓(?:提交|交付)|暂不(?:提交|交付)|仍(?:需|须)(?:修正|返修)|尚未解决", re.I)
_WORDS = re.compile(r"[A-Za-z0-9]+(?:[’'-][A-Za-z0-9]+)*")
_QUOTED = re.compile(r'“[^”\n]*”|"[^"\n]*"')
_VISIBLE_ACTION = r"(?:一袭|身着|穿着|头戴|伏在|跪在|站在|坐在|举起|拿起|放下|捂住|捂着|走进|推门|伸手|转过身|转身|退后)"
_PHYSICAL_PROP = r"(?:打翻|洒落|摆放|举起|拿起|放下|握着|攥着|手持|递给|捧着|落在)"


def on_hold(review):
    return bool(_HOLD.search(review or ""))


def speaking_time(text):
    words = len(_WORDS.findall(text))
    return words, words / 3


def check_verdict(review, remaining_issues):
    if not isinstance(review,str) or not review.strip():
        raise ValueError("请先填写当前分镜的复核结论。")
    if remaining_issues is None:
        raise ValueError("请核对当前分镜草稿，填写 remaining_issues。仍有问题就先改，全部解决后填空列表。")
    if remaining_issues:
        raise ValueError("分镜留在草稿，请先修正："+"；".join(remaining_issues))
    if on_hold(review):
        raise ValueError("复核说明仍要求暂缓提交。请修正草稿，重新核对后再交。")


def visible_reference_problems(plan, context):
    """Check unambiguous, explicitly staged people and issued props."""
    relation = (context.get("formal_scene_relationships") or {}).get("episode") or {}
    scenes = {p: scene for scene in relation.get("scenes", []) for p in scene.get("source_paragraph_ids", [])}
    if not scenes:
        return []
    actors = {p.get("person_ref"): p for p in context.get("person_roster", [])}
    props = {a.get("asset_id"): a for a in context.get("asset_roster", []) if a.get("asset_type") == "PROP"}
    owner = {row.get("binding_ref"): row.get("person_ref") for row in context.get("visual_binding_directory", [])}
    problems = []
    for segment_no, row in enumerate(plan["segments"], 1):
        for shot_no, shot in enumerate(row.get("segment", row)["shots"], 1):
            description = _QUOTED.sub("", shot.get("description") or "")
            referenced = [scenes[p] for p in shot.get("source_paragraph_ids", []) if p in scenes]
            if not referenced or any(sc != referenced[0] for sc in referenced[1:]) or not description:
                continue
            scene = referenced[0]
            prefix = f"第{segment_no}段第{shot_no}镜"
            visible = {owner.get(v.get("binding_ref")) for v in shot.get("visible_characters", [])}
            used = set(shot.get("prop_refs", []))
            names = {}
            for person in scene.get("people", []):
                ref = person.get("person_ref")
                if person.get("presence_type") in {"offscreen", "mentioned", "voice", "voice_only"}:
                    continue
                actor = actors.get(ref, {})
                for name in {actor.get("name"), *actor.get("names_and_aliases", [])}:
                    if isinstance(name, str) and len(name.strip()) >= 2:
                        names.setdefault(name, set()).add(ref)
            if names and not any(v in description for v in ("画外", "内心声", "不在画面")):
                for name, refs in names.items():
                    if len(refs) != 1 or refs & visible:
                        continue
                    if re.search(re.escape(name) + r"\s*(?:[（(]\s*)?" + _VISIBLE_ACTION, description):
                        problems.append(prefix + "写了「" + name + "」的可见动作，请核对并补上人物绑定。")
            for ref in scene.get("prop_refs", []):
                name = props.get(ref, {}).get("name")
                if ref not in used and isinstance(name, str) and len(name.strip()) >= 2:
                    physical = _PHYSICAL_PROP + r"[^，。；]{0,6}" + re.escape(name)
                    if re.search(physical, description):
                        problems.append(prefix + "写了实物「" + name + "」，请核对并补上道具绑定。")
    return list(dict.fromkeys(problems))


def problems(plan, context, *, previous=None):
    from backend import storyboard_coverage, storyboard_repair, storyboard_source_bindings
    # Native coverage and identity checks expect the canonical segment envelope.
    wrapped={**plan,"segments":[row if "segment" in row else {"segment":row} for row in plan["segments"]]}
    turns=context["required_dialogue"]
    issues=(storyboard_repair.dialogue_issues(wrapped,turns)
            +storyboard_repair.dialogue_identity_issues(wrapped,context)
            +storyboard_repair.dialogue_timing_issues(wrapped,turns))
    missing=storyboard_coverage.missing_actions(wrapped,{"system":storyboard_coverage.INSTRUCTION,"payload":context})
    messages=["分镜缺少动作来源段落引用："+"、".join(missing)+"。按原稿在具体镜头呈现这些动作并保留段号。"] if missing else []
    for issue in issues:
        detail=issue.get("detail") or str(issue)
        if issue["code"]=="INCONSISTENT_ADDRESSEE":
            location=f"第{issue['segment_index']+1}段第{issue['shot_index']+1}镜"
            previous=issue["previous_addressee_ref"] or "未指定"
            selected=issue["addressee_ref"] or "未指定"
            detail=f"{location} {issue['turn_ref']} 受话人 {selected} 与此前的 {previous} 不同。{detail}"
        messages.append(detail)
    if issues:
        return messages
    sources={turn["turn_ref"]:turn for turn in turns}
    for index,row in enumerate(wrapped["segments"],1):
        for shot_no,shot in enumerate(row["segment"]["shots"],1):
            for line in shot.get("dialogue",[]):
                source=sources[line["turn_ref"]]
                start,end=line["part_start"],line["part_end"]
                spoken=source["text"][start:end]
                safe=source.get("safe_split_offsets")
                if safe is not None and end!=len(source["text"]) and end not in safe:
                    messages.append(f"第{index}段第{shot_no}镜的对白切点不在原稿允许的位置。")
                if "text" in line and line["text"]!=spoken:
                    messages.append(f"第{index}段第{shot_no}镜的台词与原文不一致。")
                if line.get("delivery")=="visual_only":
                    continue
                duration=line["end"]-line["start"]
                words,minimum=speaking_time(spoken)
                # The native English planning instruction budgets 2–3 words/second.
                if minimum>duration+1e-8/3:
                    messages.append(f"第{index}段第{shot_no}镜的{words}词只有{duration:.2f}秒；请延长发声时间或在原句停顿处跨段接续。")
    return (messages + visible_reference_problems(wrapped, context)
            + [issue['detail'] for issue in storyboard_source_bindings.visible_evidence_issues(wrapped, previous=previous)])
