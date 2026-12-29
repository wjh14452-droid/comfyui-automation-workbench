"""Evidence-based review of the production catalog and its episode scene bindings."""
import hashlib
import json
import re
import uuid
from contextlib import closing, contextmanager

from langchain_core.tools import tool


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _roster(p, connect):
    if __package__:
        from .series_cast import roster
    else:
        from series_cast import roster
    return roster(p, connect)


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS series_episode_reviews(
        project_id TEXT,episode_id TEXT,input_hash TEXT,document TEXT NOT NULL,
        PRIMARY KEY(project_id,episode_id,input_hash))""")
    db.execute("""CREATE TABLE IF NOT EXISTS series_asset_signatures(
        project_id TEXT,input_hash TEXT,document TEXT NOT NULL,PRIMARY KEY(project_id,input_hash))""")
    db.execute("""CREATE TABLE IF NOT EXISTS series_catalog_findings(
        project_id TEXT,asset_id TEXT,asset_hash TEXT,document TEXT NOT NULL,PRIMARY KEY(project_id,asset_id,asset_hash))""")


def _definition(a):
    value = a.get("definition") or {}
    return json.loads(value) if isinstance(value,str) else value


def _asset(a):
    return {k:a.get(k) for k in ("asset_id","asset_type","name","parent_asset_id","description","scope","evidence")} | {
        "definition":_definition(a)}


def _names(name, aliases):
    return {x.strip().casefold() for x in [name,*(aliases or [])] if isinstance(x,str) and x.strip()}


def _asset_names(a):
    definition = a["definition"]
    return _names(a["name"],[definition.get("source_name"),*(definition.get("aliases") or [])])


def _receipts(p, db):
    receipts = {}
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='workflow_steps'").fetchone():
        return receipts
    sources = {e["id"]:hashlib.sha256(e["text"].encode()).hexdigest() for e in p.get("episodes",[])}
    journal = p.get("agent_stage_receipts") or {}
    rows = db.execute("""SELECT episode_id,stage,source_hash,receipt FROM workflow_steps WHERE project_id=?
        AND segment_id='' AND stage IN ('assets','relationships')""", (p["id"],))
    for eid,stage,source,raw in rows:
        saved = json.loads(raw)
        rec = saved.get("receipt") or {}
        key = rec.get("run_id")
        if (source == sources.get(eid) and key and journal.get(key) == rec and saved.get("saved") is True
                and isinstance(saved.get("review"), str) and saved["review"].strip()
                and (rec.get("project_id"),rec.get("episode_id"),rec.get("stage")) == (p["id"],eid,stage)):
            receipts[eid,stage] = key
    return receipts


def _episode(p, ep, catalog, characters, memberships, receipts):
    from group_vehicle_asset_policy import look_allows_person

    eid = ep["id"]
    relationships = (p.get("relationships") or {}).get("episodes",{}).get(eid) or {}
    scenes = {s["scene_id"]:s for s in relationships.get("scenes",[])}
    local = {aid for aid,ids in memberships.items() if eid in ids}
    blockers, attention = [], []
    bound_characters = set()

    def issue(kind,stage,**fields):
        blockers.append(dict(kind=kind,stage=stage,**fields))

    def reference(aid, kind, scene_id):
        local.add(aid)
        if (catalog.get(aid) or {}).get("asset_type") != kind:
            issue("invalid_scene_reference","relationships",asset_id=aid,scene_id=scene_id,expected_type=kind)

    if not scenes:
        issue("scene_bindings_missing","relationships")
    if relationships.get("unresolved"):
        issue("unresolved_scene_bindings","relationships",details=relationships["unresolved"])
    for sc,scene in scenes.items():
        for field,kind in (("location_refs","LOCATION"),("prop_refs","PROP")):
            for aid in scene.get(field,[]) or []:
                reference(aid,kind,sc)
        for person in scene.get("people",[]) or []:
            cid = person.get("person_ref")
            reference(cid,"CHARACTER",sc)
            bound_characters.add(cid)
            for aid in person.get("look_refs",[]) or []:
                reference(aid,"LOOK",sc)
                if aid in catalog and not look_allows_person(catalog[aid], cid):
                    issue("look_owner_mismatch","relationships",scene_id=sc,asset_id=aid,person_ref=cid,
                          actual_owner=catalog[aid]["parent_asset_id"])
                usage = ((catalog.get(aid) or {}).get("definition") or {}).get("usage_rules") or {}
                if usage.get("episode_ids") and eid not in usage["episode_ids"]:
                    attention.append({"kind":"look_usage_episode","asset_id":aid,"scene_id":sc,"usage":usage})
            for aid in person.get("location_refs",[]) or []:
                reference(aid,"LOCATION",sc)
    review_assets = local.copy()
    review_characters = bound_characters.intersection(characters)
    cast = {}
    for cid,c in characters.items():
        if any(ev.get("episode_id")==eid for ev in c["evidence"]):
            cast[cid] = c
            if any(ev.get("episode_id")==eid and ev.get("mode")!="mentioned" for ev in c["evidence"]):
                review_characters.add(cid)
            aliases = _names(c["name"],c["aliases"])
            local.update(aid for aid,a in catalog.items() if a["asset_type"]=="CHARACTER" and
                         (aid == cid or aliases.intersection(_asset_names(a))))
    owners = {aid for aid in local if (catalog.get(aid) or {}).get("asset_type")=="CHARACTER"}
    owners.update(catalog[aid]["parent_asset_id"] for aid in local if aid in catalog and catalog[aid]["asset_type"]=="LOOK")
    local.update(aid for aid,a in catalog.items() if aid in owners or a["asset_type"]=="LOOK" and a["parent_asset_id"] in (owners-{None}))
    relevant_assets = {aid:catalog[aid] for aid in sorted(a for a in local if a in catalog)}
    for aid,a in relevant_assets.items():
        if a["asset_type"]=="LOOK" and (catalog.get(a["parent_asset_id"]) or {}).get("asset_type")!="CHARACTER":
            issue("unknown_look_owner","assets",asset_id=aid,actual_owner=a["parent_asset_id"])
        if a["asset_type"]!="CHARACTER":
            continue
        aliases = _asset_names(a)
        matches = [c for c in characters.values() if c["character_id"]==aid or _names(c["name"],c["aliases"]) & aliases]
        for c in matches:
            cid = c["character_id"]
            cast[cid] = c
            names = _names(c["name"],c["aliases"])
            if cid != aid:
                attention.append({"kind":"candidate_identity_match","asset_id":aid,"character_id":cid,
                                  "shared_names":sorted(names & aliases),"asset_tier":a["definition"].get("role_tier"),
                                  "roster_grade":c["grade"]})
                continue
            grade = c["grade"]
            tier = a["definition"].get("role_tier")
            if grade != "UNRESOLVED" and str(tier).upper() != grade:
                issue("role_tier_mismatch","assets",asset_id=aid,character_id=cid,asset_tier=tier,roster_grade=grade)
            if not names & aliases:
                issue("identity_names_disagree","assets",asset_id=aid,character_id=cid,
                      asset_names=sorted(aliases),roster_names=sorted(names))
            elif names != aliases:
                attention.append({"kind":"check_aliases","asset_id":aid,"character_id":cid,
                                  "asset_only":sorted(aliases-names),"roster_only":sorted(names-aliases)})
            modes = {ev.get("mode") for ev in c["evidence"] if ev.get("episode_id")==eid}
            for sc,scene in scenes.items():
                for person in scene.get("people",[]) or []:
                    if (person.get("person_ref")==aid and modes and modes <= {"voice","mentioned"}
                            and person.get("presence_type") not in {"offscreen","mentioned","voice","voice_only"}):
                        attention.append({"kind":"check_scene_presence","scene_id":sc,"character_id":cid,
                                          "observed_modes":sorted(modes)})
    stage_ids = {s:receipts.get((eid,s)) for s in ("assets","relationships")}
    inputs = {"episode_id":eid,"source_hash":hashlib.sha256(ep["text"].encode()).hexdigest(),"stage_receipts":stage_ids,
              "relationships":relationships,"assets":relevant_assets,"characters":cast}
    review_targets = {"scene_ids":sorted(scenes),"asset_ids":sorted(review_assets.intersection(relevant_assets)),
                      "character_ids":sorted(review_characters.intersection(cast))}
    return {"input_hash":_digest(inputs),"episode":ep,"stage_receipts":stage_ids,"scenes":scenes,"assets":relevant_assets,
            "characters":cast,"blockers":blockers,"attention":attention,"review_targets":review_targets}


def _snapshot(p, db, cast):
    catalog = {a["asset_id"]:a for a in map(_asset,p.get("assets",[]))
               if a["asset_type"] != "PROP" or a["definition"].get("independent_image_required") is not False}
    memberships = {}
    for aid,a in catalog.items():
        usage = a["definition"].get("usage_rules") or {}
        ids = set(usage.get("episode_ids") or [])
        for ev in a["evidence"] or []:
            ids.update(re.findall(r"\bEP\d+\b",_json(ev)))
        memberships[aid] = ids
    characters = {c["character_id"]:c for c in cast.get("characters",[])}
    stages = _receipts(p,db)
    episodes = {ep["id"]:_episode(p,ep,catalog,characters,memberships,stages) for ep in p.get("episodes",[])}
    assigned = {aid for ep in episodes.values() for aid in ep["assets"]}
    return episodes,{aid:catalog[aid] for aid in sorted(catalog.keys()-assigned)}


def _current(p, db, cast):
    episodes, unassigned = _snapshot(p,db,cast)
    pid = p["id"]
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='settings'").fetchone():
        rules=[tuple(row) for row in db.execute("""SELECT stage,content FROM settings WHERE project_id=?
               AND stage IN ('assets','relationships') AND content!='' ORDER BY stage""",(pid,))]
        if rules:
            for ep in episodes.values():
                ep["review_rules"]=rules
                ep["input_hash"]=_digest([ep["input_hash"],rules])
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'series_%'")}
    stored,latest = {},set()
    if "series_episode_reviews" in tables:
        wanted = {eid:e["input_hash"] for eid,e in episodes.items()}
        stored = {(eid,h):json.loads(doc) for eid,h,doc in db.execute("""SELECT r.episode_id,r.input_hash,r.document
            FROM json_each(?) j JOIN series_episode_reviews r ON r.project_id=? AND r.episode_id=j.key AND r.input_hash=j.value""",
            (_json(wanted),pid))}
        for doc in stored.values():
            # Re-open only earlier scene findings that treated the continuous source span
            # as a list of depicted actions. A new source-backed check is still required.
            checks = doc.get("checks",{})
            for key,check in list(checks.items()):
                if (key.startswith("scene_ids/") and check.get("outcome")=="needs_repair"
                        and check.get("stage")=="relationships" and not check.get("source_span_rule")
                        and "source_paragraph_ids" in check.get("finding","")
                        and any(word in check["finding"] for word in ("标题","小传","简介"))):
                    del checks[key]
                    doc["status"]="in_progress"
        for eid, rowid in db.execute("SELECT episode_id,max(rowid) FROM series_episode_reviews WHERE project_id=? GROUP BY episode_id",(pid,)):
            latest.add(eid)
            ep=episodes.get(eid)
            if not ep or (eid,ep["input_hash"]) in stored:
                continue
            previous=json.loads(db.execute("SELECT document FROM series_episode_reviews WHERE rowid=?",(rowid,)).fetchone()[0])
            reused={}
            proofs={}
            for key,proof in previous.get("item_proofs",{}).items():
                check=previous["checks"][key]
                if proof.startswith(("item2:","item3:")):
                    calculated=_item_proof(ep,key,p,check,episode_scope=proof.startswith("item3:"))
                else:
                    calculated=_legacy_item_proof(ep,key,p,check)
                if calculated is not None and calculated==proof:
                    reused[key]=check
                    proofs[key]=_item_proof(ep,key,p,check)
            if reused:
                # The evidence is durable in the earlier document. A fresh episode
                # receipt is issued only by save_episode_asset_review.
                stored[eid,ep["input_hash"]]={"checks":reused,"item_proofs":proofs,"status":"in_progress","receipt_id":None}
    missing = {eid:[stage for stage,rec in ep["stage_receipts"].items() if not rec] for eid,ep in episodes.items()}
    missing = {eid:stages for eid,stages in missing.items() if stages}
    reviews, issues = {}, {}
    for eid,ep in episodes.items():
        r = stored.get((eid,ep["input_hash"])) or {}
        findings = [] if eid in missing else ep["blockers"] + [_route_look_binding(ep,v)
                    for v in r.get("checks",{}).values() if v["outcome"]=="needs_repair"]
        if findings:
            issues[eid] = list({_json(f):f for f in findings}.values())
        active_keys={field+"/"+identity for field,ids in ep["review_targets"].items() for identity in ids}
        reviews[eid] = {"status":"needs_repair" if findings else r.get("status","stale" if eid in latest else "pending"),"receipt_id":r.get("receipt_id"),
                        "input_hash":ep["input_hash"],"checked_count":len(active_keys.intersection(r.get("checks",{}))),
                        "item_count":len(active_keys)}
    if "series_catalog_findings" in tables:
        for aid,h,raw in db.execute("SELECT asset_id,asset_hash,document FROM series_catalog_findings WHERE project_id=?",(pid,)):
            if aid in unassigned and _digest(unassigned[aid])==h:
                finding=json.loads(raw)
                if finding["episode_id"] in episodes:
                    issues.setdefault(finding["episode_id"],[]).append(finding)
    pending = [eid for eid,r in reviews.items() if r["status"]!="passed" or eid in issues]
    signature = _digest([[(eid,ep["input_hash"],reviews[eid]["receipt_id"]) for eid,ep in episodes.items()],
                         unassigned,cast.get("source_fingerprint"),cast.get("characters")])
    row = (db.execute("SELECT document FROM series_asset_signatures WHERE project_id=? AND input_hash=?",(pid,signature)).fetchone()
           if "series_asset_signatures" in tables else None)
    ready = bool(cast.get("ready") and episodes and not missing)
    passed = bool(ready and not pending and row)
    report = {"project_id":pid,"ready":ready,"passed":passed,"roster_ready":bool(cast.get("ready")),
              "missing_stage_receipts":missing,"pending_episodes":pending,"issues_by_episode":issues,"episode_reviews":reviews,
              "unassigned_asset_ids":list(unassigned),"signature_input":signature,
              "series_receipt_id":json.loads(row[0])["receipt_id"] if passed else None}
    return report,episodes,unassigned,stored


def status(project, connect):
    cast = _roster(project,connect)
    with closing(connect()) as db, db:
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='series_episode_reviews'").fetchone():
            eids = [ep["id"] for ep in project.get("episodes",[])]
            saved = _receipts(project,db)
            missing = {eid:[s for s in ("assets","relationships") if (eid,s) not in saved] for eid in eids}
            missing = {eid:stages for eid,stages in missing.items() if stages}
            if not cast.get("ready") or len(missing)==len(eids):
                return {"project_id":project["id"],"ready":False,"passed":False,"roster_ready":bool(cast.get("ready")),
                        "missing_stage_receipts":missing,"pending_episodes":eids,"issues_by_episode":{},
                        "episode_reviews":{eid:{"status":"pending","receipt_id":None,"input_hash":None,"checked_count":0} for eid in eids},
                        "unassigned_asset_ids":[],"signature_input":None,"series_receipt_id":None}
        return _current(project,db,cast)[0]


def repair_target(report,episode_id=None):
    """Select one writable stage from the current, signed-roster review."""
    if (not report.get("ready") and not (episode_id and report.get("roster_ready")
            and episode_id not in report.get("missing_stage_receipts",{}))) or report.get("passed"):
        return None
    for stage in ("assets", "relationships"):
        for eid, issues in report.get("issues_by_episode", {}).items():
            if episode_id and episode_id!=eid:
                continue
            rows = [row for row in issues if row.get("stage") == stage]
            if rows:
                return {"episode_id": eid, "stage": stage, "issues": rows}
    return None


def grade_patch(issues):
    """Exact signed identities only. Ambiguous or mixed findings require stage review."""
    rows = []
    for issue in issues:
        aid = issue.get("asset_id")
        grade = issue.get("roster_grade")
        if (issue.get("kind") != "role_tier_mismatch" or not aid or aid != issue.get("character_id")
                or grade not in {"LEAD", "IMPORTANT", "ORDINARY"}):
            return None
        rows.append({"asset_id": aid, "definition": {"role_tier": grade}})
    return {"assets": rows} if rows else None


def character_scope_patch(project,eid,issues):
    """Use original appearance evidence when the review only found omitted scope."""
    if not issues or any(len(row.get("asset_ids") or [])!=1 or "usage_rules.episode_ids" not in row.get("finding","")
                         for row in issues):
        return None
    if __package__:
        from . import series_catalog
    else:
        import series_catalog
    from backend.catalog_scope_evidence import _person_names, person_anchor
    from backend.missing_look import _source_blocks

    sources=series_catalog._sources(project,[eid])
    blocks=_source_blocks(sources)[eid]
    target_ids={row["asset_ids"][0] for row in issues}
    scenes=project["relationships"]["episodes"][eid]["scenes"]
    candidates=[]
    for asset in project["assets"]:
        if asset["asset_id"] not in target_ids:
            continue
        names=_person_names(asset)
        anchors=[]
        for scene in scenes:
            if not any(person["person_ref"]==asset["asset_id"] and person.get("presence_type") in ("visible","offscreen")
                       for person in scene.get("people",[])):
                continue
            source=[blocks[pid] for pid in scene.get("source_paragraph_ids",()) if pid in blocks]
            direct=[row for row in source if row.get("kind") in ("action","dialogue") and person_anchor(row,names)]
            if not direct and any(row.get("kind")=="action" and not row.get("uncertain") and not row.get("analysis_only")
                                  and any(len(name)>=2 and re.search(r"(?<![A-Za-z0-9])"+re.escape(name)+r"(?![A-Za-z0-9])",
                                                                     (row.get("text") or "").casefold()) for name in names)
                                  for row in source):
                direct=[row for row in source if row.get("kind")=="context" and person_anchor(row,names)]
            anchors.extend(f"{eid}:{row['id']}" for row in direct[:1])
        candidates.append({**asset,"evidence":[*(asset.get("evidence") or []),*anchors]})
    updates=series_catalog.character_scope_updates(candidates,sources)
    by_id={row["asset_id"]:row for row in updates}
    if any(eid not in by_id.get(row["asset_ids"][0],{}).get("episode_ids",()) for row in issues):
        return None
    rows=[]
    for asset in project["assets"]:
        update=by_id.get(asset["asset_id"])
        if update:
            usage=_definition(asset).get("usage_rules") or {}
            rows.append({"asset_id":asset["asset_id"],"definition":{"usage_rules":{
                "episode_ids":sorted(set(usage["episode_ids"])|set(update["episode_ids"])),
                "evidence_paragraph_ids":list(dict.fromkeys([*(usage.get("evidence_paragraph_ids") or []),
                                                            *update["evidence_paragraph_ids"]]))}}})
    return {"assets":rows}


def mention_only_cast_gaps(entry, eid, blocks):
    """A title or name uttered by someone else cannot establish a cast gap."""
    from backend.source_evidence_refs import local_evidence_ids

    rows={row["id"]:row for row in blocks}
    removable=[]
    for finding in entry.get("unresolved",[]):
        if not isinstance(finding,dict):
            continue
        target=finding.get("target_ref")
        evidence=finding.get("source_evidence_ids")
        if (finding.get("kind")!="MISSING_CHARACTER" or not isinstance(target,str) or not target.strip()
                or not isinstance(evidence,list) or not evidence):
            continue
        refs=local_evidence_ids(evidence,eid,list(rows))
        if not refs or len(refs)!=len(evidence):
            continue
        pattern=re.escape(target.strip())
        contains=re.compile(r"(?<![A-Za-z0-9])"+pattern+r"(?![A-Za-z0-9])"
                            if target.isascii() else pattern,re.IGNORECASE).search
        if not all(rows[ref].get("kind")=="dialogue" and not rows[ref].get("uncertain")
                   and any(contains(turn.get("spoken_text") or "") for turn in rows[ref].get("source_utterances",[]))
                   for ref in refs):
            continue
        scope={pid for scene in entry["scenes"] if set(refs).intersection(scene.get("source_paragraph_ids",[]))
               for pid in scene.get("source_paragraph_ids",[])}
        if not set(refs)<=scope:
            continue
        for pid in scope:
            block=rows.get(pid)
            if block is None:
                break
            if block.get("kind")=="dialogue" and block.get("source_utterances") and not block.get("uncertain"):
                staging=_json([block.get("speaker"),block.get("source_performance",[]),
                               [t.get("speaker") for t in block["source_utterances"]]])
            else:
                staging=block.get("text") or ""
            if contains(staging):
                break
        else:
            removable.append(finding)
    return removable


def mention_only_relationship_patch(project,eid):
    from backend import native

    entry=project["relationships"]["episodes"][eid]
    if not any(isinstance(finding,dict) and finding.get("kind")=="MISSING_CHARACTER"
               for finding in entry.get("unresolved",[])):
        return None
    source=next(ep["text"] for ep in project["episodes"] if ep["id"]==eid)
    blocks=native.structure(source,project.get("source_projection_policy"))["blocks"]
    removable=mention_only_cast_gaps(entry,eid,blocks)
    if removable:
        return {**entry,"unresolved":[finding for finding in entry["unresolved"] if finding not in removable]}
    return None


def _route_look_binding(ep,check):
    if check.get("stage") not in {"assets","relationships"}:
        return check
    affected=set(check.get("scene_ids") or [])
    candidate_ids=set(check.get("asset_ids") or [])
    if not candidate_ids:
        candidate_ids=set(re.findall(r"[\w-]+",check.get("finding",""),flags=re.ASCII))
    matches=[finding for finding in ep["attention"] if finding["kind"]=="look_usage_episode"
             and finding["asset_id"] in candidate_ids and (not affected or finding["scene_id"] in affected)]
    if matches:
        return {**check,"stage":"relationships","scene_ids":list(dict.fromkeys(f["scene_id"] for f in matches)),
                "binding_look_ids":sorted({f["asset_id"] for f in matches})}
    return check


def check_binding_repair(before, current, eid, payload, issues=()):
    """Keep changes in the source scenes that the candidate actually repairs."""
    from backend import native
    from backend.planning import expand_source_spans
    from backend.source_evidence_refs import local_evidence_ids
    if __package__:
        from .workflow_tools import relationship_entry
    else:
        from workflow_tools import relationship_entry

    payload=relationship_entry(payload,eid)
    original = before["relationships"]["episodes"][eid]
    affected = {scene_id for issue in issues for scene_id in issue.get("scene_ids", [])}
    if any(not issue.get("binding_look_ids") for issue in issues):
        affected.clear()
    pending = payload.get("unresolved", original.get("unresolved", []))
    if not isinstance(pending, list):
        raise ValueError("unresolved 应为数组")
    requested=[finding for issue in issues if issue.get("kind")=="unresolved_scene_bindings"
               for finding in issue.get("details",[])]
    if requested and all(finding in pending for finding in requested):
        raise ValueError("已登记的场次缺项仍未解决。先保存缺失资产或确认可复用的现有引用，再更新实际绑定。")
    resolved = [finding for finding in original.get("unresolved", []) if finding not in pending
                and finding.get("source_evidence_ids") and finding.get("kind") in {
                    "MISSING_LOCATION","MISSING_CHARACTER","MISSING_LOOK","MISSING_GROUP"}]
    if not resolved and not affected:
        return payload
    episode = next(row for row in current["episodes"] if row["id"]==eid)
    sources = native.rows_for({**current,"episodes":[episode]})
    decoded = [{**row,"draft":json.loads(row["draft"])} for row in sources]
    mention_only=mention_only_cast_gaps(original,eid,decoded[0]["draft"]["blocks"])
    resolved=[finding for finding in resolved if finding not in mention_only]
    if not resolved and not affected:
        return payload
    expanded,_ = expand_source_spans({"episodes":{eid:payload}},decoded)
    proposed = expanded["episodes"][eid]["scenes"]
    proposed_by_id = {scene["scene_id"]:scene for scene in proposed}
    allowed_paragraphs = [block["id"] for block in decoded[0]["draft"]["blocks"]]
    catalogs = [{a["asset_id"]:a for a in p["assets"]} for p in (before, current)]
    repaired_scenes = affected
    for finding in resolved:
        anchors = set(local_evidence_ids(finding["source_evidence_ids"],eid,allowed_paragraphs))
        if not anchors:
            raise ValueError("缺项没有本集可核对的原文段号："+_json(finding))
        repaired_scenes.update(scene["scene_id"] for scene in original["scenes"]
                               if anchors.intersection(scene.get("source_paragraph_ids",[])))
        kind = finding.get("kind")
        look_owners = {a["parent_asset_id"] for aid,a in catalogs[1].items() if a.get("asset_type")=="LOOK"
                       and aid in re.findall(r"[A-Za-z0-9_]+",finding.get("description","")) and a.get("parent_asset_id")}

        def bound_assets(scenes, catalog):
            refs = {}
            for scene in scenes:
                covered = anchors.intersection(scene.get("source_paragraph_ids", []))
                if kind == "MISSING_LOCATION":
                    uses = [("", aid) for aid in scene.get("location_refs", [])]
                elif kind in {"MISSING_CHARACTER","MISSING_GROUP"}:
                    uses = [("", person["person_ref"]) for person in scene.get("people", [])]
                else:
                    uses = [(person["person_ref"], aid) for person in scene.get("people", [])
                            if not look_owners or person["person_ref"] in look_owners
                            for aid in person.get("look_refs", [])]
                for owner, aid in uses:
                    if aid in catalog:
                        for paragraph in covered:
                            refs[paragraph, owner, aid] = (_definition(catalog[aid]).get("usage_rules")
                                                            if kind == "MISSING_LOOK" else aid)
            return refs

        old = bound_assets(original["scenes"], catalogs[0])
        new = bound_assets(proposed, catalogs[1])
        if not any(key not in old or value != old[key] for key, value in new.items()):
            raise ValueError("缺少对应段落的实际绑定或造型范围修正，请保留待核项或先补齐资产：" + _json(finding))
    merged = dict(payload)
    merged["scenes"] = []
    for scene in current["relationships"]["episodes"][eid]["scenes"]:
        sid=scene["scene_id"]
        if sid not in repaired_scenes:
            merged["scenes"].append(scene)
            continue
        incoming=proposed_by_id.get(sid)
        if not incoming or incoming.get("source_paragraph_ids")!=scene.get("source_paragraph_ids"):
            raise ValueError("场次返修须保留原有覆盖范围："+sid)
        merged["scenes"].append(incoming)
    return merged


def confirm_bound_look(project, eid, proof):
    """Resolve an existing wardrobe query using the cited scene and locked usage rules."""
    rel = project["relationships"]["episodes"][eid]
    aid = _required(proof.get("asset_id"), "造型编号")
    anchor = _required(proof.get("paragraph_id"), "原文段号")
    source_quote = _required(proof.get("source_quote"), "原文短引")
    usage_quote = _required(proof.get("usage_quote"), "造型适用阶段短引")
    asset = next((a for a in project["assets"] if a["asset_id"]==aid and a["asset_type"]=="LOOK"
                  and a.get("definition_status")=="LOCKED"), None)
    if not asset:
        raise ValueError("需要当前已锁定的造型")
    usage = _definition(asset).get("usage_rules") or {}
    phases = [*(usage.get("phases") or []),usage.get("end_event"),usage.get("start_event")]
    if eid not in (usage.get("episode_ids") or []) or usage_quote not in phases:
        raise ValueError("请引用已锁定造型在本集的完整适用阶段或起止事件")
    ep = next(e for e in project["episodes"] if e["id"]==eid)
    blocks = _source_blocks({"episode":ep},project)
    findings = [f for f in rel.get("unresolved",[]) if f.get("kind")=="MISSING_LOOK"
                and aid in re.findall(r"[A-Za-z0-9_]+",f.get("description",""))
                and anchor in f.get("source_evidence_ids",[])]
    if len(findings)!=1 or source_quote not in blocks.get(anchor,""):
        raise ValueError("原文段号、引文和造型必须对应唯一待核项")
    covered = {k for scene in rel["scenes"] if any(person["person_ref"]==asset["parent_asset_id"]
               and aid in person.get("look_refs",[]) for person in scene.get("people",[]))
               for k in scene.get("source_paragraph_ids",[])}
    if not set(findings[0]["source_evidence_ids"]) <= covered:
        raise ValueError("待核段落尚未全部绑定该人物及造型")
    return {**rel,"unresolved":[f for f in rel["unresolved"] if f!=findings[0]]}


def _required(value,label):
    if not isinstance(value,str) or not value.strip():
        raise ValueError(label+"需要具体文字")
    return value.strip()


SUBJECTS = {"scene_ids":"scenes","asset_ids":"assets","character_ids":"characters"}


def _source_blocks(ep, project):
    if __package__:
        from .verify_readback import native
    else:
        from verify_readback import native
    return {b["id"]:b["text"] for b in native.structure(ep["episode"]["text"],project.get("source_projection_policy"))["blocks"]}


def finding_quote(episode_id,item,finding,source):
    from backend.source_evidence_refs import local_evidence_ids

    refs=finding.get("paragraph_ids",finding.get("paragraph_id"))
    if isinstance(refs,str):
        refs=re.split(r"[,，、;；\s]+",refs.strip())
    paragraphs=local_evidence_ids(refs,episode_id,list(source))
    if item["field"]=="scene_ids":
        scene_scope=set(item["subject"].get("source_paragraph_ids") or ())
        paragraphs=[pid for pid in paragraphs if pid in scene_scope]
    passages=[source[pid] for pid in paragraphs if source[pid].strip()]
    if not passages:
        raise ValueError(f"第 {item['item_index']} 项缺少本集对应范围的原文段号")
    quote=finding.get("quote")
    if quote:
        if not isinstance(quote,str) or not any(quote in text for text in passages):
            raise ValueError(f"第 {item['item_index']} 项短引与指定原文段号不一致")
        return quote
    return passages[0]


def recover_item_findings(connect,pid,rid,batch):
    """Read a rejected group review again only when its frozen inputs still match."""
    with closing(connect()) as db:
        rows=db.execute("""SELECT id,kind,body FROM director_events WHERE project_id=? AND run_id=?
            AND json_extract(body,'$.tool')='record_item_findings' ORDER BY id DESC LIMIT 12""",(pid,rid)).fetchall()
    events=[(event,kind,json.loads(raw)) for event,kind,raw in rows]
    used={body.get("recovered_review_id") for _,_,body in events}
    requested=[(item["field"],item["id"]) for item in batch["items"]]
    for newer,(event,kind,body) in zip(events,events[1:]):
        if (kind!="decision" or event in used or body.get("recovered_review_id")
                or newer[1]!="outcome" or "本集仍未核清角色" not in str(newer[2].get("result",""))):
            continue
        targets=body.get("review_targets",[])
        if len(targets)!=3 or targets[:2]!=[batch["episode_id"],batch["input_hash"]]:
            continue
        original=body.get("args",{}).get("findings",[])
        by_index={item.get("item_index"):item for item in original if isinstance(item,dict)}
        if len(by_index)!=len(original) or set(by_index)!=set(range(1,len(targets[2])+1)):
            continue
        findings_by_target={tuple(key):by_index[i] for i,key in enumerate(targets[2],1)}
        retained=[]
        for i,key in enumerate(requested,1):
            found=findings_by_target.get(key)
            if found is None:
                break
            retained.append({**found,"item_index":i})
        if retained:
            return event,retained
    return None


def _anonymous_group_binding(ep, source_blocks, character):
    from backend.source_evidence_refs import local_evidence_ids

    eid=ep["episode"]["id"]
    evidence=[item for item in character["evidence"] if item.get("episode_id")==eid]
    if character["grade"]!="ORDINARY" or any(item.get("mode")=="voice" for item in evidence):
        return None
    performance={pid for pid,text in source_blocks.items() if any(item.get("mode")=="onscreen"
                 and item.get("quote") and item["quote"] in text for item in evidence)}
    name=character["name"].strip().casefold()
    matches=[]
    for sid,scene in ep["scenes"].items():
        covered=performance.intersection(scene.get("source_paragraph_ids",[]))
        if not covered:
            continue
        for person in scene.get("people",[]):
            asset=ep["assets"].get(person["person_ref"]) or {}
            if (person.get("presence_type")!="visible" or asset.get("asset_type")!="CHARACTER"
                    or asset["name"].strip().casefold()!=name or _definition(asset).get("crowd_reference") is not True):
                continue
            for aid in person.get("look_refs",[]):
                look=ep["assets"].get(aid) or {}
                refs=local_evidence_ids(look.get("evidence"),eid,list(source_blocks))
                if look.get("parent_asset_id")==asset["asset_id"] and covered.intersection(refs):
                    matches.append({"scene_id":sid,"asset_id":asset["asset_id"],"look_id":aid})
    return matches[0] if len(matches)==1 else None


def _episode_evidence(ep, source_blocks, old_checks, items):
    if not isinstance(items,list):
        raise ValueError("checks_json 应为数组")
    checks = dict(old_checks)
    bound={person["person_ref"] for scene in ep["scenes"].values() for person in scene.get("people",[])
           if person.get("presence_type") in {"visible","offscreen"}}
    for item in items:
        if not isinstance(item,dict):
            raise ValueError("核对记录需要对象")
        outcome = item.get("outcome","verified")
        if outcome not in {"verified","needs_repair","nonblocking_uncertainty"}:
            raise ValueError("无效核对结论")
        finding = _required(item.get("finding"),"核对依据")
        quote = _required(item.get("quote"),"原文短引")
        if quote not in ep["episode"]["text"]:
            raise ValueError("短引与本集真实原文不符")
        subjects = {}
        for field, group in SUBJECTS.items():
            ids = item.get(field,[])
            if not isinstance(ids,list) or any(not isinstance(i,str) or i not in ep[group] for i in ids):
                raise ValueError(field+" 包含未读到的编号")
            subjects[field] = sorted(set(ids))
        if len(subjects["scene_ids"])>1:
            raise ValueError("每条原文证据最多对应一场，可一次提交多条")
        if not any(subjects.values()):
            raise ValueError("须关联场次、资产或角色表编号")
        if subjects["scene_ids"]:
            sc = ep["scenes"][subjects["scene_ids"][0]]
            passages = [source_blocks[s] for s in sc.get("source_paragraph_ids",[]) if s in source_blocks]
            if passages and not any(quote in text for text in passages):
                raise ValueError("短引不属于所选场次的原稿段落")
        unresolved=[]
        anonymous_groups={}
        for cid in subjects["character_ids"]:
            character=ep["characters"][cid]
            here=cid in bound and any(row.get("episode_id")==ep["episode"]["id"]
                and row.get("mode") in {"onscreen","voice"} for row in character["evidence"])
            if outcome=="verified" and character["uncertainty"] and not here:
                group=_anonymous_group_binding(ep,source_blocks,character)
                if group:
                    anonymous_groups[cid]=group
                    here=True
            if character["grade"]=="UNRESOLVED" or character["uncertainty"] and not here:
                unresolved.append(cid)
        if unresolved and outcome=="verified":
            raise ValueError("本集仍未核清角色 "+ "、".join(unresolved)+
                             "，请说明为何不影响实际绑定或登记需返修")
        check = {**subjects,"outcome":outcome,"quote":quote,"finding":finding}
        if anonymous_groups:
            check["anonymous_group_bindings"]=anonymous_groups
        if subjects["scene_ids"]:
            check["source_span_rule"]="continuous_span"
        if outcome=="needs_repair":
            stage = item.get("stage")
            if stage not in {"assets","relationships","cast"}:
                raise ValueError("需修正项请登记原阶段 assets、relationships 或 cast")
            check["stage"] = stage
        for field,ids in subjects.items():
            for identity in ids:
                key = field+"/"+identity
                if (checks.get(key) or {}).get("outcome")=="needs_repair" and outcome!="needs_repair":
                    raise ValueError("此前登记的实际问题须在对应原阶段修正后再复核")
                checks[key] = check
    return checks


def _pending(ep, checks):
    return {field:[identity for identity in ids if field+"/"+identity not in checks]
            for field,ids in ep["review_targets"].items()}


def _pending_targets(ep, checks):
    return [(field,identity) for field,ids in _pending(ep,checks).items() for identity in ids]


def _next_item(ep, checks, project):
    pending = _pending_targets(ep, checks)
    if not pending:
        return None
    field,identity = pending[0]
    item = _item_context(ep,field,identity)
    blocks = _source_blocks(ep,project)
    if field=="scene_ids" and item["subject"].get("source_paragraph_ids"):
        blocks = {k:blocks[k] for k in item["subject"]["source_paragraph_ids"] if k in blocks}
    return {**item,"source":blocks}


def _item_context(ep,field,identity):
    subject=ep[SUBJECTS[field]][identity]
    scenes=[sc for sc in ep["scenes"].values() if sc["scene_id"]==identity
            or identity in (sc.get("location_refs") or []) or identity in (sc.get("prop_refs") or [])
            or any((field!="asset_ids" or p.get("presence_type")!="mentioned")
                   and (identity==p.get("person_ref") or identity in (p.get("look_refs") or [])
                        or identity in (p.get("location_refs") or [])) for p in sc.get("people",[]))]
    cast=ep["characters"].get(identity) or ep["characters"].get(subject.get("parent_asset_id"))
    if cast:
        cast={**cast,"evidence":[ev for ev in cast["evidence"] if ev["episode_id"]==ep["episode"]["id"]]}
    return {"field":field,"id":identity,"subject":cast if field=="character_ids" else subject,
            "character":cast if field=="asset_ids" else None,"scene_uses":scenes,
            "attention":[row for row in ep["attention"] if identity in row.values()]}


def _legacy_item_proof(ep,key,project,check):
    field,identity=key.split("/",1)
    if identity not in ep[SUBJECTS[field]]:
        return None
    context=_item_context(ep,field,identity)
    references=set(re.findall(r"[\w-]+",_json([context,check]),flags=re.ASCII))
    linked=[(ref,ep["assets"].get(ref),ep["characters"].get(ref)) for ref in sorted(references)
            if ref in ep["assets"] or ref in ep["characters"]]
    return _digest([context,linked,ep["episode"]["text"],project.get("source_projection_policy"),
                    project.get("visual_style"),project.get("scene_header_policy"),ep.get("review_rules")])


def _proof_asset(asset,eid):
    if not asset or asset.get("asset_type")!="CHARACTER" or asset.get("scope")!="GLOBAL":
        return asset

    def local_evidence(rows):
        return [row for row in rows if not (episodes:=re.findall(r"\bEP\d+\b",_json(row))) or eid in episodes]

    result=dict(asset)
    evidence=asset.get("evidence")
    if isinstance(evidence,list):
        result["evidence"]=local_evidence(evidence)
    definition=asset["definition"]
    usage=definition.get("usage_rules")
    if isinstance(usage,dict):
        scoped=dict(usage)
        if isinstance(scoped.get("episode_ids"),list):
            scoped["episode_ids"]=[item for item in scoped["episode_ids"] if item==eid]
        if isinstance(scoped.get("evidence_paragraph_ids"),list):
            scoped["evidence_paragraph_ids"]=local_evidence(scoped["evidence_paragraph_ids"])
        result["definition"]={**definition,"usage_rules":scoped}
    return result


def _item_proof(ep,key,project,check,*,episode_scope=True):
    field,identity=key.split("/",1)
    if identity not in ep[SUBJECTS[field]]:
        return None
    item=_item_context(ep,field,identity)
    eid=ep["episode"]["id"]
    if episode_scope and field=="asset_ids":
        item["subject"]=_proof_asset(item["subject"],eid)
    # A scene check covers everyone in it. An individual check covers that
    # subject's own use, not the designs of everyone sharing the scene.
    dependencies={identity}
    if field=="scene_ids":
        dependencies.update(re.findall(r"[\w-]+",_json(item["subject"]),flags=re.ASCII))
    else:
        usages=[]
        for scene in item["scene_uses"]:
            people=[person for person in scene.get("people",[]) if identity==person.get("person_ref")
                    or identity in (person.get("look_refs") or []) or identity in (person.get("location_refs") or [])]
            usages.append({k:v for k,v in scene.items() if k not in ("people","prop_refs")}|{"people":people})
        item["scene_uses"]=usages
        parent=item["subject"].get("parent_asset_id")
        if parent:
            dependencies.add(parent)
    # Jointly recorded findings and explicit cross-references remain dependencies.
    dependencies.update(re.findall(r"[\w-]+",_json(check),flags=re.ASCII))
    linked=[(ref,_proof_asset(ep["assets"].get(ref),eid) if episode_scope else ep["assets"].get(ref),
             ep["characters"].get(ref),ep["scenes"].get(ref))
            for ref in sorted(dependencies) if ref in ep["assets"] or ref in ep["characters"] or ref in ep["scenes"]]
    prefix="item3:" if episode_scope else "item2:"
    return prefix+_digest([item,linked,ep["episode"]["text"],project.get("source_projection_policy"),
                           project.get("visual_style"),project.get("scene_header_policy"),ep.get("review_rules")])


def upgrade_item_proofs(project,connect):
    """Index existing reviews only while their original episode inputs still match."""
    with closing(connect()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='series_episode_reviews'").fetchone():
            return
        cast=_roster(project,connect)
        _,episodes,_,_=_current(project,db,cast)
        for eid,ep in episodes.items():
            database_key=(project["id"],eid,ep["input_hash"])
            row=db.execute("SELECT document FROM series_episode_reviews WHERE project_id=? AND episode_id=? AND input_hash=?",database_key).fetchone()
            if not row:
                continue
            doc=json.loads(row[0])
            proofs=doc.setdefault("item_proofs",{})
            upgraded={}
            for key,check in doc["checks"].items():
                proof=proofs.get(key,"")
                if proof.startswith("item3:"):
                    continue
                old=(_item_proof(ep,key,project,check,episode_scope=False) if proof.startswith("item2:")
                     else _legacy_item_proof(ep,key,project,check))
                if not proof or old==proof:
                    upgraded[key]=_item_proof(ep,key,project,check)
            if upgraded:
                proofs.update(upgraded)
                db.execute("UPDATE series_episode_reviews SET document=? WHERE project_id=? AND episode_id=? AND input_hash=?",(_json(doc),*database_key))


def _continuity(episodes):
    rows=[]
    for eid,ep in episodes.items():
        for cid,c in ep["characters"].items():
            names = _names(c["name"],c["aliases"])
            matches = {aid:a for aid,a in ep["assets"].items() if a["asset_type"]=="CHARACTER" and
                       (aid==cid or _asset_names(a) & names)}
            uses = [{"scene_id":sid,"person_ref":person["person_ref"],"presence_type":person.get("presence_type"),
                     "look_refs":person.get("look_refs",[])}
                    for sid,sc in ep["scenes"].items() for person in sc.get("people",[]) if person.get("person_ref") in matches]
            rows.append({"character_id":cid,"name":c["name"],"grade":c["grade"],"aliases":c["aliases"],"episode_id":eid,
                         "source_modes":sorted({v["mode"] for v in c["evidence"] if v["episode_id"]==eid}),
                         "character_assets":[{"asset_id":aid,"name":a["name"],"same_id":cid==aid,"role_tier":a["definition"].get("role_tier")}
                                             for aid,a in matches.items()],"scene_uses":uses})
    return sorted(rows,key=lambda r:(r["character_id"],r["episode_id"]))


def tools_for(pid, *, project, connect, run_id):
    @contextmanager
    def inspect(write=False,eid=None):
        p = project(pid)
        if p.get("id") != pid:
            raise ValueError("项目不匹配")
        cast = _roster(p,connect)
        with closing(connect()) as db, db:
            if write:
                _schema(db)
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            result = _current(p,db,cast)
            if not result[0]["ready"] and not (eid in result[1] and result[0]["roster_ready"]
                    and eid not in result[0]["missing_stage_receipts"]):
                raise ValueError("请先签核角色表，并补齐全部集有效的资产与场次回执 "+_json(result[0]["missing_stage_receipts"]))
            yield db,p,*result

    def episode(episodes,eid):
        if eid not in episodes:
            raise ValueError("本项目没有该集")
        return episodes[eid]

    def page(rows,offset,limit):
        if offset<0 or not 1<=limit<=20:
            raise ValueError("页偏移须非负，每页 1—20 条")
        return {"rows":rows[offset:offset+limit],"total":len(rows),"next_offset":offset+limit if offset+limit<len(rows) else None}

    @tool
    def read_series_review_episode(episode_id:str,reason:str,section:str="overview",offset:int=0,limit:int=3) -> str:
        """读取本集真实全剧资产复核材料。overview 给 input_hash 和待核编号，next_batch 给下一批待核项和本集原文；source、scenes、assets、roster、attention 或 checks 按条分页。"""
        with inspect(eid=episode_id) as (_,p,report,episodes,_,stored):
            ep = episode(episodes,episode_id)
            h = ep["input_hash"]
            checks = stored.get((episode_id,h),{}).get("checks",{})
            if section=="next_item":
                return _json({"episode_id":episode_id,"input_hash":h,"item":_next_item(ep,checks,p)})
            if section=="next_batch":
                if not 1<=limit<=20:
                    raise ValueError("每次读取 1–20 项")
                targets = _pending_targets(ep,checks)[:limit]
                return _json({"episode_id":episode_id,"input_hash":h,
                              "items":[{"item_index":index,**_item_context(ep,field,identity)}
                                       for index,(field,identity) in enumerate(targets,1)],
                              "source":_source_blocks(ep,p) if targets else {}})
            if section=="overview":
                return _json({"episode_id":episode_id,"input_hash":h,"pending":_pending(ep,checks),"blockers":ep["blockers"],
                              "attention_count":len(ep["attention"]),"review":report["episode_reviews"][episode_id]})
            if section=="source":
                rows = [{"paragraph_id":k,"text":v} for k,v in _source_blocks(ep,p).items()]
            elif section=="roster":
                rows = [{**c,"evidence":[ev for ev in c["evidence"] if ev["episode_id"]==episode_id]}
                        for c in ep["characters"].values()]
            elif section in {"scenes","assets"}:
                rows = list(ep[section].values())
            elif section=="attention":
                rows = ep["blockers"] + ep["attention"]
            elif section=="checks":
                rows = list({_json(c):c for c in checks.values()}.values())
            else:
                raise ValueError("未知复核材料类别")
            return _json({"episode_id":episode_id,"input_hash":h,"section":section,**page(rows,offset,limit)})

    @tool
    def save_episode_asset_review(episode_id:str,input_hash:str,checks_json:str,reason:str,complete:bool=True,
                                 pending_key:str="",pending_keys:list[str]|None=None) -> str:
        """分批保存本集实际复核。checks_json 是数组，每条含 scene_ids(最多1场)、asset_ids、character_ids、原文短引 quote、具体 finding、outcome(verified/needs_repair/nonblocking_uncertainty)。有问题填 stage=assets/relationships/cast。可一条关联同场多项。"""
        reason = _required(reason,"复核说明")
        with inspect(True,episode_id) as (db,p,_,episodes,_,stored):
            ep = episode(episodes,episode_id)
            if input_hash!=ep["input_hash"]:
                raise ValueError("复核输入已变化，请重新读取当前集")
            old = stored.get((episode_id,input_hash),{})
            items = json.loads(checks_json)
            saved_checks = old.get("checks",{})
            if pending_keys:
                targets = [field+"/"+identity for field,identity in _pending_targets(ep,saved_checks)[:len(pending_keys)]]
                submitted = ([field+"/"+identity for item in items for field in SUBJECTS for identity in item.get(field,[])]
                             if isinstance(items,list) and all(isinstance(item,dict) for item in items) else [])
                if pending_keys!=targets or pending_keys!=submitted or len(items)!=len(pending_keys):
                    raise ValueError("当前待核批次或返回范围已变化，请刷新本集待核项")
            if pending_key:
                if pending_key in saved_checks:
                    return _json({"status":old["status"],"receipt_id":old["receipt_id"],"already_saved":True})
                next_key = next((field+"/"+ident for field,ids in _pending(ep,saved_checks).items() for ident in ids),None)
                if (pending_key != next_key or not isinstance(items,list) or len(items)!=1 or not isinstance(items[0],dict)
                        or [field+"/"+i for field in SUBJECTS for i in items[0].get(field,[])] != [pending_key]):
                    raise ValueError("当前待核项已变化，请读取下一项。")
            checks = _episode_evidence(ep,_source_blocks(ep,p),saved_checks,items)
            remaining = _pending(ep,checks)
            issues = ep["blockers"]+[c for c in checks.values() if c["outcome"]=="needs_repair"]
            status = ("needs_repair" if issues else "passed" if complete and checks and not any(remaining.values()) else "in_progress")
            if old.get("checks")==checks and (old.get("status")==status or old.get("status")=="passed" and status=="in_progress"):
                status=old["status"]
                return _json({"status":status,"pending":remaining,"receipt_id":old["receipt_id"]})
            proofs={k:v for k,v in old.get("item_proofs",{}).items() if k in checks and checks[k]==saved_checks.get(k)}
            for key,check in checks.items():
                if key not in proofs or not proofs[key].startswith("item3:"):
                    proofs[key]=_item_proof(ep,key,p,check)
            doc={"status":status,"receipt_id":uuid.uuid4().hex,"run_id":run_id,"reason":reason,"checks":checks,"item_proofs":proofs,
                 "episode_id":episode_id,"input_hash":input_hash,"stage_receipts":ep["stage_receipts"]}
            db.execute("INSERT OR REPLACE INTO series_episode_reviews VALUES(?,?,?,?)",(pid,episode_id,input_hash,_json(doc)))
            return _json({"status":status,"pending":remaining,"receipt_id":doc["receipt_id"],"issues":len(issues)})

    @tool
    def read_series_review_catalog(reason:str,section:str="overview",offset:int=0,limit:int=3) -> str:
        """读取跨集签核依据。overview 返回签核哈希和未归属资产；continuity 按同一角色逐集列出等级、画内外及真实造型；unassigned 查看未归属资产；episodes 看逐集回执与问题。"""
        with inspect() as (_,_,r,episodes,unassigned,_):
            if section=="overview":
                return _json({k:r[k] for k in ("signature_input","pending_episodes","unassigned_asset_ids","series_receipt_id")})
            if section=="episodes":
                rows = [{"episode_id":eid,**review,"issues":r["issues_by_episode"].get(eid,[])} for eid,review in r["episode_reviews"].items()]
            elif section=="unassigned":
                rows = list(unassigned.values())
            elif section=="continuity":
                rows = _continuity(episodes)
            else:
                raise ValueError("未知全剧核对类别")
            return _json({"signature_input":r["signature_input"],**page(rows,offset,limit)})

    @tool
    def sign_series_asset_review(input_hash:str,reason:str,unassigned_checks_json:str="[]") -> str:
        """逐集证据齐备后核对跨集等级、造型与场次并签署。未归属资产逐项填 [{asset_id,episode_id,quote,finding}]；可设置 outcome=needs_repair 记录未解决的问题，返回对应原阶段。"""
        reason = _required(reason,"全剧核对结论")
        with inspect(True) as (db,p,r,episodes,unassigned,_):
            if input_hash!=r["signature_input"] or r["pending_episodes"]:
                raise ValueError("仍有未复核或需修改的集，或当前签核输入已变化 "+_json(r["pending_episodes"]))
            supplied=json.loads(unassigned_checks_json)
            if r["passed"] and not supplied:
                return _json({"passed":True,"receipt_id":r["series_receipt_id"]})
            if (not isinstance(supplied,list) or any(not isinstance(c,dict) for c in supplied)
                    or len(supplied)!=len(unassigned) or {c.get("asset_id") for c in supplied}!=set(unassigned)):
                raise ValueError("请逐项核对仍未归属具体场次或集的资产")
            issues=[]
            for check in supplied:
                ep = episode(episodes,check.get("episode_id"))
                if _required(check.get("quote"),"原稿短引") not in ep["episode"]["text"]:
                    raise ValueError("未归属资产的依据与原稿不符")
                _required(check.get("finding"),"未归属原因")
                outcome=check.get("outcome","verified")
                if outcome not in {"verified","needs_repair"}:
                    raise ValueError("未归属资产需要 verified 或 needs_repair 的结论")
                if outcome=="needs_repair":
                    issues.append({**check,"stage":"assets","kind":"unassigned_asset_needs_repair","run_id":run_id})
            if issues:
                for finding in issues:
                    aid=finding["asset_id"]
                    db.execute("INSERT OR REPLACE INTO series_catalog_findings VALUES(?,?,?,?)",
                               (pid,aid,_digest(unassigned[aid]),_json(finding)))
                return _json({"passed":False,"issues":issues})
            if r["passed"]:
                return _json({"passed":True,"receipt_id":r["series_receipt_id"]})
            doc = {"receipt_id":uuid.uuid4().hex,"run_id":run_id,"input_hash":input_hash,"reason":reason,
                   "episode_receipts":{eid:d["receipt_id"] for eid,d in r["episode_reviews"].items()},"unassigned_checks":supplied}
            db.execute("INSERT INTO series_asset_signatures VALUES(?,?,?)",(p["id"],input_hash,_json(doc)))
            return _json({"passed":True,"receipt_id":doc["receipt_id"],"episode_receipts":doc["episode_receipts"]})

    return [read_series_review_episode,save_episode_asset_review,read_series_review_catalog,sign_series_asset_review]
