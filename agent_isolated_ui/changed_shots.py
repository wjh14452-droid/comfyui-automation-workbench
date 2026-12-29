"""Recheck the saved shots that use an edited design, keeping their neighbours intact."""
import copy
import json
import re
from contextlib import closing
from typing import Literal

from langchain_core.tools import tool


def authoring_context(project,eid,native):
    payload=copy.deepcopy(native.storyboard_payload(project,eid))
    formal=payload.get("formal_scene_relationships")
    if isinstance(formal,dict):
        formal.pop("snapshot_sha256",None)
        for scene in (formal.get("episode") or {}).get("scenes",[]):
            locations=scene.get("location_refs") or []
            evidence=scene.get("location_evidence") or []
            if len(locations)==1 and all(isinstance(row,dict) and row.get("location_ref")==locations[0] for row in evidence):
                scene.pop("location_evidence",None)
    for asset in payload.get("asset_roster",[]):
        if asset.get("asset_type")!="CHARACTER" or asset.get("scope")!="GLOBAL":
            continue
        # Identity provenance can grow while the frozen binding and visual design stay identical.
        for key in ("episode_ids","evidence","evidence_paragraph_ids","phases"):
            asset.pop(key,None)
        if not asset.get("_extra_fields"):
            asset.pop("_extra_fields",None)
        definition=asset.get("definition")
        if isinstance(definition,dict) and isinstance(definition.get("usage_rules"),dict):
            for key in ("episode_ids","evidence_paragraph_ids"):
                definition["usage_rules"].pop(key,None)
    return payload


def changed_designs(before, after, eid, native):
    # Splitting a scene, replacing an identity or changing its permitted uses
    # needs the ordinary storyboard workflow. A design-only edit can be scoped.
    old={a["asset_id"]:a for a in before["assets"]}
    new={a["asset_id"]:a for a in after["assets"]}
    if old.keys()!=new.keys():
        return None
    changes={}
    for aid,a in new.items():
        prior=old[aid]
        if a==prior:
            continue
        if a["asset_type"] not in ("LOOK","LOCATION","PROP","CHARACTER") or any(
                a.get(k)!=prior.get(k) for k in (a.keys()|prior.keys())-{"definition","description"}):
            return None
        old_def,new_def=prior.get("definition") or {},a.get("definition") or {}
        if not isinstance(old_def,dict) or not isinstance(new_def,dict):
            return None
        structural=("usage_rules","member_bindings","group_visual_policy","entity_kind","look_slot","role_tier",
                    "aliases","form_identity","visual_form","visual_reference_required","source_name","representation")
        if any(old_def.get(k)!=new_def.get(k) for k in structural):
            return None
        changes[aid]={"before":prior,"after":a}
    if not changes:
        return None
    old_ctx=native.storyboard_payload(before,eid)
    ctx=native.storyboard_payload(after,eid)
    # Compare the actual compiled context with only the catalog edit reversed.
    restored=native.storyboard_payload({**after,"assets":before["assets"]},eid)
    if old_ctx!=restored or old_ctx["visual_binding_directory"]!=ctx["visual_binding_directory"]:
        return None
    return changes,ctx


@tool
def record_shot_review(result:Literal["verified","edit","needs_repair"],reason:str,description:str="",director_plan:str=""):
    """核对这个镜头和变更后的资料。已有镜头正确选 verified。需改画面文字选 edit 并提供修改的完整字段。涉及其他字段或仍有问题选 needs_repair。"""
    return dict(result=result,reason=reason,description=description,director_plan=director_plan)


def review(project,eid,binding,skill,connect,model):
    if __package__:
        from . import stage_writer as writer
    else:
        import stage_writer as writer
    board=project.get("storyboards",{}).get(eid) or {}
    token=board.get("agent_run_id")
    receipt=project.get("agent_stage_receipts",{}).get(token,{})
    checkpoint=receipt.get("workflow_checkpoint") or {}
    if (not board.get("input_stale") or not token or checkpoint.get("skill")!=binding
            or writer.board_review.on_hold(checkpoint.get("review"))
            or receipt.get("technical_sha256")!=writer.native.digest(board.get("technical"))):
        return None
    store=writer._engine().store
    with store.read_context():
        row=store.connection.execute("SELECT snapshot FROM revisions WHERE project_id=? AND version=?",
                                     (project["id"],receipt["version"])).fetchone()
    if not row:
        return None
    before=json.loads(row[0])
    if (before.get("storyboards",{}).get(eid) or {}).get("agent_run_id")!=token:
        return None
    if authoring_context(before,eid,writer.native)==authoring_context(project,eid,writer.native):
        return copy.deepcopy(board["technical"]),"已核对分镜输入及锁定对白和绑定，沿用已保存的全部镜头。"
    found=changed_designs(before,project,eid,writer.native)
    if found is None:
        return None
    changes,ctx=found
    refs={b["binding_ref"]:{b.get("look_ref"),b.get("person_ref")} & changes.keys()
          for b in ctx["visual_binding_directory"]}
    refs.update({t["turn_ref"]:{t.get("speaker_ref")} & changes.keys() for t in ctx.get("required_dialogue",[])})
    def used(value):
        tokens=set(re.findall(r"[\w-]+",json.dumps(value,ensure_ascii=False),flags=re.ASCII))
        return (tokens & changes.keys()).union(*(refs[t] for t in tokens & refs.keys()))
    plan=copy.deepcopy(board["technical"])
    notes=[]
    source={u["paragraph_id"]:u for u in ctx.get("source_units",[]) if u.get("paragraph_id")}
    with closing(connect()) as db,db:
        db.execute("CREATE TABLE IF NOT EXISTS agent_design_shot_reviews(proof TEXT PRIMARY KEY,document TEXT NOT NULL)")
    for sid,segment in writer.expansion.segment_rows({"technical":plan}):
        hits=[used(shot) for shot in segment["shots"]]
        state_only=used({k:v for k,v in segment.items() if k!="shots"}).difference(*hits)
        for number,(shot,shot_hits) in enumerate(zip(segment["shots"],hits),1):
            ids=shot_hits|state_only
            if not ids:
                continue
            item={"segment":sid,"shot_number":number,"shot":shot,"changed_designs":{k:changes[k] for k in sorted(ids)},
                  "source":[source[k] for k in shot.get("source_paragraph_ids",[]) if k in source]}
            proof=writer.native.digest([project["id"],eid,token,item,skill])
            with closing(connect()) as db:
                saved=db.execute("SELECT document FROM agent_design_shot_reviews WHERE proof=?",(proof,)).fetchone()
            if saved:
                result=json.loads(saved[0])
            else:
                response=model.bind_tools([record_shot_review],tool_choice="required",parallel_tool_calls=False).invoke([
                    ("system","你是分镜复核员，只核对所给镜头与本次资产修改，保留剧情、动作、对白、时间与人物绑定。依据原文作出结论。项目分镜规则："+skill),
                    ("user",json.dumps(item,ensure_ascii=False))])
                if len(response.tool_calls)!=1 or response.tool_calls[0]["name"]!=record_shot_review.name:
                    raise ValueError("需要保存当前镜头的复核结果。")
                result=record_shot_review.invoke(response.tool_calls[0]["args"])
                if not result["reason"].strip() or writer.board_review.on_hold(result["reason"]):
                    raise ValueError("当前镜头还没有通过复核。")
                edits={k:v for k,v in result.items() if k in ("description","director_plan") and v.strip()}
                if result["result"]=="needs_repair":
                    return None,f"{sid} 第{number}镜需要调整分镜结构：{result['reason']}"
                if bool(edits)!=(result["result"]=="edit"):
                    raise ValueError("复核结论与镜头修改内容不符。")
                with closing(connect()) as db,db:
                    db.execute("INSERT OR IGNORE INTO agent_design_shot_reviews VALUES(?,?)",(proof,json.dumps(result,ensure_ascii=False)))
                    result=json.loads(db.execute("SELECT document FROM agent_design_shot_reviews WHERE proof=?",(proof,)).fetchone()[0])
            shot.update({k:result[k] for k in ("description","director_plan") if result[k].strip()})
            notes.append(f"{sid} 第{number}镜：{result['reason']}")
    return plan,"资产变化逐镜核对完成。"+("；".join(notes) if notes else "已存分镜无镜头使用这些资产。")
