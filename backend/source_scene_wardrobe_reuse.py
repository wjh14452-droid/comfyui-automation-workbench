"""Extend existing source-scene wear when two frozen actions specify the same outfit."""
import re
from collections import Counter, defaultdict

from .catalog_task_contract import look_evidence
from .catalog_scope_evidence import _person_names, contextual_role
from .catalog_wardrobe import event_slot
from .missing_look import _evidence, _source_blocks, definition
from .outfit_selection_rules import SOURCE_SCENE_LOOK
from .outfit_policy import design_key, DISTINCT, state_change, special, WEARING


# Deliberately narrow. A generic suit, a model's asset label or a line of
# dialogue does not identify a design.
_GARMENT = r'([\u3400-\u9fff]{4,18}?(?:西装套裙|西装|西服|套裙|礼服|长裙|连衣裙|旗袍|大衣|外套|制服))'
_QUANTITY = r'(?:一[袭身件套条]|那[袭身件套条]|同一[袭身件套条])'
_HISTORICAL = re.compile(r'闪回|回忆|旧照|旧相片|照片[中里上]|学生时代|少年时期|童年|年轻时|[一二三四五六七八九十几多0-9]+年前'
                         r'|\b(?:flashback|years? ago|old (?:photo|footage))\b', re.I)
_DISTINCT = re.compile(r'不同款|另一[袭身件套条]|全新|新买|另换|新做|借来|临时改制')


def _signature(text, names):
    if _HISTORICAL.search(text) or _DISTINCT.search(text):
        return None
    names_pattern = '|'.join(re.escape(name) for name in sorted(names, key=lambda n: (-len(n), n)))
    plain = r'(?:剪裁(?:利落|考究)的)?'
    after = rf'(?:{names_pattern})\s*(?:身穿|穿着|身着|身披|穿)\s*{_QUANTITY}?{plain}{_GARMENT}(?=[\s、，。！？；：]|$)'
    before = rf'{_QUANTITY}{plain}{_GARMENT}(?:、[\u3400-\u9fff]{{2,10}}){{0,2}}的(?:{names_pattern})(?=[\s，。！？；：]|$)'
    found = set(re.findall(after, text) + re.findall(before, text))
    return next(iter(found)) if len(found) == 1 else None


def _historical_actions(blocks):
    historical = set()
    for eid, rows in blocks.items():
        flashback = False
        for pid, block in rows.items():
            if block.get('kind') == 'scene':
                flashback = bool(_HISTORICAL.search(block.get('text') or ''))
            elif flashback:
                historical.add(eid + ':' + pid)
    return historical


def _signatures(refs, blocks, historical, names):
    found = {}
    for ref in refs:
        eid, pid = ref.split(':', 1)
        block = blocks.get(eid, {}).get(pid, {})
        if (ref in historical or block.get('kind') != 'action'
                or block.get('uncertain') or block.get('analysis_only')):
            continue
        garment = _signature(block.get('text') or '', names)
        if garment:
            found[ref] = garment
    return found


def _scoped_look(asset):
    return (asset.get('asset_type') == 'LOOK' and definition(asset).get('look_slot') == SOURCE_SCENE_LOOK
            and not event_slot(asset))


_LAYERS=re.compile(r'羽绒服|羽绒袄|围裙|外套|大衣|风衣|西服|西装|制服|夹克|睡衣|睡袍|围巾|背心|马甲|披风|'
                   r'\b(?:apron|overcoat|coat|jacket|waistcoat|vest|scarf|cloak|robe|suit|uniform)\b',re.I)


def _state_look(options, texts, default):
    """An episode's daily default cannot decide a mid-scene change of layers."""
    layers={word.casefold() for t in texts if state_change(t) for word in _LAYERS.findall(t)}
    scored=defaultdict(list)
    if layers:
        for item in options:
            fields=definition(item)
            if _HISTORICAL.search(str((fields.get('usage_rules') or {}).get('special_trigger') or '')):
                continue
            garment=(str(item.get('name') or '')+' '+str(fields.get('wardrobe_base') or '')).casefold()
            score=sum(word in garment for word in layers)
            if score:scored[score].append(item['asset_id'])
    if scored:return scored[max(scored)]
    daily=[item['asset_id'] for item in options if not special(item)]
    if len(daily)==1 and (len(options)==1 or daily==[default]):return daily
    return []


def _unique_wearers(people):
    aliases={person:_person_names(asset) for person,asset in people.items()}
    counts=Counter(name for values in aliases.values() for name in values)
    return {person:{n for n in names if counts[n]==1 and not contextual_role(n)}
            for person,names in aliases.items()}


def combine_designs(assets, blocks, eligible, prior=(), defaults=None, *, people=None):
    """Keep one owner/design per proven outfit. Never edit an existing LOOK or a daily slot."""
    counts=Counter(a.get('asset_id') for a in assets)
    index=defaultdict(list)
    options=defaultdict(list)
    history=_historical_actions(blocks)
    result=[]
    changes={}
    additions={}
    names=_unique_wearers(people) if people else {}
    by_script=defaultdict(list)
    def key(a):
        design=design_key(a)
        return (a.get('parent_asset_id'),event_slot(a),design) if design else None
    for a in prior:
        if a.get('asset_type')!='LOOK':continue
        options[a.get('parent_asset_id')].append(a)
        if key(a):index[key(a)].append(a['asset_id'])
    for a in assets:
        aid=a['asset_id']
        owner=a.get('parent_asset_id')
        if aid not in eligible or counts[aid]!=1:
            result.append(a)
            continue
        refs=_evidence(a,blocks)
        facts=[blocks[e][p] for e,p in (ref.split(':',1) for ref in refs)]
        texts=[row.get('text') or '' for row in facts if row.get('kind')=='action'
               and not row.get('uncertain') and not row.get('analysis_only')]
        if (not texts or history.intersection(refs) or any(_HISTORICAL.search(t) or DISTINCT.search(t)
                                                         or _DISTINCT.search(t) for t in texts)):
            result.append(a)
            continue
        signature=key(a)
        matches=index.get(signature,[])
        # An identical, distinctive outfit in two original actions can
        # have different model-written event names or stage labels.
        script=None
        if names.get(owner) and _scoped_look(a):
            precise=set(_signatures(refs,blocks,history,names[owner]).values())
            if len(precise)==1:
                fields=definition(a)
                script=(owner,precise.pop(),str(fields.get('color') or '').strip().casefold(),
                        str(fields.get('visual_age') or '').strip().casefold())
                if not matches:
                    matches=by_script.get(script,[])
        state=False
        if defaults is not None and not event_slot(a) and any(state_change(t) for t in texts) and not any(WEARING.search(t) for t in texts):
            matches=_state_look(options[owner],texts,defaults.get(aid))
            state=True
        if len(matches)!=1:
            if signature and not state and any(WEARING.search(t) for t in texts):
                index[signature].append(aid)
            if script and not state:
                by_script[script].append(aid)
            additions[aid]=len(result)
            result.append(a)
            continue
        canonical=matches[0]
        if canonical in additions:
            pos=additions[canonical]
            first=result[pos]
            combined=list(dict.fromkeys(_evidence(first,blocks)+refs))
            fields=definition(first)
            use=dict(fields.get('usage_rules') or {})
            use.update(evidence_paragraph_ids=combined,episode_ids=list(dict.fromkeys(ref.split(':')[0] for ref in combined)))
            result[pos]={**first,'evidence':combined,'definition':{**fields,'usage_rules':use}}
        changes[aid]={'code':'reuse_outfit_state' if state else 'reuse_identical_design',
                      'original':aid,'canonical':canonical,'source_refs':refs}
    return result,changes


def reuse(request, prior, delta, rows, scoped_sources, frozen_versions, read_sources):
    delta,rows,notes=_by_source(request,prior,delta,rows,scoped_sources,frozen_versions,read_sources)
    if request.get('catalog_costume_continuity') or not delta['new_assets']:
        return delta,rows,notes
    targets={t['gap_id']:t for t in request['payload']['gap_targets']}
    by_id={a['asset_id']:a for a in prior}
    blocks=_source_blocks(scoped_sources)
    eligible=set()
    defaults={}
    for a in delta['new_assets']:
        aid=a['asset_id']
        owner=a.get('parent_asset_id')
        if aid in by_id or owner not in by_id or a.get('asset_type')!='LOOK' or not special(a):
            continue
        linked=[row for row in rows if isinstance(row.get('asset_ids'),list) and aid in row['asset_ids']]
        if not any(row['outcome']=='added' for row in linked):continue
        anchors=[targets[row['gap_id']] for row in linked]
        if any(row['asset_ids']!=[aid] or row['outcome'] not in ('added','reuse')
               or t['kind']!='MISSING_LOOK' or (t.get('target_person_ref') or t.get('target_ref') or
                (owner if t.get('visible_without_look')==[owner] else None))!=owner
               for row,t in zip(linked,anchors)):continue
        refs=set(_evidence(a,blocks))
        allowed=set().union(*(t['allowed_evidence_ids'] for t in anchors))
        if not refs or not refs<=allowed:continue
        eligible.add(aid)
        daily={t.get('daily_look_default') for t in anchors}
        if len(daily)==1:defaults[aid]=next(iter(daily))
    if not eligible:return delta,rows,notes
    retained,changes=combine_designs(delta['new_assets'],blocks,eligible,prior,defaults)
    if not changes:return delta,rows,notes
    decisions=[]
    for row in rows:
        ids=row['asset_ids']
        if isinstance(ids,list) and len(ids)==1 and isinstance(ids[0],str) and ids[0] in changes:
            row={**row,'asset_ids':[changes[ids[0]]['canonical']],'outcome':'reuse',
                 'reason':'同一人物沿用原造型，动作与衣物状态依本场原文保留。'}
        decisions.append(row)
    writable=(set(request['payload'].get('writable_existing_asset_ids') or ())
              if request.get('catalog_update_scope_contract') else set(by_id))
    updates=list(delta['existing_updates'])
    for change in changes.values():
        canonical=change['canonical']
        if canonical in writable and change['code']!='reuse_outfit_state':
            refs=change['source_refs']
            updates.append({'asset_id':canonical,'episode_ids':list(dict.fromkeys(r.split(':')[0] for r in refs)),
                            'evidence_paragraph_ids':refs})
    return {**delta,'new_assets':retained,'existing_updates':updates},decisions,[*notes,*changes.values()]


def _by_source(request, prior, delta, rows, scoped_sources, frozen_versions, read_sources):
    """Project only source-proven duplicate additions into normal reuse decisions."""
    if request.get('catalog_costume_continuity'):
        return delta, rows, []
    owners = {a['asset_id']: a for a in prior if a['asset_type'] == 'CHARACTER'}
    prior_ids = {a['asset_id'] for a in prior}
    possible = [a for a in delta['new_assets'] if isinstance(a, dict) and isinstance(a.get('asset_id'), str)
                and a['asset_id'] not in prior_ids and _scoped_look(a) and a.get('parent_asset_id') in owners]
    if not possible:
        return delta, rows, []
    requested_owners = {a['parent_asset_id'] for a in possible}
    writable = (set(request['payload'].get('writable_existing_asset_ids') or ())
                if request.get('catalog_update_scope_contract') else prior_ids)
    existing = [a for a in prior if a['asset_id'] in writable
                and a.get('parent_asset_id') in requested_owners and _scoped_look(a)]
    if not existing:
        return delta, rows, []

    unique_names = _unique_wearers(owners)
    available = {s['episode_id']: s for s in scoped_sources}
    needed = {ref.split(':', 1)[0] for asset in existing for ref in look_evidence(asset)
              if ':' in ref} & frozen_versions.keys()
    outside = needed - available.keys()
    if outside:
        available.update((source['episode_id'], source) for source in read_sources(outside))
    current_blocks = _source_blocks(scoped_sources)
    locked_blocks = _source_blocks([source for eid, source in available.items()
                                    if eid in frozen_versions and source.get('locked_version') == frozen_versions[eid]])
    current_history = _historical_actions(current_blocks)
    locked_history = _historical_actions(locked_blocks)
    matches = defaultdict(list)
    for asset in existing:
        owner = asset['parent_asset_id']
        if unique_names[owner]:
            found = _signatures(_evidence(asset, locked_blocks), locked_blocks, locked_history, unique_names[owner])
            garments = set(found.values())
            if len(garments) == 1:
                matches[owner, next(iter(garments))].append(asset['asset_id'])

    targets = {t['gap_id']:t for t in request['payload']['gap_targets']}
    counts = Counter(a['asset_id'] for a in delta['new_assets']
                     if isinstance(a, dict) and isinstance(a.get('asset_id'), str))
    related = defaultdict(list)
    for row in rows:
        if isinstance(row['asset_ids'], list):
            for aid in row['asset_ids']:
                if isinstance(aid, str):
                    related[aid].append(row)
    updates, changes, replacements = [], [], {}
    for asset in possible:
        aid, owner = asset['asset_id'], asset['parent_asset_id']
        decisions = related[aid]
        if counts[aid] != 1 or not unique_names[owner] or not decisions:
            continue
        if not all(row['asset_ids'] == [aid] and row['outcome'] in ('added', 'reuse')
                   and (target := targets[row['gap_id']])['kind'] == 'MISSING_LOOK'
                   and ((target.get('target_person_ref') or target.get('target_ref')) == owner
                        or not (target.get('target_person_ref') or target.get('target_ref'))
                        and target.get('visible_without_look') == [owner]) for row in decisions):
            continue
        allowed = {ref for row in decisions for ref in targets[row['gap_id']]['allowed_evidence_ids']}
        refs = [ref for ref in _evidence(asset, current_blocks) if ref in allowed]
        found = _signatures(refs, current_blocks, current_history, unique_names[owner])
        garments = set(found.values())
        if len(garments) != 1 or not any(
                row['outcome'] == 'added' and found.keys() & set(targets[row['gap_id']]['allowed_evidence_ids'])
                for row in decisions):
            continue
        candidates = matches[owner, next(iter(garments))]
        if len(candidates) != 1:
            continue
        canonical = candidates[0]
        replacements[aid] = canonical
        updates.append({'asset_id':canonical, 'episode_ids':list(dict.fromkeys(ref.split(':', 1)[0] for ref in refs)),
                        'evidence_paragraph_ids':refs})
        changes.append({'code':'reuse_source_scene_look', 'original':aid, 'canonical':canonical,
                        'source_refs':list(found)})
    if not replacements:
        return delta, rows, []
    projected = []
    for row in rows:
        ids = row['asset_ids']
        if isinstance(ids, list) and len(ids) == 1 and isinstance(ids[0], str) and ids[0] in replacements:
            row = {**row, 'asset_ids':[replacements[ids[0]]], 'outcome':'reuse',
                   'reason':'冻结原稿已明示同一人物穿着相同款式，沿用已有造型并增加实际适用范围。'}
        projected.append(row)
    return {**delta, 'new_assets':[a for a in delta['new_assets'] if not isinstance(a, dict)
                                 or a.get('asset_id') not in replacements],
            'existing_updates':[*delta['existing_updates'], *updates]}, projected, changes


_DECLARED_REUSE=re.compile(r'沿用(?:已有|既有|原有|原来|之前|同一)|复用(?:已有|既有|原有|同一)|\b(?:reus(?:e|es|ing) (?:the )?(?:same|existing|original)|same (?:outfit|look) as)\b',re.I)


def consolidate_declared_reuse(plan, read_sources):
    """Coalesce an explicitly re-used daily LOOK only at first assembly.

    Never rewrite a prior published catalog, an issued batch, or a stage. Keep
    the cited late-scene action on the original outfit even when the daily
    default now points to a different outfit.
    """
    assets=plan['assets']
    by_design=defaultdict(list)
    proposals=[]
    for a in assets:
        if a.get('asset_type')!='LOOK' or not (key:=design_key(a)):continue
        d=definition(a)
        if d.get('condition') not in (None,'','整洁日常','日常','常态') or d.get('crowd_reference') or d.get('identity_reference_mode') not in (None,'character','本人'):continue
        if not key[1]:continue
        owner=a.get('parent_asset_id')
        if not owner:continue
        if d.get('daily_story_stage') in ('EARLY','MIDDLE','LATE') and not special(a):
            by_design[owner,key[:2]].append((a,key))
        elif (d.get('look_slot')==SOURCE_SCENE_LOOK and not d.get('daily_story_stage') and
              _DECLARED_REUSE.search(str(d.get('description') or a.get('description') or ''))):
            proposals.append((a,key))
    if not proposals:return []
    blocks=_source_blocks(read_sources())
    past=_historical_actions(blocks)
    changes={}
    for row,key in proposals:
        owner=row['parent_asset_id']
        matches=by_design.get((owner,key[:2]),[])
        if len(matches)!=1:continue
        original,base_key=matches[0]
        if any(value and value!=base_key[i] for i,value in enumerate(key) if i>=2):continue
        if any(definition(row).get(k) and definition(row)[k]!=definition(original).get(k)
               for k in ('own_face_description','stable_visual_attributes','setting_context')):continue
        refs=_evidence(row,blocks)
        if not refs or past.intersection(refs):continue
        evidence=[blocks[e][r] for e,r in (k.split(':',1) for k in refs)]
        if any(b.get('kind')!='action' or b.get('uncertain') or b.get('analysis_only') or
               _HISTORICAL.search(b['text']) or DISTINCT.search(b['text']) or _DISTINCT.search(b['text']) for b in evidence):continue
        if not any(WEARING.search(b['text']) for b in evidence):continue
        if any(not isinstance(x,str) for x in original.get('evidence',[])):continue
        aid=row['asset_id'];canonical=original['asset_id']
        changes[aid]=dict(code='reuse_declared_daily',original=aid,canonical=canonical,source_refs=refs)
        d=original['definition'];use=d.setdefault('usage_rules',{})
        original['evidence']=list(dict.fromkeys([*(original.get('evidence') or []),*refs]))
        use['evidence_paragraph_ids']=list(dict.fromkeys([*(use.get('evidence_paragraph_ids') or []),*refs]))
        use['episode_ids']=list(dict.fromkeys([*(use.get('episode_ids') or []),*(r.split(':')[0] for r in refs)]))
    if not changes:return []
    def project(ids):
        return list(dict.fromkeys(changes[x]['canonical'] if x in changes else x for x in ids))
    for ep in plan['relationships']['episodes'].values():
        for scene in ep['scenes']:
            for actor in scene['people']:
                if actor.get('look_refs'):actor['look_refs']=project(actor['look_refs'])
            for fact in scene.get('catalog_review_bindings') or []:
                if isinstance(fact,dict) and fact.get('asset_ids'):fact['asset_ids']=project(fact['asset_ids'])
    plan['assets']=[a for a in assets if a['asset_id'] not in changes]
    counts=Counter(a.get('parent_asset_id') for a in plan['assets'] if a.get('asset_type')=='LOOK')
    for a in plan['assets']:
        if a.get('asset_type')=='CHARACTER' and 'wardrobe_look_count' in definition(a):
            a['definition']['wardrobe_look_count']=counts[a['asset_id']]
    return list(changes.values())
