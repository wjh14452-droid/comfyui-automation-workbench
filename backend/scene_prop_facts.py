"""One visual source index for the model and scene publication; no new assets."""
import re
from collections import defaultdict
from .missing_look import definition, _source_blocks
from .catalog_system_screen import is_system_screen
from .source_evidence_refs import local_evidence_ids

# Short labels and generic devices need source-specific evidence. A second
# phone, ring or document is not interchangeable with a selected plot item.
_GENERIC=re.compile(r'手机|电话|照片|卡片|纸张|戒指|手链|项链|信封|钥匙|文件|书|证件|电脑|phone|photo|file|ring|key|letter|screen|device|prop|key prop',re.I)
_HANDLING=re.compile(r'拿|持|取|递|抽出|交给|握|举|攥|伸手|翻|掏|剪断|使用|捡|抚|摸|戴|挂|亮起|屏幕|播着|亮着|放在|摆在|放下|拨|掀|打开|抓|甩|手里|手中|看着|特写|展示|\b(?:holding|holds?|takes?|hands?|picks?|opens?|wears?|uses?|shows?|touches?|carries|displays?)\b',re.I)
_REPORT=re.compile(r'说起|讲述|提起|谈起|提到|想起|回想|念出|复述|回忆着|并未|没有|没带|不见|并无|并没|找不到|不在|并不|不再|并非|并没有|想要|\b(?:mentions?|discusses?|recalls?|talks? about|without|no longer|missing)\b',re.I)
_RECALL=re.compile(r'往事|回忆|回想|当时|那时|当年|曾经|上次|\b(?:remember|the moment you|used to|back then|last time|told me about)\b',re.I)
_CONTINUED=re.compile(r'那(?:个|条|部|台|张|枚|把|件|只|一)|同一|仍然?|还在|手里的|手里那|手中的|接续|继续|依旧|\b(?:same|still|that)\b',re.I)


def _forms(asset):
    data=definition(asset)
    names=[asset.get('name'),data.get('source_name')]
    if isinstance(data.get('aliases'),list):names+=data['aliases']
    kind=str(data.get('entity_kind') or '')
    if re.fullmatch(r'[A-Z]+(?:_[A-Z]+)+',kind):names.append(kind.replace('_',' '))
    return {v.strip().casefold() for v in names if isinstance(v,str) and len(v.strip())>=2
            and not _GENERIC.fullmatch(v.strip())}


def _has(text,name):
    if name.isascii():return bool(re.search(r'(?<![a-z0-9])'+re.escape(name)+r'(?![a-z0-9])',text))
    return name in text


def _parts(row):
    # A spoken sentence is never a physical appearance. A direction such as
    # "医生（举起验血单）" remains an action and is judged independently.
    text=(row.get('text') or '').strip().casefold()
    if row.get('analysis_only') or row.get('uncertain'):return '',''
    if row.get('kind')=='action':
        return text,''
    if row.get('kind')=='dialogue':
        head=re.split('[:：]',text,1)[0]
        return ' '.join(re.findall(r'[（(]([^()（）]+)[）)]',head)),text
    return '',''


def visual_index(catalog,sources,eligible):
    blocks=_source_blocks(sources)
    selected={x['asset_id']:x for x in catalog if x.get('asset_type')=='PROP'
              and x['asset_id'] in eligible and not is_system_screen(x)}
    owners=defaultdict(set)
    for asset in catalog:
        if asset.get('asset_type')=='PROP':
            for name in _forms(asset):owners[name].add(asset['asset_id'])
    result={}
    for aid,asset in selected.items():
        names={name for name in _forms(asset) if owners[name]=={aid}}
        if not names:continue
        labels={x for x in names if len(x)>=3 and not x.endswith('手机')}
        tails={x[-2:] for x in names if not x.isascii() and len(x)>2}
        usage=definition(asset).get('usage_rules') or {}
        if not isinstance(usage,dict):usage={}
        proof=list(asset.get('evidence') or ())+list(usage.get('evidence_paragraph_ids') or ())
        proof=[r for r in proof if isinstance(r,str) and ':' in r]
        visible=set();mentioned=set();near=set();continued=set()
        for eid,rows in blocks.items():
            anchored=set(local_evidence_ids(proof,eid,list(rows)))
            for pid,row in rows.items():
                act,speech=_parts(row)
                ref=eid+':'+pid
                if speech and any(_has(speech,n) for n in names) and _RECALL.search(speech):
                    mentioned.add(ref)
                if not act:continue
                exact=any(_has(act,n) for n in names)
                short=any(n in act for n in tails)
                if exact or short:near.add(ref)
                if not (exact or short):continue
                # Negation is local to the clause containing the item.
                # e.g. “没有说话，抽出了雪茄剪” describes a visible object.
                clauses=[c for c in re.split(r'[，,。；;！!?？]',act) if
                         any(_has(c,n) for n in names) or any(n in c for n in tails)]
                act=' '.join(c for c in clauses if not _REPORT.search(c))
                if not act:continue
                exact=any(_has(act,n) for n in names)
                short=any(n in act for n in tails)
                if pid in anchored and (exact or short and _HANDLING.search(act)):
                    visible.add(ref)
                elif any(_has(act,n) for n in labels) and _HANDLING.search(act):
                    visible.add(ref)
                elif short and _HANDLING.search(act) and _CONTINUED.search(act):
                    continued.add(ref)
        result[aid]=(visible,mentioned,near,continued)
    # A shared generic anchor ("that phone") cannot select two
    # independently designed items. Keep only uniquely named matches.
    by_ref=defaultdict(list)
    for aid,(visible,*_) in result.items():
        for ref in visible:by_ref[ref].append(aid)
    for ref,items in by_ref.items():
        if len(items)<2:continue
        eid,pid=ref.split(':',1)
        act,_=_parts(blocks[eid][pid])
        for aid in items:
            if not any(owners[n]=={aid} and _has(act,n) for n in _forms(selected[aid])):
                result[aid][0].discard(ref)
    return result


def hints(catalog,sources,eligible):
    return {aid:sorted(shown) for aid,(shown,*_) in visual_index(catalog,sources,eligible).items() if shown}


def reconcile(plan,sources):
    from .planning import available_scene_prop_ids
    from .relationship_look_continuity import _same_episode_order,_positive_time
    from .scene_cast_facts import _CUT
    catalog=plan['assets']
    facts=visual_index(catalog,sources,set(available_scene_prop_ids(catalog)))
    if not facts:return []
    blocks=_source_blocks(sources)
    proof=[];last=None
    for eid,entry in sorted(plan['relationships']['episodes'].items()):
        for scene in entry.get('scenes',()):
            if 'prop_refs' not in scene:continue
            keys=scene.get('source_paragraph_ids',[])
            refs={eid+':'+pid for pid in keys}
            rows=[blocks[eid][pid] for pid in keys if pid in blocks.get(eid,{})]
            stamp=_positive_time(rows)
            places=set(scene.get('location_refs',()))
            people={x.get('person_ref') for x in scene.get('people',()) if x.get('person_ref') and x.get('presence_type')=='visible'}
            current=scene.get('time_layer')=='PRESENT'
            shared=(last and current and people&last[4] and places&last[1] and stamp and stamp==last[2]
                    and _same_episode_order(last[0],eid) and not any(
                        _CUT.search(r.get('text','')) for r in rows if r.get('kind') in ('action','scene')))
            original=scene['prop_refs']
            output=list(original)
            carry=[]
            for aid,(visible,mentioned,near,continued) in facts.items():
                show=visible&refs
                if show and aid not in output:
                    output.append(aid)
                elif shared and aid in last[3] and continued&refs and not show:
                    carry.append(aid)
                elif (mentioned&refs and not near&refs and aid in output and
                      not any(_CONTINUED.search(_parts(r)[0]) and _HANDLING.search(_parts(r)[0]) for r in rows)):
                    output.remove(aid)
            # A weak same-item cue cannot displace a different selected prop.
            if len(carry)==1 and not output:output.extend(carry)
            if output!=original:
                scene['prop_refs']=output
                proof.append(dict(scene_id=scene['scene_id'],reason='visible_prop_sources',
                                  previous=original,prop_refs=list(output)))
            if current:last=(eid,places,stamp,output,people)
    return proof
