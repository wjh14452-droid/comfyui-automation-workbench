"""Source-backed character observations and the Agent's approved series cast."""
import hashlib
import json
import re
import sqlite3
import uuid
from collections import Counter
from contextlib import closing, contextmanager
from functools import lru_cache

from langchain_core.tools import tool

if __package__:
    from . import library_images
else:
    import library_images

PAGE_CHARS = 2400
PAGE_PARAGRAPHS = 28
SERIES_IDENTITY_PAGE_ROWS = 32
SERIES_IDENTITY_PAGE_CHARS = 10000
GRADES = {'LEAD', 'IMPORTANT', 'ORDINARY', 'UNRESOLVED'}
MODES = {'onscreen', 'voice', 'mentioned', 'uncertain'}
SCHEMA = """
CREATE TABLE IF NOT EXISTS series_cast_pages(
 pid TEXT, eid TEXT, source_hash TEXT, page INTEGER, ticket TEXT NOT NULL, complete INTEGER NOT NULL,
 run_id TEXT, PRIMARY KEY(pid,eid,source_hash,page));
CREATE TABLE IF NOT EXISTS series_cast_observations(
 pid TEXT, eid TEXT, source_hash TEXT, observation_id TEXT, page INTEGER, document TEXT NOT NULL,
 run_id TEXT, PRIMARY KEY(pid,eid,source_hash,observation_id));
CREATE TABLE IF NOT EXISTS series_cast_characters(
 pid TEXT, fingerprint TEXT, character_id TEXT, document TEXT NOT NULL, run_id TEXT,
 PRIMARY KEY(pid,fingerprint,character_id));
CREATE TABLE IF NOT EXISTS series_cast_assignments(
 pid TEXT, fingerprint TEXT, observation_id TEXT, character_id TEXT NOT NULL,
 PRIMARY KEY(pid,fingerprint,observation_id));
CREATE TABLE IF NOT EXISTS series_cast_approvals(
 pid TEXT, fingerprint TEXT, run_id TEXT, reason TEXT NOT NULL,
 PRIMARY KEY(pid,fingerprint));
CREATE TABLE IF NOT EXISTS series_cast_corrections(
 id INTEGER PRIMARY KEY,pid TEXT,fingerprint TEXT,run_id TEXT,kind TEXT,document TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS series_cast_selections(
 pid TEXT,fingerprint TEXT,selection_id TEXT,document TEXT NOT NULL,run_id TEXT,
 PRIMARY KEY(pid,fingerprint,selection_id));
CREATE TABLE IF NOT EXISTS series_cast_grade_views(
 pid TEXT,fingerprint TEXT,review_id TEXT,document TEXT NOT NULL,run_id TEXT,
 PRIMARY KEY(pid,fingerprint,review_id));
CREATE TABLE IF NOT EXISTS series_cast_final_grades(
 pid TEXT,fingerprint TEXT,character_id TEXT,input_hash TEXT,document TEXT NOT NULL,run_id TEXT,
 PRIMARY KEY(pid,fingerprint,character_id,input_hash));
CREATE TABLE IF NOT EXISTS series_cast_grade_submissions(
 id INTEGER PRIMARY KEY,pid TEXT,fingerprint TEXT,character_id TEXT,input_hash TEXT,review_id TEXT,
 run_id TEXT,observed_modes TEXT NOT NULL,document TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS series_cast_final_signatures(
 id INTEGER PRIMARY KEY,pid TEXT,fingerprint TEXT,grade_digest TEXT,active INTEGER NOT NULL,run_id TEXT,reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS series_cast_legacy_rosters(
 pid TEXT,fingerprint TEXT,document TEXT NOT NULL,PRIMARY KEY(pid,fingerprint));
"""


def _json(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


@contextmanager
def _db(connect, write=False):
    with closing(connect()) as db, db:
        db.row_factory = sqlite3.Row
        if write:
            db.executescript(SCHEMA)
            db.execute('BEGIN IMMEDIATE')
        else:
            db.execute('BEGIN')
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='series_cast_pages'").fetchone():
                yield None
                return
        yield db


def _pages(source):
    pages, page, chars = [], [], 0
    for number, paragraph in enumerate(source.splitlines(keepends=True),1):
        for start in range(0,len(paragraph),PAGE_CHARS):
            fragment = paragraph[start:start+PAGE_CHARS]
            if page and (chars+len(fragment)>PAGE_CHARS or len(page)>=PAGE_PARAGRAPHS):
                pages.append(page)
                page, chars = [], 0
            page.append({'anchor':f'P{number:04d}', 'start':start, 'text':fragment})
            chars += len(fragment)
    if page:
        pages.append(page)
    return pages


def _scope(project):
    pid = project['id']
    episodes = {}
    for item in project.get('episodes',[]):
        eid, source = item['id'], item['text']
        if eid in episodes:
            raise ValueError('原稿中的集编号重复')
        episodes[eid] = (_digest(source), _pages(source))
    fingerprint = _digest(_json([[eid,source_hash] for eid,(source_hash,_) in episodes.items()]))
    # The exact imported series is the review boundary. An episode from another
    # edition must never mutate an earlier edition's signed observations.
    episodes = {eid:(_digest(_json([fingerprint,source_hash])),pages)
                for eid,(source_hash,pages) in episodes.items()}
    return pid, fingerprint, bool(project.get('draft',{}).get('confirmed')), episodes


def _state(scope, db, *, preserve_legacy=False):
    pid, fingerprint, confirmed, episodes = scope
    summaries, observed, total = [], {}, 0
    for eid,(source_hash,pages) in episodes.items():
        binding = (pid,eid,source_hash)
        served, complete = set(), set()
        per_page = Counter()
        if db is not None:
            for page,done in db.execute('SELECT page,complete FROM series_cast_pages WHERE pid=? AND eid=? AND source_hash=?',binding):
                served.add(page)
                if done:
                    complete.add(page)
            for key,doc,page in db.execute('SELECT observation_id,document,page FROM series_cast_observations WHERE pid=? AND eid=? AND source_hash=? ORDER BY page,rowid',binding):
                observed[key] = json.loads(doc)
                per_page[page] += 1
        count = len(observed)-total
        total = len(observed)
        required = set(range(1,len(pages)+1))
        summaries.append({'episode_id':eid,'page_count':len(pages),'read_pages':sorted(served),
                          'missing_pages':sorted(required-served),'complete_pages':sorted(complete),
                          'unreviewed_pages':sorted(required-complete),'observed':bool(pages) and complete==required,
                          'observation_count':count,'observations_by_page':dict(per_page)})
    chars, assigned, approval = {}, {}, None
    pending_grades=[]
    grade_digests=[]
    if db is not None:
        binding = (pid,fingerprint)
        for key,doc in db.execute('SELECT character_id,document FROM series_cast_characters WHERE pid=? AND fingerprint=? ORDER BY character_id',binding):
            chars[key] = {**json.loads(doc),'evidence':[]}
        for oid,cid in db.execute('SELECT observation_id,character_id FROM series_cast_assignments WHERE pid=? AND fingerprint=? ORDER BY rowid',binding):
            if oid in observed and cid in chars:
                assigned[oid] = cid
        for oid,item in observed.items():
            if oid in assigned:
                chars[assigned[oid]]['evidence'].append(item)
        if preserve_legacy and not db.execute('SELECT 1 FROM series_cast_legacy_rosters WHERE pid=? AND fingerprint=?',binding).fetchone():
            legacy=db.execute('SELECT reason,run_id FROM series_cast_approvals WHERE pid=? AND fingerprint=?',binding).fetchone()
            if legacy:
                db.execute('INSERT INTO series_cast_legacy_rosters VALUES(?,?,?)',
                           (*binding,_json({'approval':dict(legacy),'characters':list(chars.values())})))
        has_grade_schema=db.execute("SELECT 1 FROM sqlite_master WHERE name='series_cast_final_grades'").fetchone()
        final={}
        if has_grade_schema:
            final={(cid,digest):json.loads(doc) for cid,digest,doc in db.execute(
                'SELECT character_id,input_hash,document FROM series_cast_final_grades WHERE pid=? AND fingerprint=?',binding)}
        for cid,char in chars.items():
            input_hash=_digest(_json(char))
            decision=final.get((cid,input_hash))
            char['grade_input_hash']=input_hash
            char['mode_counts']=dict(Counter(item['mode'] for item in char['evidence']))
            char['grade_reviewed']=decision is not None
            char['grade_revision']=_digest(_json(decision)) if decision else ''
            if decision:
                char.update(decision)
                grade_digests.append([cid,input_hash,char['grade_revision']])
            else:
                pending_grades.append(cid)
        if has_grade_schema and not pending_grades:
            row=db.execute('''SELECT id,reason,run_id FROM series_cast_final_signatures WHERE pid=? AND fingerprint=?
                           AND grade_digest=? AND active=1 ORDER BY id DESC LIMIT 1''',(*binding,_digest(_json(grade_digests)))).fetchone()
            approval=dict(row) if row else None
    observations_ready = bool(confirmed and summaries and all(ep['observed'] for ep in summaries))
    unassigned = len(observed)-len(assigned)
    unresolved = [c['character_id'] for c in chars.values() if c['uncertainty']]
    names = Counter(obs['name'] for key,obs in observed.items() if key not in assigned)
    progress = {'project_id':pid,'source_fingerprint':fingerprint,'confirmed':confirmed,
                'ready':bool(observations_ready and not unassigned and approval),'episodes':summaries,
                'observations_ready':observations_ready,'unassigned':unassigned,'observation_count':len(observed),
                'character_count':len(chars),'unresolved':unresolved,'unresolved_count':len(unresolved),
                'grades_ready':observations_ready and not unassigned and not pending_grades,
                'pending_grade_count':len(pending_grades),'pending_grade_ids':pending_grades,
                'reviewed_grade_count':len(chars)-len(pending_grades),'grade_digest':_digest(_json(grade_digests)),
                'unassigned_name_counts':dict(names.most_common(12))}
    return progress,observed,assigned,chars,approval


def status(project,connect):
    """Read current coverage without opening or modifying another project."""
    with _db(connect) as db:
        progress,_,_,chars,_ = _state(_scope(project),db)
        progress['grade_review_ready']=False
        if progress['observations_ready'] and not progress['unassigned']:
            missing = _missing_speakers(project,chars)
            progress.update(missing_speaker_count=len(missing),missing_speakers=missing[:8])
            if missing:
                progress['ready'] = False
                progress['grades_ready'] = False
            else:
                progress['grade_review_ready']=True
        return progress


def roster(project,connect):
    with _db(connect) as db:
        progress,_,_,chars,approval = _state(_scope(project),db)
        if progress['ready'] and _missing_speakers(project,chars):
            progress['ready'] = False
        return {k:progress[k] for k in ('project_id','source_fingerprint','ready')} | {
            'characters':list(chars.values()),'approval':approval}


def _required(value,label):
    if not isinstance(value,str) or not value.strip():
        raise ValueError(label+'须为非空文本')
    return value.strip()


@lru_cache(maxsize=64)
def _indexed_source(text,policy):
    if __package__:
        from .verify_readback import native
    else:
        from verify_readback import native
    starts, position = [], 0
    for line in text.splitlines(keepends=True):
        starts.append(position)
        position += len(line)
    from bisect import bisect_right
    return tuple((f"P{bisect_right(starts,block['start']):04d}",block)
                 for block in native.structure(text,policy)['blocks'])


@lru_cache(maxsize=64)
def _nonpersonal_turns(text,policy):
    indexed = _indexed_source(text,policy)
    from backend.source_content import collective_speech
    from source_voice_syntax_v4 import DEVICE_VOICE, block_voice_source
    collective = collective_speech([],{'episode':dict(indexed)})
    result = {}
    for anchor,block in indexed:
        if block.get('kind')=='dialogue':
            if block_voice_source(block)==DEVICE_VOICE:
                result[anchor] = DEVICE_VOICE
            elif 'episode:'+anchor in collective:
                result[anchor] = 'collective_voice'
    return result


def source_annotations(text,policy):
    result = {}
    nonpersonal = _nonpersonal_turns(text,policy)
    for anchor,block in _indexed_source(text,policy):
        kind = block.get('kind')
        speaker = (block.get('production') or {}).get('source_speaker')
        if kind in ('scene','action','dialogue') and not block.get('uncertain'):
            result[anchor] = {'kind':kind}
            if kind=='dialogue' and speaker:
                result[anchor]['speaker'] = speaker
                if anchor in nonpersonal:
                    result[anchor]['cast_speaker'] = False
                    result[anchor]['voice_source'] = nonpersonal[anchor]
    return result


@lru_cache(maxsize=64)
def _explicit_speakers(text,policy):
    # Only an explicit, confidently parsed spoken turn contributes a requirement.
    speakers = {}
    nonpersonal = _nonpersonal_turns(text,policy)
    for anchor,block in _indexed_source(text,policy):
        production = block.get('production') or {}
        speaker = production.get('source_speaker')
        if (block.get('kind')!='dialogue' or block.get('uncertain') or anchor in nonpersonal or not speaker
                or not production.get('spoken_text')):
            continue
        entry = speakers.setdefault(speaker,{'aliases':set(),'blocks':[]})
        entry['aliases'].update(s.casefold().strip() for s in (speaker,production.get('speaker')) if s)
        entry['blocks'].append((anchor,block['text']))
    return speakers


def _missing_speakers(project,chars):
    missing = []
    for episode in project.get('episodes',[]):
        eid=episode['id']
        for speaker,source in _explicit_speakers(episode['text'],project.get('source_projection_policy')).items():
            covered=False
            for char in chars.values():
                names={s.casefold().strip() for s in [char['name'],*char['aliases']]}
                for ev in char['evidence']:
                    if ev['episode_id']!=eid or ev['mode']=='mentioned':
                        continue
                    at_turn=any(ev['anchor']==anchor and ev['quote'] in line for anchor,line in source['blocks'])
                    named=bool(source['aliases'] & (names | {ev['name'].strip().casefold()}))
                    if (named and (at_turn or any(n in ev['quote'].casefold() for n in source['aliases']))) or (
                            char['grade']=='UNRESOLVED' and ev['mode']=='uncertain' and at_turn):
                        covered=True
                        break
                if covered:
                    break
            if not covered:
                anchor,line=source['blocks'][0]
                page_number = next((n for n,page in enumerate(_pages(episode['text']),1)
                                    if any(p['anchor']==anchor for p in page)),None)
                missing.append({'episode_id':eid,'source_speaker':speaker,'anchor':anchor,'page_number':page_number,
                                'source_line':line.strip()[:240]})
    return missing


def _catalog_characters(assets):
    for asset in assets:
        if asset.get('asset_type')!='CHARACTER':
            continue
        definition = asset.get('definition') or {}
        if isinstance(definition,str):
            try:
                definition=json.loads(definition)
            except ValueError:
                definition={}
        if not isinstance(definition,dict):
            definition={}
        aliases=definition.get('aliases') or []
        yield {'asset_id':asset['asset_id'],'name':asset.get('name') or '',
               'source_name':definition.get('source_name') or '',
               'aliases':[a for a in aliases if isinstance(a,str)] if isinstance(aliases,list) else []}


def _known_characters(pid,connect,snapshot,characters,names):
    catalogs=[('project',_catalog_characters(snapshot.get('assets',[]))),
              ('roster',({'asset_id':c['character_id'],**{key:c[key] for key in
                          ('name','aliases','identity','grade','grade_reason','uncertainty')}}
                         for c in characters.values()))]
    reference_status='not_selected'
    if names and library_images.project_uses_library(pid,connect):
        try:
            reference,_=library_images._snapshot()
        except (OSError,sqlite3.Error,ValueError):
            reference_status='unavailable'
        else:
            reference_status='available'
            catalogs.append(('reference',_catalog_characters(reference.get('assets',[]))))
    hints={name:[] for name in names}
    for origin,rows in catalogs:
        for row in rows:
            labels=[label.strip().casefold() for label in (row['name'],row.get('source_name'),*row['aliases']) if label]
            for name in names:
                key=name.strip().casefold()
                exact=key in labels
                if exact or any(min(len(key),len(label))>=2 and (key in label or label in key) for label in labels):
                    hints[name].append({**row,'source':origin,'match':'exact' if exact else 'partial'})
    for name in hints:
        hints[name].sort(key=lambda row: (row['match']!='exact',row['asset_id']))
        hints[name]=hints[name][:8]
    return hints,reference_status


def _selected_ids(db,binding,selection_id,selection_rows,explicit,observed,assigned,character_id):
    if not selection_id:
        if selection_rows is not None:
            raise ValueError('按行选择时请同时给出 inspection 返回的 selection_id')
        return explicit or []
    row=db.execute('SELECT document FROM series_cast_selections WHERE pid=? AND fingerprint=? AND selection_id=?',
                   (*binding,selection_id)).fetchone()
    if not row:
        raise ValueError('该选择编号未由当前项目及原稿版本的实际读页产生')
    entries=json.loads(row[0])
    if selection_rows is not None:
        if explicit or not selection_rows or any(type(n)!=int or not 1<=n<=len(entries) for n in selection_rows):
            raise ValueError('请仅提交该页有效的行号（从1开始）或指定该页的 observation_ids')
        selected=[entries[n-1] for n in dict.fromkeys(selection_rows)]
    elif explicit:
        indexed={entry['id']:entry for entry in entries}
        if any(oid not in indexed for oid in explicit):
            raise ValueError('指定证据不在这次实际读到的页面内')
        selected=[indexed[oid] for oid in dict.fromkeys(explicit)]
    else:
        selected=entries
    for entry in selected:
        oid=entry['id']
        if (oid not in observed or _digest(_json(observed[oid]))!=entry['digest']
                or assigned.get(oid) not in (entry['character_id'],character_id)):
            raise ValueError('页内所选证据或归属已变，请重新读取这些原文观察')
    return [entry['id'] for entry in selected]


def _page_observations(db, binding):
    rows = db.execute(
        'SELECT document FROM series_cast_observations WHERE pid=? AND eid=? AND source_hash=? AND page=? ORDER BY rowid',
        binding,
    )
    observations = [json.loads(raw) for (raw,) in rows]
    return [{key: item[key] for key in ('name','mode','anchor','quote')} for item in observations]


def _observation_anchors(value, paragraphs):
    values = value if isinstance(value,list) else [value]
    anchors = {}
    for value in values:
        if not isinstance(value,str):
            raise ValueError('请用单个原文段号 anchor 或本页原文段号列表 anchors')
        for part in re.split(r'[,，、;；]',value):
            match = re.fullmatch(r'P(\d{1,6})(?:\s*[-–—~～至]\s*P(\d{1,6}))?',part.strip(),re.I)
            if not match:
                raise ValueError('人物证据须填写本页原文段号；多段时请用 anchors 列表')
            first = int(match[1])
            last = int(match[2]) if match[2] else first
            if not 0 <= last-first < len(paragraphs):
                raise ValueError('人物证据的全部段号都必须来自本页')
            for number in range(first,last+1):
                anchor = f'P{number:04d}'
                if anchor not in paragraphs:
                    raise ValueError('人物证据的全部段号都必须来自本页')
                anchors[anchor] = None
    if not anchors:
        raise ValueError('人物证据至少要填写一个本页的原文段号')
    return anchors


def _observation_records(pid, eid, source_hash, page_number, paragraphs, observations):
    sources = {}
    for paragraph in paragraphs:
        sources.setdefault(paragraph['anchor'],[]).append(paragraph['text'])
    records = {}
    for obs in observations:
        name = _required(obs.get('name'),'观察名称')
        mode,quote = obs.get('mode'),obs.get('quote')
        if mode not in MODES:
            raise ValueError('观察的出场方式无效')
        anchors = _observation_anchors(obs.get('anchors',obs.get('anchor')),sources)
        if quote is not None and len(anchors)>1:
            raise ValueError('多段人物证据请只填写段号，由工作台逐项提取原文')
        note = obs.get('note','')
        if not isinstance(note,str):
            raise ValueError('观察说明应为文本')
        for anchor in anchors:
            candidates = sources[anchor]
            evidence = candidates[0].strip() if quote is None and len(candidates)==1 else quote
            if not isinstance(evidence,str) or not evidence.strip() or not any(evidence in text for text in candidates):
                raise ValueError('引文与本页段号不符。段号正确时可省略 quote，由工作台提取原文。')
            if name in {"无", "暂无", "无人物", "无出镜人物"} and any(
                re.fullmatch(r"\s*人物\s*[：:]\s*(?:无|暂无|无人物|无出镜人物)[。.]?\s*",text) for text in candidates
            ):
                raise ValueError("该人物栏表示无人出镜，请移除这条观察。无人页可以提交空列表。")
            oid = 'O'+_digest(_json([pid,eid,source_hash,page_number,anchor,evidence,name,mode]))[:20]
            records[oid] = {'observation_id':oid,'episode_id':eid,'name':name,'mode':mode,
                            'anchor':anchor,'quote':evidence,'note':note}
    return records


def save_episode_observations(project,eid,page_numbers,observations,connect,run_id):
    """Commit one episode's outstanding pages while preserving prior receipts."""
    if not isinstance(observations,list) or any(not isinstance(item,dict) for item in observations):
        raise ValueError('本集观察必须为对象数组；没有人物时返回空数组')
    scope = _scope(project)
    pid,_,confirmed,episodes = scope
    if not confirmed or eid not in episodes:
        raise ValueError('本集不在当前已确认原稿中')
    source_hash,pages = episodes[eid]
    if any(type(number) is not int or not 1<=number<=len(pages) for number in page_numbers):
        raise ValueError('原文页号超出本集范围')
    target_pages = {number:pages[number-1] for number in page_numbers}
    anchor_pages = {}
    for number,paragraphs in target_pages.items():
        for paragraph in paragraphs:
            anchor_pages.setdefault(paragraph['anchor'],[]).append((number,paragraph['text']))
    by_page = {number:[] for number in target_pages}
    for obs in observations:
        anchors = _observation_anchors(obs.get('anchors',obs.get('anchor')),anchor_pages)
        quote = obs.get('quote')
        if quote is not None and (not isinstance(quote,str) or not quote.strip() or len(anchors)>1):
            raise ValueError('原文短引须对应单个段号；多段请只填段号')
        for anchor in anchors:
            matches = [number for number,text in anchor_pages[anchor] if quote is None or quote in text]
            if len(matches)!=1:
                raise ValueError(f'{anchor} 无法定位到本集唯一片段，跨页段落请使用逐字短引')
            by_page[matches[0]].append({**obs,'anchors':[anchor]})
    prepared = {number:_observation_records(pid,eid,source_hash,number,paragraphs,by_page[number])
                for number,paragraphs in target_pages.items()}
    saved_pages = []
    with _db(connect,True) as db:
        complete = {row[0] for row in db.execute(
            'SELECT page FROM series_cast_pages WHERE pid=? AND eid=? AND source_hash=? AND complete=1',
            (pid,eid,source_hash))}
        if any(number not in complete for number in prepared) and _state(scope,db,preserve_legacy=True)[4]:
            raise ValueError('本版全剧角色表已签核')
        for number,records in prepared.items():
            if number in complete:
                continue
            db.executemany('INSERT OR IGNORE INTO series_cast_observations VALUES(?,?,?,?,?,?,?)',
                           [(pid,eid,source_hash,oid,number,_json(record),run_id) for oid,record in records.items()])
            db.execute('''INSERT INTO series_cast_pages VALUES(?,?,?,?,?,1,?)
                          ON CONFLICT(pid,eid,source_hash,page) DO UPDATE SET complete=1''',
                       (pid,eid,source_hash,number,uuid.uuid4().hex,run_id))
            saved_pages.append(number)
    return saved_pages


def tools_for(pid,*,project,connect,run_id):
    def current():
        snapshot = project(pid)
        if snapshot.get('id')!=pid:
            raise ValueError('当前项目不匹配')
        scope = _scope(snapshot)
        if not scope[2] or not scope[3]:
            raise ValueError('请先确认当前项目原稿和集数')
        return scope,snapshot

    def source_page(eid,number):
        scope,_ = current()
        episode = scope[3].get(eid)
        if not episode or not 1<=number<=len(episode[1]):
            raise ValueError('该集或页不在当前已确认原稿中，页码从 1 开始')
        return scope,episode[0],episode[1][number-1],len(episode[1])

    @tool
    def read_cast_source_page(episode_id:str,page_number:int=1) -> str:
        """逐页读本项目完整原稿，页码从1开始。按段落锚点识别出场、声音、提及和未定身份。用返回的 page_receipt 对同页分批登记观察，最终 complete=true。"""
        _,source_hash,paragraphs,count = source_page(episode_id,page_number)
        binding = (pid,episode_id,source_hash,page_number)
        with _db(connect,True) as db:
            db.execute('INSERT OR IGNORE INTO series_cast_pages VALUES(?,?,?,?,?,0,?)',(*binding,uuid.uuid4().hex,run_id))
            ticket,done = db.execute('SELECT ticket,complete FROM series_cast_pages WHERE pid=? AND eid=? AND source_hash=? AND page=?',binding).fetchone()
            saved = _page_observations(db,binding)
        return _json({'episode_id':episode_id,'page_number':page_number,'page_count':count,'page_receipt':ticket,
                      'complete':bool(done),'paragraphs':paragraphs,'saved_observations':saved})

    @tool
    def record_cast_observations(episode_id:str,page_number:int,page_receipt:str,observations:list[dict],complete:bool=False) -> str:
        """保存本页角色观察。每项含 name、mode(onscreen/voice/mentioned/uncertain) 和 anchor。多个原文段号可用 anchors 列表，逐项取原文。可分多批，核对完成须传 complete=true。"""
        scope,source_hash,paragraphs,_ = source_page(episode_id,page_number)
        binding = (pid,episode_id,source_hash,page_number)
        records = _observation_records(pid,episode_id,source_hash,page_number,paragraphs,observations)
        with _db(connect,True) as db:
            row = db.execute('SELECT ticket,complete FROM series_cast_pages WHERE pid=? AND eid=? AND source_hash=? AND page=?',binding).fetchone()
            if not row or row['ticket']!=page_receipt:
                raise ValueError('请先读取同一项目和原稿版本的指定页并回传该页凭据')
            checked=False
            for oid,doc in records.items():
                previous = db.execute('SELECT document FROM series_cast_observations WHERE pid=? AND eid=? AND source_hash=? AND observation_id=?',
                                      (*binding[:3],oid)).fetchone()
                if previous and previous[0]==_json(doc):
                    continue
                if not checked:
                    if _state(scope,db,preserve_legacy=True)[4]:
                        raise ValueError('本版全剧角色表已签核')
                    checked=True
                db.execute('''INSERT INTO series_cast_observations VALUES(?,?,?,?,?,?,?)
                           ON CONFLICT(pid,eid,source_hash,observation_id) DO UPDATE SET document=excluded.document,run_id=excluded.run_id''',
                           (*binding[:3],oid,page_number,_json(doc),run_id))
            if complete:
                db.execute('UPDATE series_cast_pages SET complete=1 WHERE pid=? AND eid=? AND source_hash=? AND page=?',binding)
            progress = next(ep for ep in _state(scope,db)[0]['episodes'] if ep['episode_id']==episode_id)
            saved = [] if complete else _page_observations(db,binding)
        return _json({'episode_id':episode_id,'page_number':page_number,'observation_ids':list(records),
                      'episode':progress,'saved_observations':saved})

    @tool
    def inspect_cast_observations(episode_id:str='',offset:int=0,unassigned_only:bool=False,query:str='',exact_name:str='') -> str:
        """每页最多8条原文证据。exact_name 仅选该观察称呼；query 可搜原文。查看已有编号提示，自行判断同名、年龄及别名。把 selection_id 交给 save_cast_character 表示采用本页全部证据；混合页可只传 selection_rows 行号。"""
        scope,snapshot = current()
        if offset<0 or (episode_id and episode_id not in scope[3]):
            raise ValueError('无效的集号或偏移')
        exact=exact_name.strip().casefold()
        search=query.strip().casefold()
        with _db(connect,True) as db:
            _,observed,assigned,characters,_ = _state(scope,db)
            filtered=[obs for key,obs in observed.items() if (not episode_id or obs['episode_id']==episode_id)
                      and (not unassigned_only or key not in assigned) and (not exact or obs['name'].casefold()==exact)
                      and search in ' '.join(obs[k] for k in ('name','note','quote')).casefold()]
            page=filtered[offset:offset+8]
            if exact and unassigned_only and not episode_id and not search:
                page=[]
                submitted_chars=0
                for observation in filtered[offset:offset+SERIES_IDENTITY_PAGE_ROWS]:
                    length=len(observation['quote'])+len(observation['note'])
                    if page and submitted_chars+length>SERIES_IDENTITY_PAGE_CHARS:
                        break
                    page.append(observation)
                    submitted_chars+=length
            rows=[{**obs,'character_id':assigned.get(obs['observation_id']),'row_number':n} for n,obs in enumerate(page,1)]
            selection_id=None
            if page:
                entries=[{'id':obs['observation_id'],'digest':_digest(_json(obs)),
                          'character_id':assigned.get(obs['observation_id'])} for obs in page]
                encoded=_json(entries)
                selection_id='S'+_digest(_json([pid,scope[1],entries]))[:16]
                db.execute('INSERT OR IGNORE INTO series_cast_selections VALUES(?,?,?,?,?)',
                           (pid,scope[1],selection_id,encoded,run_id))
                saved=db.execute('SELECT document FROM series_cast_selections WHERE pid=? AND fingerprint=? AND selection_id=?',
                                 (pid,scope[1],selection_id)).fetchone()
                if saved[0]!=encoded:
                    raise ValueError('证据页编号冲突，请按单项证据处理')
        names=list(dict.fromkeys(obs['name'] for obs in page))
        series_occurrences = {name:{} for name in names}
        for observation in observed.values():
            episodes = series_occurrences.get(observation['name'])
            if episodes is not None:
                modes = episodes.setdefault(observation['episode_id'],{})
                mode = observation['mode']
                modes[mode] = modes.get(mode,0)+1
        hints,reference_status=_known_characters(pid,connect,snapshot,characters,names)
        return _json({'rows':rows,'selection_id':selection_id,'known_character_hints':hints,'reference_catalog_status':reference_status,
                      'series_occurrences_by_source_name':series_occurrences,
                      'total':len(filtered),'next_offset':offset+len(page) if offset+len(page)<len(filtered) else None})

    @tool
    def inspect_cast_catalog(query:str='',offset:int=0) -> str:
        """分页读取当前项目及明确选用参考库的人物 ID、姓名和别名（不读取其他剧本）。按身份和证据判断复用已有 CHARACTER 编号；无匹配再新建稳定编号。"""
        _,snapshot = current()
        if offset<0:
            raise ValueError('偏移须为非负整数')
        rows = [row for row in _catalog_characters(snapshot.get('assets',[])) if query.strip().casefold() in _json(row).casefold()]
        reference = {'rows':[],'total':0}
        if library_images.project_uses_library(pid,connect):
            reference = library_images.read_catalog(kind='CHARACTER',query=query,offset=offset,limit=12)
        return _json({'project_characters':rows[offset:offset+12],
                      'reference_characters':[{k:row.get(k) for k in ('asset_id','name','source_name','aliases')}
                                              for row in reference['rows']],
                      'next_offset':offset+12 if offset+12<max(len(rows),reference['total']) else None})

    @tool
    def save_cast_character(character_id:str,name:str,identity:str,aliases:list[str],grade:str|None=None,grade_reason:str='',
                            observation_ids:list[str]|None=None,uncertainty:str='',selection_id:str='',
                            selection_rows:list[int]|None=None) -> str:
        """用已核对的人物编号保存身份、别名和原文证据。selection_id 可采用已读整页，同名不同人用 selection_rows 选择证据行。归并阶段可省略 grade 和 grade_reason，待全剧统一分级；仅身份仍有疑点时填写 uncertainty。"""
        scope,snapshot = current()
        if not character_id.strip() or character_id!=character_id.strip() or not character_id.isprintable():
            raise ValueError('请使用有效的单行人物编号')
        if grade is not None and (grade not in GRADES or (grade=='UNRESOLVED' and not uncertainty.strip())):
            raise ValueError('请提交有效等级，未定身份或等级须说明待核原因')
        if any(a.get('asset_id')==character_id and a.get('asset_type')!='CHARACTER' for a in snapshot.get('assets',[])):
            raise ValueError('编号已用于其他资产类型')
        doc = {'character_id':character_id,'name':_required(name,'姓名'),'identity':_required(identity,'身份'),
               'aliases':list(dict.fromkeys(_required(a,'别名') for a in aliases)),'grade':grade,
               'grade_reason':_required(grade_reason,'等级依据') if grade is not None else '',
               'uncertainty':uncertainty.strip()}
        binding = (pid,scope[1])
        with _db(connect,True) as db:
            progress,observed,assigned,chars,approval = _state(scope,db,preserve_legacy=True)
            if not progress['observations_ready']:
                raise ValueError('请先逐页核对当前全部集的原稿并完成每页观察')
            observation_ids=_selected_ids(db,binding,selection_id,selection_rows,observation_ids,
                                          observed,assigned,character_id)
            if not observation_ids and character_id not in chars:
                raise ValueError('新人物须关联至少一条当前原稿观察')
            if set(observation_ids)-observed.keys():
                raise ValueError('证据编号不存在于当前项目及原稿版本')
            if grade is None:
                prior = chars.get(character_id)
                if prior:
                    aliases = list(dict.fromkeys([*prior['aliases'],doc['name'],*doc['aliases']]))
                    doc.update({field:prior[field] for field in ('name','identity','grade','grade_reason')})
                    doc['aliases'] = [alias for alias in aliases if alias!=prior['name']]
                    doc['uncertainty'] = prior['uncertainty'] or doc['uncertainty']
                else:
                    doc.update(grade='UNRESOLVED',grade_reason='已登记人物身份，待全剧统一分级。')
            if approval:
                if character_id in chars and all(doc[k]==chars[character_id][k] for k in doc) and all(
                        assigned.get(key)==character_id for key in observation_ids):
                    return _json({'saved':True,'character_id':character_id,'already_approved':True})
                raise ValueError('本版全剧角色表已签核')
            db.execute('INSERT OR REPLACE INTO series_cast_characters VALUES(?,?,?,?,?)',(*binding,character_id,_json(doc),run_id))
            for key in dict.fromkeys(observation_ids):
                db.execute('INSERT OR REPLACE INTO series_cast_assignments VALUES(?,?,?,?)',(*binding,key,character_id))
            db.execute('''DELETE FROM series_cast_characters WHERE pid=? AND fingerprint=? AND character_id NOT IN
                       (SELECT character_id FROM series_cast_assignments WHERE pid=? AND fingerprint=?)''',(*binding,*binding))
        return _json({'saved':True,'character_id':character_id,'submitted_observations':len(set(observation_ids))})

    @tool
    def inspect_cast_characters(character_id:str='',offset:int=0,query:str='') -> str:
        """分页核对已汇总人物，query 可按姓名、别名或身份查询；指明 character_id 后返回该人物逐集证据。未归属线索请用 inspect_cast_observations。"""
        scope,_ = current()
        if offset<0:
            raise ValueError('偏移须为非负整数')
        with _db(connect) as db:
            _,_,_,chars,_ = _state(scope,db)
        if character_id:
            if character_id not in chars:
                raise ValueError('当前角色表没有该人物')
            rows = chars[character_id]['evidence']
        else:
            rows = [{k:v for k,v in char.items() if k!='evidence'} for char in chars.values()
                    if query.strip().casefold() in ' '.join([char['name'],char['identity'],*char['aliases']]).casefold()]
        return _json({'rows':rows[offset:offset+8],'total':len(rows),'next_offset':offset+8 if offset+8<len(rows) else None})

    @tool
    def inspect_cast_grade_evidence(character_ids:list[str]|None=None,limit:int=4) -> str:
        """所有集核对、证据归属及明确对白署名齐全后，对1至4人读取全剧定级依据。默认取待核人员。每集各mode的计数来自全部已归属证据，附短引文；如需全量明细用 inspect_cast_characters。"""
        scope,snapshot=current()
        if not 1<=limit<=4 or character_ids is not None and not 1<=len(set(character_ids))<=4:
            raise ValueError('每次核对一至四人')
        with _db(connect,True) as db:
            progress,_,_,chars,_=_state(scope,db)
            if not progress['observations_ready'] or progress['unassigned'] or _missing_speakers(snapshot,chars):
                raise ValueError('请先完成全剧原稿覆盖、证据归属及明确对白署名核对')
            chosen=list(dict.fromkeys(character_ids)) if character_ids else progress['pending_grade_ids'][:limit]
            if any(cid not in chars for cid in chosen):
                raise ValueError('人物编号不在当前项目角色表内')
            people=[]
            bindings={}
            for cid in chosen:
                char=chars[cid]
                bindings[cid]=[char['grade_input_hash'],char['grade_revision']]
                episodes={eid:{'episode_id':eid,'mode_counts':dict.fromkeys(sorted(MODES),0),'examples':{}}
                          for eid in scope[3]}
                for obs in char['evidence']:
                    episode=episodes[obs['episode_id']]
                    mode=obs['mode']
                    episode['mode_counts'][mode]+=1
                    if mode not in episode['examples']:
                        episode['examples'][mode]={'anchor':obs['anchor'],'excerpt':obs['quote'][:100],'observed_name':obs['name']}
                people.append({**{key:char[key] for key in ('character_id','name','identity','aliases','grade','grade_reason',
                                                             'uncertainty','grade_reviewed','mode_counts')},
                               'episodes':list(episodes.values()),'observation_count':len(char['evidence'])})
            review_id=None
            if bindings:
                encoded=_json(bindings)
                review_id='G'+_digest(_json([pid,scope[1],bindings]))[:20]
                db.execute('INSERT OR IGNORE INTO series_cast_grade_views VALUES(?,?,?,?,?)',
                           (pid,scope[1],review_id,encoded,run_id))
        return _json({'review_id':review_id,'characters':people,'scope':'all_confirmed_episodes'})

    @tool
    def submit_cast_grades(review_id:str,reviews:list[dict]) -> str:
        """根据刚读取的全剧证据提交人物编号、等级和依据。工作台沿用已核准的身份、别名和出场统计。等级待核时在依据中说明。"""
        scope,snapshot=current()
        binding=(pid,scope[1])
        if not 1<=len(reviews)<=4:
            raise ValueError('每次提交一至四人的全剧判断')
        with _db(connect,True) as db:
            receipt=db.execute('SELECT document FROM series_cast_grade_views WHERE pid=? AND fingerprint=? AND review_id=?',
                               (*binding,review_id)).fetchone()
            if not receipt:
                raise ValueError('请先读取当前项目及原稿版本的全剧分级依据')
            views=json.loads(receipt[0])
            progress,_,_,chars,approval=_state(scope,db,preserve_legacy=True)
            if not progress['observations_ready'] or progress['unassigned'] or _missing_speakers(snapshot,chars):
                raise ValueError('全剧归属或署名已变化，请重新核对')
            submitted,errors=[],{}
            counts=Counter(row.get('character_id') for row in reviews
                           if isinstance(row,dict) and isinstance(row.get('character_id'),str))
            for index,row in enumerate(reviews,1):
                cid=row.get('character_id') if isinstance(row,dict) else None
                error_key=cid if isinstance(cid,str) and cid else str(index)
                try:
                    if not isinstance(cid,str) or counts[cid]!=1 or cid not in views or cid not in chars:
                        raise ValueError('人物重复或不在该全剧核对凭据中')
                    char=chars[cid]
                    if views[cid][0]!=char['grade_input_hash']:
                        raise ValueError('人物的身份草案或所属证据已变化，请重新读取全剧依据')
                    decision={key:_required(row.get(key,char[key]),key) for key in ('name','identity')}
                    decision.update(grade=_required(row.get('grade'),'等级').upper(),
                                    grade_reason=_required(row.get('grade_reason'),'等级依据'))
                    aliases=row.get('aliases',char['aliases'])
                    if not isinstance(aliases,list):
                        raise ValueError('aliases 应为别名列表')
                    decision['aliases']=list(dict.fromkeys(_required(a,'别名') for a in aliases))
                    uncertainty=row.get('uncertainty',char['uncertainty'])
                    if not isinstance(uncertainty,str) or decision['grade'] not in GRADES:
                        raise ValueError('请提交有效的最终等级')
                    decision['uncertainty']=uncertainty.strip()
                    if decision['grade']=='UNRESOLVED' and not decision['uncertainty']:
                        decision['uncertainty']=decision['grade_reason']
                    revision=_digest(_json(decision))
                    if revision!=char['grade_revision'] and (approval or views[cid][1]!=char['grade_revision']):
                        raise ValueError('已签核或已有更新的判断，请重新核对')
                except (ValueError,TypeError) as exc:
                    errors[error_key]=str(exc)
                    continue
                if revision!=char['grade_revision']:
                    db.execute('INSERT OR REPLACE INTO series_cast_final_grades VALUES(?,?,?,?,?,?)',
                               (*binding,cid,char['grade_input_hash'],_json(decision),run_id))
                    db.execute('''INSERT INTO series_cast_grade_submissions(pid,fingerprint,character_id,input_hash,review_id,
                               run_id,observed_modes,document) VALUES(?,?,?,?,?,?,?,?)''',
                               (*binding,cid,char['grade_input_hash'],review_id,run_id,_json(sorted(char['mode_counts'])),_json(decision)))
                submitted.append(cid)
            new,_,_,updated,_=_state(scope,db)
            missing=_missing_speakers(snapshot,updated)
            if missing:
                raise ValueError('最终身份或别名会遗漏既有明确署名：'+_json(missing[:4]))
        return _json({'reviewed':submitted,'errors':errors,'pending_grade_count':new['pending_grade_count'],
                      'grades_ready':new['grades_ready']})

    @tool
    def finish_series_cast(reason:str) -> str:
        """总控核对全部集、证据归属、别名、分级依据和未决项后签核全剧角色表。"""
        scope,snapshot = current()
        reason = _required(reason,'核对说明')
        with _db(connect,True) as db:
            progress,_,_,chars,_ = _state(scope,db,preserve_legacy=True)
            if not progress['observations_ready'] or progress['unassigned']:
                raise ValueError('尚有未核对原稿页或未归属人物的原稿证据')
            missing = _missing_speakers(snapshot,chars)
            if missing:
                return _json({'ready':False,'missing_speaker_count':len(missing),'missing_speakers':missing[:8],
                              'reason':'请补齐该集明确对白署名与人物的原稿证据，未决身份可标待核。'})
            if not progress['grades_ready']:
                return _json({'ready':False,'pending_grade_ids':progress['pending_grade_ids'],
                              'reason':'请先按各人全剧证据调用 inspect_cast_grade_evidence 和 submit_cast_grades'})
            if not progress['ready']:
                db.execute('''INSERT INTO series_cast_final_signatures(pid,fingerprint,grade_digest,active,run_id,reason)
                           VALUES(?,?,?,1,?,?)''',(pid,scope[1],progress['grade_digest'],run_id,reason))
        return _json({'ready':True,'source_fingerprint':scope[1],'character_count':progress['character_count']})

    @tool
    def reopen_series_cast(episode_id:str,anchor:str,quote:str,reason:str) -> str:
        """后续全剧复核发现人物归属或分级错误时，用该集段落锚点、逐字引文和原因撤回签核。上版角色表与原签核完整归档，可核对修订后重新签核。"""
        scope,_ = current()
        episode = scope[3].get(episode_id)
        if not quote.strip() or not episode or not any(p['anchor']==anchor and quote in p['text'] for page in episode[1] for p in page):
            raise ValueError('请给出当前项目指定集、段落的逐字原稿证据')
        reason = _required(reason,'重开原因')
        with _db(connect,True) as db:
            _,_,_,chars,approval = _state(scope,db)
            if not approval:
                return _json({'ready':False,'reopened':False,'reason':'当前角色表尚未签核'})
            snapshot = {'approval':approval,'characters':list(chars.values()),'episode_id':episode_id,
                        'anchor':anchor,'quote':quote,'reason':reason}
            db.execute('INSERT INTO series_cast_corrections(pid,fingerprint,run_id,kind,document) VALUES(?,?,?,?,?)',
                       (pid,scope[1],run_id,'reopen',_json(snapshot)))
            db.execute('UPDATE series_cast_final_signatures SET active=0 WHERE pid=? AND fingerprint=?',(pid,scope[1]))
        return _json({'ready':False,'reopened':True,'previous_character_count':len(chars)})

    @tool
    def discard_cast_observation(observation_id:str,reason:str) -> str:
        """原稿证据确实误记（例如场所误作角色）时，给出原因撤销该条观察。已签核角色表先凭原稿撤回签核。"""
        scope,_ = current()
        reason = _required(reason,'撤销依据')
        with _db(connect,True) as db:
            _,observed,assigned,_,approval = _state(scope,db,preserve_legacy=True)
            if observation_id not in observed:
                if db.execute("""SELECT 1 FROM series_cast_corrections WHERE pid=? AND fingerprint=? AND kind='discard'
                              AND json_extract(document,'$.observation.observation_id')=?""",(pid,scope[1],observation_id)).fetchone():
                    return _json({'discarded':observation_id,'already_discarded':True})
                raise ValueError('当前原稿版本没有这条观察')
            if approval:
                raise ValueError('请先凭具体原稿证据撤回签核')
            item = observed[observation_id]
            previous = {'observation':item,'character_id':assigned.get(observation_id),'reason':reason}
            db.execute('INSERT INTO series_cast_corrections(pid,fingerprint,run_id,kind,document) VALUES(?,?,?,?,?)',
                       (pid,scope[1],run_id,'discard',_json(previous)))
            db.execute('DELETE FROM series_cast_observations WHERE pid=? AND eid=? AND source_hash=? AND observation_id=?',
                       (pid,item['episode_id'],scope[3][item['episode_id']][0],observation_id))
            db.execute('DELETE FROM series_cast_assignments WHERE pid=? AND fingerprint=? AND observation_id=?',
                       (pid,scope[1],observation_id))
            db.execute('''DELETE FROM series_cast_characters WHERE pid=? AND fingerprint=? AND character_id NOT IN
                       (SELECT character_id FROM series_cast_assignments WHERE pid=? AND fingerprint=?)''',(pid,scope[1],pid,scope[1]))
        return _json({'discarded':observation_id})

    return [read_cast_source_page,record_cast_observations,inspect_cast_observations,inspect_cast_catalog,
            save_cast_character,inspect_cast_characters,inspect_cast_grade_evidence,submit_cast_grades,
            finish_series_cast,reopen_series_cast,discard_cast_observation]
