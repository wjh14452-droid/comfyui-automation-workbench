"""Find comparable catalog identities; consolidate only an unused, evidenced mention."""
import json
import re
import sqlite3
import unicodedata
from contextlib import closing
from itertools import combinations
from typing import Literal

from langchain_core.tools import tool


def _norm(text):
    return " ".join(unicodedata.normalize("NFKC",text).casefold().split())


def _names(asset):
    definition=asset.get("definition") or {}
    if isinstance(definition,str):
        definition=json.loads(definition)
    aliases=definition.get("aliases") or []
    values=[asset.get("name"),definition.get("source_name"),*(aliases if isinstance(aliases,list) else [])]
    return {_norm(v) for v in values if isinstance(v,str) and v.strip()}


def _overlap(left,right):
    return bool(left & right) or any(len(a)>=2 and re.search(r"[\u3400-\u9fff]",a) and a in b
                                      for a in left for b in right)


def _linked(project,aid):
    if any(r.get('keep')==aid for r in project.get('agent_asset_merges',{}).values()):
        return True
    # Exact tokens also catch keys in asset-prompt maps and IDs embedded in shot directions.
    token=re.compile(r"(?<![A-Za-z0-9_])"+re.escape(aid)+r"(?![A-Za-z0-9_])")
    current={k:v for k,v in project.items() if k not in ("assets","agent_asset_merges","agent_stage_receipts")}
    current["assets"]=[a for a in project["assets"] if a["asset_id"]!=aid]
    return bool(token.search(json.dumps(current,ensure_ascii=False)))


def _mention_proof(project,canonical,extra,roster):
    keep=canonical["asset_id"]
    if canonical["asset_type"]!="CHARACTER" or not roster.get("ready"):
        return None
    people=roster.get("characters",[])
    person=next((c for c in people if c["character_id"]==keep),None)
    if not person or any(c["character_id"]==extra["asset_id"] for c in people):
        return None
    # Preserve independent designs and evidence for review. This narrowly
    # handles a placeholder explicitly recording a mention of an existing identity.
    if any(extra.get(k) for k in set(extra)-{"asset_id","asset_type","name","scope","description"}):
        return None
    note=extra.get("description") or ""
    denotes_existing=any(w in note for w in ("不新增人物身份","沿用原人物","沿用原角色","同一人物","同一个人","同一角色","同一人"))
    mention_only=any(w in note for w in ("仅提及","仅被提及","仅在对白","只在对白","回忆所指","仅被回顾"))
    if not (denotes_existing and mention_only):
        return None
    label=extra.get("name","")+" "+note
    if not any(name in _norm(note) for name in _names(canonical)) or any(
            word in label for word in ("另一个","另一名","不同人","并非","不是","待核","可能")):
        return None
    mentioned=set(re.findall(r"\bEP\d+",note,flags=re.ASCII))
    if not mentioned or _linked(project,extra["asset_id"]):
        return None
    texts={e["id"]:e["text"] for e in project["episodes"]}
    scenes=(project.get("relationships") or {}).get("episodes",{})
    evidence=[]
    for ev in person.get("evidence",[]):
        eid,mode=ev["episode_id"],ev["mode"]
        if mode not in ("mentioned","onscreen") or not ev.get("quote") or ev["quote"] not in texts.get(eid,""):
            continue
        uses=[p for s in scenes.get(eid,{}).get("scenes",[]) for p in s.get("people",[]) if p.get("person_ref")==keep]
        if mode=="mentioned" and eid in mentioned and uses and all(
                u.get("presence_type")=="mentioned" and not u.get("look_refs") for u in uses):
            evidence.append({"episode":eid,"mode":mode,"quote":ev["quote"]})
        if mode=="onscreen" and eid not in mentioned and any(u.get("presence_type")=="visible" for u in uses):
            evidence.append({"episode":eid,"mode":mode,"quote":ev["quote"]})
    if {e["episode"] for e in evidence if e["mode"]=="mentioned"}==mentioned and any(e["mode"]=="onscreen" for e in evidence):
        return evidence
    return None


def candidates(project,roster):
    assets=project.get("assets",[])
    names={a["asset_id"]:_names(a) for a in assets}
    pairs=[]
    for a,b in combinations(assets,2):
        if a["asset_type"]!=b["asset_type"] or a.get("parent_asset_id")!=b.get("parent_asset_id"):
            continue
        x,y=names[a["asset_id"]],names[b["asset_id"]]
        if _overlap(x,y) or _overlap(y,x):
            pairs.append((a,b))
    counts={}
    for pair in pairs:
        for a in pair:
            counts[a["asset_id"]]=counts.get(a["asset_id"],0)+1
    found=[]
    for a,b in pairs:
        row={"ids":[a["asset_id"],b["asset_id"]],"names":[a["name"],b["name"]],"type":a["asset_type"],"status":"needs_review"}
        for keep,extra in ((a,b),(b,a)):
            if counts[extra["asset_id"]]!=1:
                continue
            evidence=_mention_proof(project,keep,extra,roster)
            if evidence:
                row.update(status="same_mention",keep=keep["asset_id"],duplicate=extra["asset_id"],evidence=evidence)
                break
            if (a['asset_type'] in ('LOOK','LOCATION','PROP') and keep.get('evidence')
                    and keep.get('definition') and not _linked(project,extra['asset_id'])
                    and {k:v for k,v in keep.items() if k!='asset_id'}=={k:v for k,v in extra.items() if k!='asset_id'}):
                row.update(status="identical_asset",keep=keep['asset_id'],duplicate=extra['asset_id'])
                break
        found.append(row)
    return found


def guard_ids(project,ids):
    for aid in ids:
        merged=project.get("agent_asset_merges",{}).get(aid)
        if merged:
            raise ValueError(f"{aid} 已归入 {merged['keep']}，请沿用现有人物或资产编号。")


def merge(pid,keep,duplicate,version,connect):
    if __package__:
        from . import series_cast,stage_writer
    else:
        import series_cast,stage_writer
    engine=stage_writer._engine()
    store=engine.store
    with store.project_write(pid):
        p=store.project(pid)
        receipts=p.get("agent_asset_merges",{})
        if duplicate in receipts and receipts[duplicate]["keep"]==keep:
            return receipts[duplicate]
        store.expected(p,{"expected_version":version})
        roster=series_cast.roster(p,connect)
        match=next((c for c in candidates(p,roster) if c.get("keep")==keep and c.get("duplicate")==duplicate),None)
        if not match:
            raise ValueError("尚无唯一的原稿、签核人物及场次依据，保留两条资料待核。")
        with closing(connect()) as db:
            for table in ("reference_mapping_receipts","reference_library_searches","series_catalog_findings"):
                if db.execute("SELECT 1 FROM sqlite_master WHERE name=?",(table,)).fetchone() and db.execute(
                        f"SELECT 1 FROM {table} WHERE project_id=? AND asset_id=? LIMIT 1",(pid,duplicate)).fetchone():
                    raise ValueError("该编号已有独立映射或检查记录，保留待核。")
        if store.connection.execute("SELECT 1 FROM jobs WHERE project_id=? AND instr(document,?)>0 LIMIT 1",(pid,duplicate)).fetchone():
            raise ValueError("该编号已有任务引用，保留待核。")
        assets=p["assets"]
        archived=next(a for a in assets if a["asset_id"]==duplicate)
        store.checkpoint(p,"agent:merge_mentioned_identity" if match['type']=='CHARACTER' else "agent:merge_identical_asset")
        engine._apply_fields(p,{"assets":[a for a in assets if a["asset_id"]!=duplicate]})
        receipt={**match,"old_record":archived,"version":p["version"]}
        p.setdefault("agent_asset_merges",{})[duplicate]=receipt
        store.save()
        return receipt


def tools_for(pid,project,connect):
    if __package__:
        from . import series_cast
    else:
        import series_cast
    @tool
    def inspect_duplicate_assets(kind:Literal['CHARACTER','LOOK','LOCATION','PROP','ALL']='ALL') -> str:
        """检查当前项目的人物、造型、场景和道具是否重名或近名，返回原稿支持的身份关联及待核候选。"""
        p=project(pid)
        pairs=candidates(p,series_cast.roster(p,connect))
        return json.dumps({"version":p["version"],"pairs":[r for r in pairs if kind in ('ALL',r['type'])]},ensure_ascii=False)
    @tool
    def merge_mentioned_identity(keep:str,duplicate:str,expected_version:int) -> str:
        """将有原稿依据的重复提及归入原人物，或合并资料和来源完全相同的无引用资产副条目。"""
        return json.dumps(merge(pid,keep,duplicate,expected_version,connect),ensure_ascii=False)
    return [inspect_duplicate_assets,merge_mentioned_identity]


_SUBJECT=re.compile(r'人物|角色|资产|道具|造型|场景')
_KINDS={'人物':'CHARACTER','角色':'CHARACTER','造型':'LOOK','道具':'PROP','场景':'LOCATION'}
_CONFIRM=re.compile(r'(?:请|可以|确认|同意|帮我|就)*合并(?:刚才(?:查到|找到|列出)的)?(?:这(?:两条|一组|组|两项))?(?:重复的?)?(?:人物|角色|资产|道具|造型|场景|记录)?(?:[“「]([^”」]+)[”」])?')


def chat_intent(text):
    text=text.strip(' 。！!')
    if _CONFIRM.fullmatch(text):return 'merge'
    if ('查重' in text or re.search(r'重复|重名|同名',text) and _SUBJECT.search(text)) and not re.search(r'不用查|不要查|别查',text):
        return 'scan'
    return None


def saved_project(pid):
    if __package__:
        from .isolated_paths import PROJECT_DATA
    else:
        from isolated_paths import PROJECT_DATA
    from backend.store import FlowError
    database = (PROJECT_DATA/'r52.sqlite3').as_uri()+'?mode=ro'
    with closing(sqlite3.connect(database,uri=True,timeout=5)) as db:
        row = db.execute('SELECT document FROM projects WHERE id=?',(pid,)).fetchone()
    if row:
        snapshot = json.loads(row[0])
        if not snapshot.get('deleted_at'):
            return snapshot
    raise FlowError('NOT_FOUND','项目不存在。',404)


def chat_reply(pid,rid,text,intent,connect,model):
    with closing(connect()) as db:
        chat=db.execute('SELECT chat_id FROM runs WHERE project_id=? AND id=?',(pid,rid)).fetchone()[0]
    if intent=='scan':
        inspect,_=tools_for(pid,saved_project,connect)
        choice=model().bind_tools([inspect],tool_choice=inspect.name).invoke([
            ('system','选择本次查重的资产类型。人物或角色用 CHARACTER，造型用 LOOK，地点用 LOCATION，道具用 PROP；多类或未限定用 ALL。'),
            ('user',text)])
        calls=choice.tool_calls
        explicit={_KINDS[w] for w in _KINDS if w in text}
        kind='ALL' if len(explicit)>1 else next(iter(explicit),None)
        if kind is None and len(calls)==1 and calls[0]['name']==inspect.name:
            kind=calls[0]['args'].get('kind')
        result=json.loads(inspect.invoke({'kind':kind if kind in ('CHARACTER','LOOK','LOCATION','PROP') else 'ALL'}))
        rows=result['pairs']
        with closing(connect()) as db,db:
            db.execute('INSERT OR REPLACE INTO duplicate_chat_scans(project_id,chat_id,version,pairs) VALUES(?,?,?,?)',
                       (pid,chat,result['version'],json.dumps(rows,ensure_ascii=False)))
        if not rows:return '查完了，没找到重复记录。'
        lines=[]
        for r in rows:
            names=' 和 '.join('“'+n+'”' for n in r['names'])
            if r['status']=='same_mention':
                appearances={int(e['episode'][2:]) for e in r['evidence'] if e['mode']=='onscreen'}
                mentions={int(e['episode'][2:]) for e in r['evidence'] if e['mode']=='mentioned'}
                fmt=lambda nums:'、'.join('第'+str(n)+'集' for n in sorted(nums))
                lines.append(f'{names}是同一个人。{fmt(appearances)}出镜，{fmt(mentions)}只被提到。')
            elif r['status']=='identical_asset':
                lines.append(f'{names}的资料和来源一致，可以合并。')
            else:
                lines.append(f'{names}名字相近，还要核对。')
        if any(r.get('keep') for r in rows):
            lines.append('要合并已核实的记录，可以回复“确认合并”。' if sum(bool(r.get('keep')) for r in rows)==1
                         else '请指定一组，例如回复：确认合并“名称”。')
        return '\n'.join(lines)
    with closing(connect()) as db:
        saved=db.execute('SELECT version,pairs FROM duplicate_chat_scans WHERE project_id=? AND chat_id=?',(pid,chat)).fetchone()
    if not saved:return '先查一下这个项目的重复记录，我会列出可以合并的条目。'
    target=_CONFIRM.fullmatch(text.strip(' 。！!'))[1]
    rows=[r for r in json.loads(saved[1]) if r.get('keep') and (not target or target in r['names'])]
    if not rows:return '这次查重里没有可以这样合并的记录。'
    if len(rows)!=1:return '有多组可以合并，请用引号告诉我要合并的名称。'
    row=rows[0]
    from backend.store import FlowError
    try:
        receipt=merge(pid,row['keep'],row['duplicate'],saved[0],connect)
    except ValueError as exc:
        return str(exc)
    except FlowError as exc:
        if exc.code=='VERSION_CONFLICT':
            return '项目刚刚改过，请重新查一次重复记录。'
        raise
    current=saved_project(pid)
    if current.get('agent_asset_merges',{}).get(row['duplicate'])!=receipt:
        raise RuntimeError('合并回执读回失败')
    return '已合并并读回。'+' 和 '.join('“'+n+'”' for n in row['names'])+'现在共用一条记录。'
