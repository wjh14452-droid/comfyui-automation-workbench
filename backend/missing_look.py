"""Technical CHARACTER/LOOK closure; never infer visibility or create designs."""
import copy
import json
import re


def definition(asset):
    value=asset.get('definition') or {}
    if isinstance(value,str):
        try:value=json.loads(value)
        except ValueError:return {}
    return value if isinstance(value,dict) else {}


def look_options(catalog):
    from group_vehicle_asset_policy import group_look
    result={a['asset_id']:[] for a in catalog if isinstance(a,dict) and a.get('asset_type')=='CHARACTER'}
    for asset in catalog:
        if not isinstance(asset,dict) or asset.get('asset_type')!='LOOK':continue
        aid=asset.get('asset_id');owner=asset.get('parent_asset_id')
        if owner in result:result[owner].append(aid)
        if group_look(asset):
            for member in definition(asset)['group_visual_policy']['members']:
                ref=member.get('character_ref') if isinstance(member,dict) else None
                if ref in result and aid not in result[ref]:result[ref].append(aid)
    return result


def _source_blocks(sources):
    blocks={}
    for source in sources:
        draft=source.get('draft') or {}
        if isinstance(draft,str):
            try:draft=json.loads(draft)
            except ValueError:continue
        if not isinstance(draft,dict):continue
        rows=draft.get('blocks')
        if not isinstance(rows,list):
            fields=draft.get('block_fields');values=draft.get('block_rows')
            rows=[dict(zip(fields,row)) for row in values if isinstance(row,list)] if isinstance(fields,list) and isinstance(values,list) else []
        blocks[source['episode_id']]={row['id']:row for row in rows
                                      if isinstance(row,dict) and isinstance(row.get('id'),str)}
    return blocks


def _evidence(asset, blocks):
    from .catalog_evidence import resolve_reference
    usage=definition(asset).get('usage_rules') or {}
    usage=usage if isinstance(usage,dict) else {}
    values=[]
    for refs in (asset.get('evidence'),usage.get('evidence_paragraph_ids')):
        if isinstance(refs,list):values.extend(ref for ref in refs if isinstance(ref,str))
    return list(dict.fromkeys(canonical for ref in values
                              if (canonical := resolve_reference(ref, blocks)) is not None))


def catalog_coverage_issues(catalog, sources=(), *, look_only=False, target_ids=None):
    """List mechanical gaps before any publish or paid correction."""
    from .source_scene_metadata import SCENE_NUMBER

    options=look_options(catalog)
    blocks=_source_blocks(sources)
    issues=[];locations=set()
    for asset in catalog:
        if not isinstance(asset,dict):continue
        fields=definition(asset)
        if asset.get('asset_type')=='LOCATION':
            usage=fields.get('usage_rules') or {}
            episode_ids=usage.get('episode_ids') if isinstance(usage,dict) else None
            if isinstance(episode_ids,list):locations.update(ep for ep in episode_ids if isinstance(ep,str))
            continue
        if asset.get('asset_type')!='CHARACTER' or (target_ids is not None and asset.get('asset_id') not in target_ids):continue
        value=fields.get('visual_reference_required')
        if value is not None and type(value) is not bool:
            raise ValueError('人物 visual_reference_required 必须为布尔值：'+asset['asset_id'])
        if value is True and not options.get(asset['asset_id']):
            refs=_evidence(asset,blocks)
            from .catalog_evidence import normalize_catalog_evidence
            _,_,unresolved=normalize_catalog_evidence(asset,sources)
            usage=fields.get('usage_rules') or {}
            declared=usage.get('episode_ids') if isinstance(usage,dict) else None
            declared=declared if isinstance(declared,list) else []
            episodes=sorted({ref.split(':',1)[0] for ref in refs}
                            | {ep for ep in declared if isinstance(ep,str) and ep in blocks})
            issues.append({'code':'MISSING_LOOK','asset_id':asset['asset_id'],'episode_ids':episodes,
                           'source_evidence_ids':refs,
                           **({'unresolved_source_evidence':unresolved} if unresolved else {}),
                           'message':'声明需要人物参考图，但没有所属LOOK或明确绑定的固定群像LOOK。请按确认稿补齐该人物所属造型。'})
    if look_only:return issues
    for episode, rows in blocks.items():
        headings=[episode+':'+pid for pid,row in rows.items()
                  if row.get('kind')=='scene' or (row.get('kind') in ('unknown','narration')
                  and isinstance(row.get('text'),str) and SCENE_NUMBER.match(row['text']))]
        if headings and episode not in locations:
            issues.append({'code':'MISSING_LOCATION_SCOPE','episode_ids':[episode],
                           'source_evidence_ids':headings,
                           'message':'本集有场次标题，但目录没有LOCATION登记适用于本集。先复用同一物理地点，再按原文补确实缺少的地点。'})
    return issues


def _name_key(name):
    if not isinstance(name,str):return ''
    def bracket(match):
        value=match.group()[1:-1]
        forms=re.findall(r'Q版|童年|幼年|少年|成年|老年|chibi|child',value,re.IGNORECASE)
        return '('+','.join(forms)+')' if forms else ''
    return re.sub(r'[（(][^()（）]*[）)]',bracket,name).strip().casefold()


def catalog_identity_review_hints(catalog, sources):
    """Supply identifiable source turns as review leads; never classify a role locally."""
    from source_voice_syntax_v4 import DEVICE_VOICE, block_voice_source
    blocks=_source_blocks(sources)
    names=set();issues=[]
    for asset in catalog:
        if asset.get('asset_type')!='CHARACTER':continue
        fields=definition(asset)
        aliases=fields.get('aliases')
        aliases=aliases if isinstance(aliases,list) else []
        owner_names={_name_key(name) for name in [asset.get('name'),fields.get('source_name'),*aliases]}-{''}
        names.update(owner_names)
        refs=_evidence(asset,blocks)
        episodes=sorted({ref.split(':',1)[0] for ref in refs})
        mismatched=[]
        for ref in refs:
            episode,pid=ref.split(':',1)
            row=blocks[episode][pid]
            speaker=_name_key(row.get('speaker'))
            if row.get('kind')=='dialogue' and speaker and owner_names and speaker not in owner_names:
                mismatched.append(ref)
        own_visual_context=any(blocks[ref.split(':',1)[0]][ref.split(':',1)[1]].get('kind') in ('action','narration') and
                               any(name in str(blocks[ref.split(':',1)[0]][ref.split(':',1)[1]].get('text','')).casefold() for name in owner_names)
                               for ref in refs)
        own_speech=any(blocks[ref.split(':',1)[0]][ref.split(':',1)[1]].get('kind')=='dialogue' and
                       _name_key(blocks[ref.split(':',1)[0]][ref.split(':',1)[1]].get('speaker')) in owner_names for ref in refs)
        if mismatched and not (own_visual_context or own_speech):
            issues.append({'code':'NON_OWNER_SPEECH_EVIDENCE','asset_id':asset['asset_id'],
                           'source_name':asset.get('name'),'episode_ids':episodes,'source_evidence_ids':refs,
                           'message':'部分证据登记的是他人的台词。核对同场动作、声音归属与身份。对白只提名或呼叫不证明人物出镜。'})
        notes=fields.get('source_notes') or []
        rationale=' '.join(str(value) for value in [fields.get('description'),notes])
        if len(episodes)>1 and re.search(r'(?:是否为|不推断为|未确立|暂不合并|不能确认|不得将)[^。；]{0,40}(?:同一|同一个)',rationale):
            issues.append({'code':'ROLE_IDENTITY_NEEDS_EVIDENCE','asset_id':asset['asset_id'],
                           'source_name':asset.get('name'),'episode_ids':episodes,'source_evidence_ids':refs,
                           'message':'候选把多个场次归在一个身份下，但自身说明未确认同一人。对照各场动作和对白，无法确认时分开登记，保留已正确的造型设计。'})
    unlinked={}
    for episode,rows in blocks.items():
        for pid,row in rows.items():
            name=row.get('speaker')
            label=_name_key(name)
            if (row.get('kind')!='dialogue' or not label or label in names or row.get('analysis_only')
                    or row.get('uncertain') or block_voice_source(row)==DEVICE_VOICE):continue
            entry=unlinked.setdefault(label,{'code':'UNLINKED_SOURCE_SPEAKER','source_name':name,
                'episode_ids':[],'source_evidence_ids':[],
                'message':'原文有独立说话人标签，候选名称和别名未匹配。结合场次核对是否已有身份、是否实际出镜；不要仅凭同名合并或创建造型。'})
            if episode not in entry['episode_ids']:
                entry['episode_ids'].append(episode)
                entry['source_evidence_ids'].append(episode+':'+pid)
    return issues+list(unlinked.values())


def normalize_missing_looks(relationships,catalog):
    result=copy.deepcopy(relationships);audit=[]
    options=look_options(catalog);ids={a['asset_id'] for a in catalog}
    for eid,entry in result.get('episodes',{}).items():
        if not isinstance(entry,dict) or not isinstance(entry.get('unresolved',[]),list):continue
        for scene in entry.get('scenes',[]):
            if not isinstance(scene,dict):continue
            scope=scene.get('source_paragraph_ids') or []
            evidence=[]
            for ref in scene.get('source_evidence_ids') or []:
                local=ref[len(eid)+1:] if isinstance(ref,str) and ref.startswith(eid+':') else ref
                if local in scope and local not in evidence:evidence.append(local)
            evidence=evidence or copy.deepcopy(scope)
            for person in scene.get('people',[]):
                if not isinstance(person,dict) or person.get('presence_type')!='visible':continue
                pid=person.get('person_ref');refs=person.get('look_refs')
                if pid not in options or options[pid] or not isinstance(refs,list) or not evidence:continue
                # A real but wrong-owner/type reference is not proof of a gap.
                if any(not isinstance(ref,str) or not ref or ref in ids for ref in refs):continue
                row={'episode_id':eid,'scene_id':scene.get('scene_id'),'person_ref':pid,
                     'rejected_look_refs':copy.deepcopy(refs),'source_evidence_ids':copy.deepcopy(evidence)}
                audit.append(row)
                person['look_refs']=[]
                hint={'kind':'MISSING_LOOK','target_ref':pid,'description':f'人物 {pid} 在本场被标为visible，但冻结目录没有其所属或明确绑定的固定群像LOOK；需先补充造型，再关联本场。',
                      'source_evidence_ids':copy.deepcopy(evidence)}
                unresolved=entry.setdefault('unresolved',[])
                if not any(isinstance(old,dict) and old.get('kind')=='MISSING_LOOK'
                           and old.get('target_ref')==pid
                           and set(old.get('source_evidence_ids') or ()) & set(evidence)
                           for old in unresolved):
                    unresolved.append(hint)
    return result,audit


def catalog_missing_look_requirements(staging,episode_ids):
    wanted=set(episode_ids)
    rows=[]
    for batch in staging.get('batches',[]):
        if not (set(batch.get('source_versions',{})) & wanted):continue
        proof=batch.get('missing_look_projection')
        if proof is None:
            # Legacy staged visible+empty relations carry the same mechanical
            # facts; reclassify the gap without changing their stored content.
            _,proof=normalize_missing_looks(batch.get('relationships') or {},(staging.get('frozen') or {}).get('catalog',[]))
        rows.extend(row for row in proof if row.get('episode_id') in wanted)
    if not rows:return []
    options=look_options((staging.get('frozen') or {}).get('catalog',[]))
    result=[];seen=set()
    for row in rows:
        key=(row.get('episode_id'),row.get('scene_id'),row.get('person_ref'))
        if key[2] in options and not options[key[2]] and key not in seen:
            result.append(copy.deepcopy(row));seen.add(key)
    return result
