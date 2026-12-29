"""Build one shared production catalog before any episode scene work."""
import copy
import hashlib
import json
import uuid
from collections import Counter
from contextlib import closing

if __package__:
    from . import pipeline, stage_writer, duplicate_assets
else:
    import pipeline
    import stage_writer
    import duplicate_assets
from backend import native, planning_batches
from backend.planning import compact_sources
from backend.catalog_contract import SCOPE_FIELDS, TYPES, authorized_location_update_schema, normalize_frozen_status
from backend.catalog_evidence import resolve_reference
from backend.catalog_scope_evidence import (LOCATION_SCOPE_REFS, _location_names, _person_names,
                                            location_scope_targets, location_scope_update, person_anchor,
                                            physical_key)
from backend.missing_look import _source_blocks, definition
from backend.response_json import decode_response


MAX_BATCH_EPISODES = 4
MAX_SOURCE_CHARS = 6000
REVIEW_FIELDS = {"characters":"人物","looks":"造型","locations":"场景","props":"道具"}


def source_key(project):
    return native.digest([[(e["id"],e["text"]) for e in project["episodes"]],
                          project.get("source_projection_policy"),project.get("scene_header_policy")])


def _valid_receipts(project,key):
    saved=project.get("agent_series_catalog",{})
    receipts=saved.get("episodes",{}) if saved.get("source_key")==key else {}
    journal=project.get("agent_stage_receipts",{})
    valid={}
    for episode in project["episodes"]:
        eid=episode["id"]
        token=receipts.get(eid)
        receipt=journal.get(token,{})
        checkpoint=receipt.get("workflow_checkpoint",{})
        if (token and receipt.get("episode_id")==eid and receipt.get("run_id")==token
                and receipt.get("stage")=="assets" and receipt.get("project_id")==project["id"]
                and checkpoint.get("source_hash")==hashlib.sha256(episode["text"].encode()).hexdigest()
                and checkpoint.get("review")):
            valid[eid]=receipt
    return valid


def status(project):
    key=source_key(project)
    receipts=_valid_receipts(project,key)
    pending=[e["id"] for e in project["episodes"] if e["id"] not in receipts]
    return {"source_key":key,"pending":pending,"ready":bool(receipts) and not pending}


def _sources(project, episode_ids):
    selected = {**project, "episodes":[ep for ep in project["episodes"] if ep["id"] in episode_ids]}
    return compact_sources([{**row,"draft":json.loads(row["draft"])} for row in native.rows_for(selected)])


def request(project, pending, roster, *, limit=MAX_BATCH_EPISODES):
    # Keep the output bounded while every batch extends the same native catalog.
    targets=[]
    length=0
    for ep in project["episodes"]:
        if ep["id"] not in pending:
            continue
        if targets and (len(targets)>=limit or length+len(ep["text"])>MAX_SOURCE_CHARS):
            break
        targets.append(ep["id"])
        length+=len(ep["text"])
    scope = _sources(project,targets)
    summaries=project["draft"].get("agent_analysis_episodes") or {}
    preface=project["draft"].get("agent_analysis_preface","")
    analysis="\n\n".join(x for x in [preface,*[f"[{eid}]\n{summaries[eid]}" for eid in targets if summaries.get(eid)]] if x)
    material=planning_batches.catalog_request(scope,project["assets"],analysis)
    payload=material["payload"]
    payload["signed_characters"]=[]
    for person in roster.get("characters",[]):
        local=[row for row in person.get("evidence",[]) if row["episode_id"] in targets and row["mode"]!="mentioned"]
        if local:
            row={k:person.get(k) for k in ("character_id","name","aliases","identity","grade")}
            row["episodes"]=sorted({item["episode_id"] for item in local})
            payload["signed_characters"].append(row)
    if project.get("agent_asset_merges"):
        material["payload"]["merged_asset_ids"]={k:v["keep"] for k,v in project["agent_asset_merges"].items()}
    return scope,material


def tool_schema(name, scope, payload):
    string={"type":"string"}
    refs={"type":"array","items":string}
    asset={"type":"object","required":["asset_id","asset_type","name","description","evidence","definition"],
           "properties":{"asset_id":string,"asset_type":{"type":"string","enum":list(TYPES)},
               "name":string,"parent_asset_id":{"type":["string","null"]},"scope":string,"description":string,
               "evidence":refs,"definition":{"type":"object","additionalProperties":True,
                   "properties":{"role_tier":{"type":"string","enum":["LEAD","IMPORTANT","ORDINARY","UNRESOLVED"]},
                                 "source_name":string,"aliases":refs,"visual_reference_required":{"type":"boolean"},
                                 "usage_rules":{"type":"object","properties":{
                                     "episode_ids":{"type":"array","items":{"type":"string","enum":[s["episode_id"] for s in scope]}},
                                     "evidence_paragraph_ids":refs,"phases":refs}}}}}}
    ids=[s["episode_id"] for s in scope]
    review={"type":"object","required":["episode_id",*REVIEW_FIELDS],
            "properties":{"episode_id":{"type":"string","enum":ids},**dict.fromkeys(REVIEW_FIELDS,string)}}
    locations=payload.get("location_write_evidence",{})
    others=[aid for aid in payload.get("writable_existing_asset_ids",[]) if aid not in locations]
    choices=[]
    if others:
        choices.append({"type":"object","required":["asset_id"],"additionalProperties":False,
                        "properties":{"asset_id":{"type":"string","enum":others},**dict.fromkeys(SCOPE_FIELDS,refs)}})
    if locations:
        choices.append(authorized_location_update_schema(locations)["items"])
    updates={"type":"array","items":choices[0] if len(choices)==1 else {"anyOf":choices} if choices else {"type":"object"}}
    if not choices:
        updates["maxItems"]=0
    return {"name":name,"description":"按本批原稿保存完整的资产增量及逐集核对。",
            "parameters":{"type":"object","required":["new_assets","existing_updates","episode_reviews"],
                          "additionalProperties":False,"properties":{
                             "new_assets":{"type":"array","items":asset},"existing_updates":updates,
                             "episode_reviews":{"type":"array","items":review,"minItems":len(ids),"maxItems":len(ids)}}}}


def _review_text(reviews, ids):
    if isinstance(reviews,list):
        if any(not isinstance(row,dict) or not isinstance(row.get("episode_id"),str) for row in reviews):
            raise ValueError("逐集核对须填写本批集号")
        indexed={row["episode_id"]:{key:row.get(key) for key in REVIEW_FIELDS} for row in reviews}
        if len(indexed)!=len(reviews):
            raise ValueError("每集只能提交一份核对说明")
        reviews=indexed
    if not isinstance(reviews,dict) or set(reviews)!=set(ids):
        raise ValueError("逐集核对须覆盖本批集号："+ "、".join(ids))
    result={}
    for eid,review in reviews.items():
        if isinstance(review,str) and review.strip():
            result[eid]=review.strip()
        elif (isinstance(review,dict) and set(review)==set(REVIEW_FIELDS)
                  and all(isinstance(text,str) and text.strip() for text in review.values())):
            result[eid]="\n".join(f"{label}：{review[key].strip()}" for key,label in REVIEW_FIELDS.items())
        else:
            raise ValueError(f"{eid} 请填写人物、造型、场景和道具的核对说明")
    return result


def _cast_ids(delta, current_assets, scope, roster):
    """Use the signed identity only for an unambiguous source-backed match."""
    delta=copy.deepcopy(delta)
    entries=delta.get("new_assets")
    if not isinstance(entries,list) or any(not isinstance(row,dict) for row in entries):
        return delta
    scoped={row["episode_id"]:row for row in scope}
    texts={eid+":"+block["id"]:block.get("text","") for eid,row in scoped.items() for block in row["draft"]["blocks"]}
    active={}
    signed={p["character_id"]:p for p in roster.get("characters",[])}
    for cid,person in signed.items():
        local=[item for item in person.get("evidence",[]) if item["episode_id"] in scoped and item["mode"]!="mentioned"]
        if local:
            active[cid]=local
    counts=Counter(row.get("asset_id") for row in entries if isinstance(row.get("asset_id"),str))
    reserved={row["asset_id"] for row in current_assets} | set(counts)
    matches={}
    for row in entries:
        old=row.get("asset_id")
        definition=row.get("definition")
        if (row.get("asset_type")!="CHARACTER" or not isinstance(old,str) or counts[old]!=1
                or not isinstance(definition,dict)):
            continue
        if old in signed:
            matches[old]=old
            continue
        name=str(row.get("name") or "").strip().casefold()
        candidates=[cid for cid in active if signed[cid]["name"].strip().casefold()==name and cid not in reserved]
        if len(candidates)>1:
            evidence=row.get("evidence")
            paragraphs=[texts[ref] for ref in evidence if isinstance(ref,str) and ref in texts] if isinstance(evidence,list) else []
            candidates=[cid for cid in candidates if any(len(item["quote"])>=8 and
                         any(item["quote"] in text for text in paragraphs) for item in active[cid])]
        if len(candidates)==1:
            matches[old]=candidates[0]
    used=Counter(matches.values())
    remap={old:cid for old,cid in matches.items() if old!=cid and used[cid]==1}
    for row in entries:
        old=row.get("asset_id")
        if isinstance(old,str):
            row["asset_id"]=remap.get(old,old)
        for field in ("parent_asset_id",):
            value=row.get(field)
            if isinstance(value,str) and value in remap:
                row[field]=remap[value]
        definition=row.get("definition")
        if not isinstance(definition,dict):
            continue
        ref=definition.get("source_character_ref")
        if isinstance(ref,str) and ref in remap:
            definition["source_character_ref"]=remap[ref]
        group=definition.get("group_visual_policy")
        if isinstance(group,dict) and isinstance(group.get("members"),list):
            for member in group["members"]:
                ref=member.get("character_ref") if isinstance(member,dict) else None
                if isinstance(ref,str) and ref in remap:
                    member["character_ref"]=remap[ref]
        person=signed.get(row.get("asset_id")) if isinstance(row.get("asset_id"),str) else None
        if row.get("asset_type")=="CHARACTER" and person and person["grade"]!="UNRESOLVED":
            definition["role_tier"]=person["grade"]
    return delta


def _issued_update_id(value, baseline, writable):
    """Recover a separator or case typo only when the frozen ID has one owner."""
    if not isinstance(value,str) or value in baseline:
        return value
    normalized=value.replace("-","_").casefold()
    matches=[aid for aid in baseline if aid.replace("-","_").casefold()==normalized]
    return matches[0] if len(matches)==1 and matches[0] in writable else value


def _already_in_new_asset(row, asset):
    """Ignore a repeated range row only if the new asset already carries every fact."""
    usage=definition(asset).get("usage_rules") or {}
    for field,values in row.items():
        if field=="asset_id":
            continue
        present=asset.get("evidence") if field=="evidence" else usage.get(field)
        if (field not in SCOPE_FIELDS or not isinstance(values,list) or not isinstance(present,list)
                or any(not isinstance(item,str) or item not in present for item in values)):
            return False
    return True


def prepare(project, scope, delta, reviews, roster, *, payload=None):
    ids=[s["episode_id"] for s in scope]
    reviews=_review_text(reviews,ids)
    if not isinstance(delta,dict):
        raise ValueError("目录更新需要包含 new_assets 和 existing_updates")
    delta=_cast_ids(delta,project["assets"],scope,roster)
    rows=delta.get("new_assets")
    if isinstance(rows,list):
        for row in rows:
            if isinstance(row,dict) and payload is not None:
                row.setdefault("definition_status","LOCKED")
        delta["new_assets"]=normalize_frozen_status(rows)
    updates=delta.get("existing_updates")
    if payload is not None and isinstance(updates,list):
        baseline={asset["asset_id"] for asset in project["assets"]}
        added={row["asset_id"]:row for row in (delta.get("new_assets") or [])
               if isinstance(row,dict) and isinstance(row.get("asset_id"),str) and row["asset_id"] not in baseline}
        writable=set(payload.get("writable_existing_asset_ids",[]))
        locations=payload.get("location_write_evidence",{})
        checked=[]
        for row in updates:
            aid=row.get("asset_id") if isinstance(row,dict) else None
            if isinstance(aid,str) and aid in added and _already_in_new_asset(row,added[aid]):
                continue
            issued=_issued_update_id(aid,baseline,writable)
            if issued!=aid:
                aid=issued
                row={**row,"asset_id":aid}
            if not isinstance(aid,str) or aid not in writable:
                raise ValueError("新增适用范围引用了本批不可写的资产："+str(aid))
            if LOCATION_SCOPE_REFS in row:
                if aid not in locations:
                    raise ValueError("本批没有该地点的范围证据："+aid)
                proof=location_scope_update({"asset_id":aid,LOCATION_SCOPE_REFS:row[LOCATION_SCOPE_REFS]},
                                            allowed_refs=set(locations[aid]))
                implied={**proof,"evidence":proof["evidence_paragraph_ids"],"phases":[]}
                for field,value in row.items():
                    if field in ("asset_id",LOCATION_SCOPE_REFS):
                        continue
                    if (field not in implied or value is not None and (not isinstance(value,list)
                            or any(not isinstance(item,str) or item not in implied[field] for item in value))):
                        raise ValueError(f"{aid} 的地点范围含有未获证据支持的 {field}")
                row=proof
            checked.append(row)
        delta["existing_updates"]=checked
    assets=planning_batches.apply_catalog_delta(project["assets"],delta,coverage_sources=scope,
                                                unified_contract=True,enforce_visual_presence=True)
    duplicate_assets.guard_ids(project,(row["asset_id"] for row in assets))
    if any(not row.get("name") or not row.get("asset_type") for row in assets):
        raise ValueError("资产需要名称和类型")
    return assets,reviews


def recover(project, pending, roster, rid, connect):
    """Replay a complete earlier receipt through the very same save contract."""
    from backend.source_content import catalog_gaps
    with closing(connect()) as db:
        rows=db.execute("""SELECT id,body FROM director_events WHERE project_id=? AND run_id=? AND kind='decision'
            AND json_extract(body,'$.tool')='save_series_catalog'
            AND json_extract(body,'$.observed_version')=?
            ORDER BY COALESCE(json_array_length(json_extract(body,'$.catalog_targets')),0) DESC,id DESC LIMIT 12""",
            (project["id"],rid,project["version"])).fetchall()
    for event_id,raw in rows:
        decision=json.loads(raw)
        args=decision["args"]
        try:
            payload=None
            if "reviews_json" in args and "delta_json" in args:
                reviews,_=decode_response(args["reviews_json"])
                delta,_=decode_response(args["delta_json"])
                ids=list(pending[:len(reviews)]) if isinstance(reviews,dict) else []
                if not ids or set(reviews)!=set(ids):
                    continue
                scope=_sources(project,ids)
            else:
                ids=decision.get("catalog_targets",[])
                if not ids or ids!=pending[:len(ids)] or not {"new_assets","existing_updates","episode_reviews"}<=args.keys():
                    continue
                scope,material=request(project,ids,roster,limit=len(ids))
                if [row["episode_id"] for row in scope]!=ids:
                    continue
                payload=material["payload"]
                reviews=args["episode_reviews"]
                delta={key:args[key] for key in ("new_assets","existing_updates")}
            assets,_=prepare(project,scope,delta,reviews,roster,payload=payload)
            if catalog_gaps(assets,scope):
                continue
        except (ValueError,TypeError,KeyError,AttributeError):
            continue
        return {"scope":scope,"delta":delta,"reviews":reviews,"payload":payload,"event_id":event_id}
    return None


def sync_receipts(project, connect):
    receipts=_valid_receipts(project,source_key(project))
    if not receipts:
        return
    with closing(connect()) as db,db:
        for eid,rec in receipts.items():
            checkpoint=rec["workflow_checkpoint"]
            saved={"saved":True,"stage":"assets","episode_id":eid,"segment_ids":[],"receipt":rec,"review":checkpoint["review"]}
            pipeline.store_checkpoint_in(db,(project["id"],eid,"assets",""),checkpoint["source_hash"],saved)


def complete_literal_location_scopes(assets, sources):
    """Record proven use of an existing location under its exact, unique heading."""
    locations={asset["asset_id"]:asset for asset in assets if asset["asset_type"]=="LOCATION"}
    refs_by_asset={}
    for row in location_scope_targets(assets,sources,room_review=False):
        choices=row["reusable_asset_ids"]
        if len(choices)!=1:
            continue
        aid=choices[0]
        asset=locations[aid]
        usage=definition(asset).get("usage_rules") or {}
        if (physical_key(row["place"]) in _location_names(asset)
                and row["episode_id"] not in (usage.get("episode_ids") or [])):
            refs_by_asset.setdefault(aid,set()).update(row["source_evidence_ids"])
    if not refs_by_asset:
        return assets
    updates=[location_scope_update({"asset_id":aid,LOCATION_SCOPE_REFS:sorted(refs)})
             for aid,refs in refs_by_asset.items()]
    return planning_batches.apply_catalog_delta(assets,{"new_assets":[],"existing_updates":updates},
                                                coverage_sources=sources,unified_contract=True)


def character_scope_updates(assets, sources):
    """Carry already-proven appearances into a global identity's recorded use range."""
    blocks=_source_blocks(sources)
    updates=[]
    for asset in assets:
        if asset["asset_type"]!="CHARACTER" or asset.get("scope")!="GLOBAL":
            continue
        usage=definition(asset).get("usage_rules") or {}
        known=usage.get("episode_ids")
        if not isinstance(known,list) or not known:
            continue
        names=_person_names(asset)
        additions={}
        for evidence in asset.get("evidence") or []:
            source_ref=resolve_reference(evidence,blocks)
            if source_ref:
                eid,pid=source_ref.split(":",1)
                if eid not in known and person_anchor(blocks[eid][pid],names):
                    additions.setdefault(eid,[]).append(source_ref)
        if additions:
            updates.append({"asset_id":asset["asset_id"],"episode_ids":sorted(additions),
                            "evidence_paragraph_ids":list(dict.fromkeys(
                                ref for refs in additions.values() for ref in refs))})
    return updates


def reconcile_character_scopes(project):
    """Complete provable identity scopes in an already-saved catalog."""
    sources=_sources(project,[episode["id"] for episode in project["episodes"]])
    updates=character_scope_updates(project["assets"],sources)
    if not updates:
        return []
    assets=planning_batches.apply_catalog_delta(project["assets"],{"new_assets":[],"existing_updates":updates},
                                                coverage_sources=sources,unified_contract=True)
    from backend.engine import Engine
    trial={**project,"assets":assets,"storyboards":copy.deepcopy(project.get("storyboards",{}))}
    Engine._mark_storyboard_changes(project,trial)
    if any(board.get("input_stale") and not project["storyboards"][eid].get("input_stale")
           for eid,board in trial["storyboards"].items()):
        return []
    engine=stage_writer._engine()
    store=engine.store
    with store.project_write(project["id"]):
        current=store.project(project["id"])
        if current["version"]!=project["version"] or not status(current)["ready"]:
            return []
        store.checkpoint(current,"agent:catalog_character_scopes")
        engine._apply_fields(current,{"assets":assets})
        store.save()
    return updates


def prop_selection_current(project):
    from backend.prop_ranking_input import selection_current

    return bool(project.get("prop_selection")) and selection_current(project, project["assets"])


def prop_request(project):
    from backend.prop_ranking_input import ranking_key

    # Agent owns the published catalog, even if an earlier native run left staging.
    engine = stage_writer._engine()
    current = {"assets": project["assets"], "episodes": project["episodes"]}
    request = engine.request_for(current, "plan_props")
    request["system"] += ("优先保留需要观众辨认、跨镜保持一致或承担关键剧情的物件。"
                          "同一物件只选一次。普通环境物件照原稿在动作里呈现。")
    return ranking_key(current["assets"], current["episodes"]), request


def prepare_prop_selection(project, request, raw, run_id):
    from backend.planning import available_scene_prop_ids
    from backend.storyboard_expansion import plan_current, segment_rows

    engine = stage_writer._engine()
    job = {"kind": "plan_props", "request": request}
    result = engine._parse_result(job, raw)
    prepared = {
        "assets": copy.deepcopy(project["assets"]),
        "draft": project["draft"],
        "episodes": project["episodes"],
        "storyboards": copy.deepcopy(project.get("storyboards", {})),
        "relationships": copy.deepcopy(project.get("relationships", {})),
    }
    engine._publish(prepared, job, result)
    if project.get("relationship_binding") != engine._binding(project):
        prepared["relationship_binding"] = None
    allowed = set(available_scene_prop_ids(prepared["assets"]))
    for entry in prepared["relationships"].get("episodes", {}).values():
        for scene in entry.get("scenes", []):
            if "prop_refs" in scene:
                scene["prop_refs"] = [ref for ref in scene["prop_refs"] if ref in allowed]

    # Old Agent boards use prop_refs as the sole shot image assignment. Reissue
    # the existing review receipt only for this deterministic reference removal.
    receipts = {}
    for eid, board in prepared["storyboards"].items():
        before = project["storyboards"][eid]
        parent = before.get("agent_run_id")
        prior = project.get("agent_stage_receipts", {}).get(parent) or {}
        checkpoint = prior.get("workflow_checkpoint") or {}
        if (before.get("origin") != "agent" or not plan_current(project, eid)
                or (prior.get("project_id"), prior.get("episode_id"), prior.get("stage"))
                != (project["id"], eid, "storyboard")
                or prior.get("technical_sha256") != native.digest(before["technical"])
                or not checkpoint.get("review")):
            continue
        for _, segment in segment_rows(board):
            for shot in segment["shots"]:
                if "prop_refs" in shot:
                    shot["prop_refs"] = [ref for ref in shot["prop_refs"] if ref in allowed]
        board.pop("input_stale", None)
        if board["technical"] == before["technical"]:
            continue
        fingerprint = native.digest(board["technical"])
        token = native.digest([parent, "prop_selection", fingerprint])
        board["raw"] = json.dumps(board["technical"], ensure_ascii=False)
        board["agent_run_id"] = token
        receipts[token] = {
            **prior, "run_id": token, "version": project["version"] + 1,
            "digest": fingerprint, "technical_sha256": fingerprint,
            "parent_receipt": parent, "prop_selection_input_key": prepared["prop_selection"]["ranking_input_key"],
            "workflow_checkpoint": {**checkpoint, "run_id": run_id},
        }
    return prepared, receipts


def save_prop_selection(project, prepared, receipts):
    store = stage_writer._engine().store
    keys = ("assets", "relationships", "relationship_binding", "storyboards", "prop_selection")
    with store.project_write(project["id"]):
        current = store.project(project["id"])
        store.expected(current, {"expected_version": project["version"]})
        store.checkpoint(current, "agent:prop_selection")
        current.update({key: prepared[key] for key in keys})
        if receipts:
            current.setdefault("agent_stage_receipts", {}).update(receipts)
        store.save()
    return current


def sync_prop_selection_receipts(project, connect):
    with closing(connect()) as conn, conn:
        journal = project.get("agent_stage_receipts") or {}
        for eid, board in project.get("storyboards", {}).items():
            receipt = journal.get(board.get("agent_run_id")) or {}
            if not receipt.get("prop_selection_input_key") or not pipeline._receipt_current(
                    project, receipt, eid, "storyboard", ""):
                continue
            checkpoint = receipt["workflow_checkpoint"]
            pipeline.store_checkpoint_in(conn, (project["id"], eid, "storyboard", ""),
                checkpoint["source_hash"], {"saved": True, "stage": "storyboard", "episode_id": eid,
                    "segment_ids": [], "receipt": receipt, "review": checkpoint["review"]})


def save(project, scope, delta, reviews, rid, connect, *, roster=None, payload=None):
    ids=[s["episode_id"] for s in scope]
    assets,reviews=prepare(project,scope,delta,reviews,roster or {},payload=payload)
    if set(ids)==set(status(project)["pending"]):
        scope_for_locations=_sources(project,[ep["id"] for ep in project["episodes"]])
        assets=complete_literal_location_scopes(assets,scope_for_locations)
        updates=character_scope_updates(assets,scope_for_locations)
        if updates:
            assets=planning_batches.apply_catalog_delta(assets,{"new_assets":[],"existing_updates":updates},
                                                        coverage_sources=scope_for_locations,unified_contract=True)
    engine=stage_writer._engine()
    store=engine.store
    with store.project_write(project["id"]):
        current=store.project(project["id"])
        store.expected(current,{"expected_version":project["version"]})
        state=status(current)
        if not set(ids)<=set(state["pending"]):
            raise ValueError("这批资料已有结果，请读取下一批。")
        store.checkpoint(current,"agent:series_catalog")
        if assets!=current["assets"]:
            engine._apply_fields(current,{"assets":assets})
        ledger=current.get("agent_series_catalog",{})
        if ledger.get("source_key")!=state["source_key"]:
            ledger={"source_key":state["source_key"],"episodes":{}}
        journal=current.setdefault("agent_stage_receipts",{})
        episodes={e["id"]:e for e in current["episodes"]}
        digest=native.digest(assets)
        for eid in ids:
            token=uuid.uuid4().hex
            source_hash=hashlib.sha256(episodes[eid]["text"].encode()).hexdigest()
            journal[token]={"project_id":current["id"],"episode_id":eid,"stage":"assets","run_id":token,
                            "version":current["version"],"digest":digest,"workflow_checkpoint":{
                                "run_id":rid,"scope_stage":"assets","scope_segment_id":"","segment_ids":[],
                                "source_hash":source_hash,"review":reviews[eid]}}
            ledger["episodes"][eid]=token
        current["agent_series_catalog"]=ledger
        store.save()
    sync_receipts(current,connect)
    return {"saved":ids,"pending":status(current)["pending"]}
