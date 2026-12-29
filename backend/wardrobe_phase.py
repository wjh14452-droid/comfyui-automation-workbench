"""Close evidence-backed wardrobe gaps against the ordered, full series.

This runs on an unpublished planning candidate, before a paid catalog retry.
The source establishes role changes, not fabric or colour. Asset choices remain
scoped to a wearer and time layer. Nothing here edits a provider receipt.
"""
import copy
import re
from collections import defaultdict
from dataclasses import dataclass

from . import native
from .catalog_scope_evidence import _person_names
from .missing_look import _source_blocks, definition
from .outfit_policy import inventory, special
from .presence import presence_type
from .relationship_look_continuity import _BREAK, _FORM, _CHANGE, _wardrobe_change, _transition
from .source_evidence_refs import local_evidence_ids

POLICY = 'verified_role_wardrobe_v1'

# A change of venue, a dirty face, torn fabric or an injury is never proof.
_SIGN = re.compile(r'制服|军装|警服|礼服|正装|官袍|官服|龙袍|王袍|朝服|朝袍|冕服|法袍|'
                   r'\b(?:uniform|regalia|court dress|ceremonial robes?|royal robes?)\b',re.I)
_CELL = re.compile(r'牢房|地牢|死牢|监牢|牢狱|监狱|囚室|囚牢|囚车|看守所|拘留所|'
                   r'\b(?:prison cell|jail cell|dungeon|solitary confinement)\b',re.I)
_CAPTIVE = re.compile(r'被囚|在押|囚徒|囚犯|囚禁|服刑|镣铐|沦为阶下囚|被关押|阶下囚|'
                      r'\b(?:prisoner|detainee|captive|imprisoned|incarcerated|shackled)\b',re.I)
_FORMER = re.compile(r'曾经|昔日|曾是|废黜|废王|失势|被罢免|被革职|被免职|被撤职|被剥夺|褫夺|'
                     r'\b(?:deposed|disgraced|former|dethroned|dismissed from office)\b',re.I)
_ESCAPE = re.compile(r'越狱|逃狱|逃出(?:了)?(?:地牢|监狱|囚牢|牢房)|在逃|逃犯|逃亡|亡命|'
                     r'\b(?:fugitive|escaped? from (?:the )?(?:prison|jail|dungeon)|broke out of (?:prison|jail))\b',re.I)
_NEG = re.compile(r'并未|没有|不曾|假装|假设|假如|想象|计划|据说|似乎|准备|试图|并非|传闻|'
                  r'\b(?:if|plans? to|never|not|might|allegedly|pretends? to)\b',re.I)
_SWITCH = re.compile(r'换回|换掉|改穿|改扮|乔装|扮成|易容|穿回|换装|换上|更衣|另换|脱掉|'
                     r'\b(?:changes? into|disguised as|puts? on|changes? (?:his|her|their) clothes)\b',re.I)
_REENTRY = re.compile(r'重获自由|官复原职|出狱|获释|释放出狱|重登王位|恢复身份|被捕入狱|'
                      r'\b(?:released from (?:jail|prison)|reinstated|back in office)\b',re.I)
_BRIDGE = re.compile(r'延续|承接|紧接|接上|沿用|仍穿|未换装|接续|同一(?:套|事件|身)|保持原|'
                     r'\b(?:continues?|same outfit|still wearing|without changing)\b',re.I)
_LOOK_STATUS = re.compile(r'闪回|回忆|梦境|梦中|旧照片|录像回放|历史画面|变身|化身|乔装|易容|冒充|'
                          r'\b(?:flashback|dream|replay|disguise|impersonat\w+)\b',re.I)
_PRESENT = ('PRESENT','REALITY','现实')


def _valid(row):
    return not (row.get('analysis_only') or row.get('uncertain'))


def _marker(names):
    tokens=[re.escape(n) for n in sorted(names,key=len,reverse=True) if len(n)>=2]
    if not tokens:return None
    return re.compile(r"(?<![A-Za-z0-9])(?:"+'|'.join(tokens)+r")(?![A-Za-z0-9甲乙丙丁])",re.I)


def _single(names,all_names,owner,text):
    """A named loss or status cue must be attributable to this wearer."""
    return bool(names and names.search(text) and not _NEG.search(text)
                and not any(other!=owner and pattern and pattern.search(text)
                            for other,pattern in all_names.items()))


def _removed(text,actor):
    """Removing one named uniform cannot invalidate other clothes."""
    name=actor.pattern
    return bool(re.search(r'(?:扒下|脱下|剥去|剥下|扯下|脱掉|被夺去|夺走|收走|除去)[^，。；,;\n]{0,12}'+name+
                     r'(?:身上|所穿|穿着|的|那件|那身|华丽|原有|全套|\s){0,8}[^，。；,;\n]{0,8}(?:制服|军装|警服|官服|官袍|朝服|王袍|龙袍|礼服)|'
                     +name+r'[^，。；,;\n]{0,9}(?:脱下|被扒下|被剥去|失去|脱掉|交还|被革去|脱去|is stripped of|removes|hands back)'
                     r'[^，。；,;\n]{0,24}(?:制服|军装|警服|官服|官袍|朝服|王袍|龙袍|礼服|uniform|regalia|royal robes?)',text,re.I))


def _range(look):
    rules=definition(look).get('usage_rules') or {}
    refs=[r for r in look.get('evidence',[]) if isinstance(r,str) and ':'in r]
    return set(rules.get('episode_ids') or ()) | {r.split(':',1)[0] for r in refs}


def _text(row):
    return str(row.get('text','')).strip()


def _outfit_text(a):
    return ' '.join(str(v or '') for v in (a.get('name'),a.get('description'),definition(a).get('wardrobe_base')))


def _named_rows(sc,pattern):
    return [r for r in sc['rows'] if r['kind']=='action' and _valid(r)
            and pattern.search(_text(r))]


def _phase_cue(sc,who,names,removed,episode_rows):
    """Require a present, visible action and an independent identity/status signal."""
    pattern=names[who]
    if not pattern:return None
    rows=_named_rows(sc,pattern)
    for r in rows:
        whole=_text(r)
        if not _single(pattern,names,who,whole):continue
        # Match the actual wearer, not an event in a neighboring clause,
        # a person being watched, or a quotation about someone else.
        parts=[s for s in re.split(r'[，,；;。!！?？\n]',whole) if pattern.search(s)]
        if len(parts)!=1:continue
        text=parts[0]
        if re.search(r'看着|看见|发现|追赶|追捕|听闻|听说|谈起|谈到|说出|读出|指着|审讯|提到|报告|押解|监视|[“”「」"]|\b(?:watches|sees|hunts|reports|observes|claims)\b',whole,re.I):continue
        if re.search(r'探监|探视|审问|巡视|视察|押送|看守牢|探望|\b(?:visits?|visitor|inspects?|interrogates?)\b',whole,re.I):continue
        if _CELL.search(whole) and (_CAPTIVE.search(text) or
                (_FORMER.search(text) and re.search(r'披头散发|蜷缩|倒在|伏在|蹲在|蓬头垢面|dishevelled|disheveled|cowering',text,re.I))):
            return 'custody',r['id'],None
        if _CAPTIVE.search(text) and any(_CELL.search(_text(b)) for b in sc['rows'] if b['kind']=='scene'):
            return 'custody',r['id'],None
        if _ESCAPE.search(text) and (
                _ESCAPE.search(text[pattern.search(text).end():]) or
                re.search(r'(?:逃犯|越狱的|越狱后(?:的)?|在逃的|fugitive)\s*$',text[:pattern.search(text).start()],re.I)):
            return 'flight',r['id'],None
        if removed and _FORMER.search(text):return 'civilian',r['id'],None
        # A line alone never establishes a change of wardrobe. Require a prior
        # on-camera removal AND a present named emergence corroborated in script.
        if removed and re.search(r'钻出|爬出|逃出|逃离|潜入|逃进|窜出|\b(?:emerges?|crawls? out|flees)\b',text,re.I):
            for b in episode_rows:
                if b['kind'] not in ('action','dialogue') or not _valid(b):continue
                body=re.sub(r'^[^:：]{1,50}[:：]','',_text(b)) if b['kind']=='dialogue' else _text(b)
                if (_ESCAPE.search(body) and _single(pattern,names,who,body)
                        and not re.search(r'[?？]|传言|怀疑|could|perhaps',body,re.I)):
                    return 'flight',r['id'],b['id']
    return None


def _safe(sc,who,actors,names,events,historical):
    scene=sc['scene']
    if scene.get('time_layer') not in _PRESENT or scene.get('return_to'):return False
    if any(r.get('uncertain') and r.get('kind') in ('action','scene') for r in sc['rows']):return False
    if sc['person'].get('presence_type')!='visible' or len(sc['person'].get('look_refs') or [])>1:return False
    other=[ns for a,ns in actors.items() if a!=who]
    for b in sc['rows']:
        full=sc['episode_id']+':'+b['id']
        if full in historical or who in events.get(full,((),()))[0]:return False
        if b['kind'] not in ('scene','action','narration'):continue
        text=_text(b)
        if _LOOK_STATUS.search(text) or _BREAK.search(text) or _REENTRY.search(text):return False
        if b['kind']=='action' and any(_wardrobe_change(text,actors[who],other,rx,keep_layers=True)
                                      for rx in (_FORM,_CHANGE,_SWITCH)):return False
    return True


def _records(sources,episodes,blocks,owners):
    by_person=defaultdict(list)
    for ix,source in enumerate(sources):
        eid=source['episode_id']
        for scene in episodes[eid]['scenes']:
            rows=[blocks[eid][pid] for pid in scene['source_paragraph_ids']]
            for person in scene.get('people',[]):
                who=person.get('person_ref')
                if who not in owners or presence_type(person)!='visible':continue
                by_person[who].append(dict(episode_id=eid,order=ix,scene=scene,rows=rows,person=person))
    return by_person


def _continuation(left,right,who,actors):
    if right['order']-left['order'] not in (0,1):return False
    present={p['person_ref'] for p in right['scene']['people'] if presence_type(p)=='visible'}
    others=[actors[a] for a in present if a!=who and a in actors]
    if _transition(left,right,actors[who],others):return True
    # A verified continuity note may bridge a change of set when the same
    # performer remains visible in consecutive scenes and there is no new cue.

    note=str(right['person'].get('presence_rule') or '')
    if (_BRIDGE.search(note) and not re.search(r'未延续|不承接|并非|另一天|新的一天|已换装|不沿用|不得沿用|禁止沿用',note)):
        return True
    # A cut in the middle of a physical action can hide the actor for part
    # of the new shot. Require the same location, not just the same cast.
    if not set(left['scene'].get('location_refs',())) & set(right['scene'].get('location_refs',())):return False
    prior='\n'.join(_text(r) for r in left['rows'] if r['kind']=='action')
    start='\n'.join([_text(r) for r in right['rows'] if r['kind']=='action'][:4])
    return any(re.search(cue,prior[-240:],re.I) and re.search(cue,start,re.I) for cue in
               (r'下坠|坠落|跌落|直坠|半空中|\bfalling\b',r'追逐|追赶|追击|\bchasing\b',
                r'挟持|劫持|人质|\bhostage\b',r'扭打|缠斗|厮打|\bgrappling\b'))


def _scope(sc,who,actor):
    # A source line may mention a speaker or victim before the person
    # physically appears. Never cite only a voice, title or cast list.
    rows=[r for r in _named_rows(sc,actor) if not re.search(
        r'画外|画外音|传来.{0,24}(?:叫|声音|话音)|声源|回声|\boff.screen\b',_text(r),re.I)]
    if not rows:return None
    return sc['episode_id']+':'+rows[0]['id']


def _carry(previous, current, who, actors, names, events, historical, by_id, order, removed):
    """Carry a single supported look over a verified action, including a move."""
    if (not previous or previous['scene'].get('time_layer') not in _PRESENT
            or previous['scene'].get('return_to') or not _continuation(previous,current,who,actors)):
        return None
    refs=previous['person'].get('look_refs') or []
    if len(refs)!=1:return None
    item=by_id.get(refs[0],{})
    if item.get('asset_type')!='LOOK' or item.get('parent_asset_id')!=who:return None
    if removed and _SIGN.search(_outfit_text(item)):return None
    if not _safe(previous,who,actors,names,events,historical):return None
    times=[order[x] for x in _range(item) if x in order]
    if not times or min(times)>previous['order']:return None
    if special(item) and previous['episode_id'] not in _range(item):return None
    ref=_scope(current,who,names[who])
    if not ref:return None
    # A different explicitly scoped design wins over a carry.
    for other in by_id.values():
        if (other.get('parent_asset_id')==who and other.get('asset_type')=='LOOK'
                and other['asset_id']!=refs[0] and current['episode_id'] in _range(other)):
            return None
    return refs[0],ref


def _phase_style(phase):
    # Cut, materials and colour are explicitly proposed, not attributed to
    # a source line. Do not encode transient injury, dirt or hair as clothing.
    return {
        'flight':('逃亡期便装','暗灰棕','素面粗布上衣，收束袖口，深色长裤与旧靴，腰间用简朴布带收束。'),
        'custody':('羁押期素衣','灰褐','褪色粗布宽松素衣，领口自然松垮，配同色直筒长裤，朴素无饰。'),
        'civilian':('卸任后便装','深灰','低饱和素色布衣与长裤，利落朴实，符合原稿时代及生活条件。')
    }[phase]


def _look(used,person,phase,refs):
    from .catalog_ownership import next_id
    from .outfit_selection_rules import SOURCE_SCENE_LOOK
    name,color,base=_phase_style(phase)
    aid=next_id(used,'LOOK')
    owner=person['asset_id']
    fields={'character_name':person['name'],'source_name':definition(person).get('source_name') or person['name'],
            'description_origin':'design_suggestion','look_slot':SOURCE_SCENE_LOOK,
            'identity_reference_mode':'parent_character','wardrobe_base':base,'color':color,
            'usage_rules':{'episode_ids':list(dict.fromkeys(r.split(':',1)[0] for r in refs)),
                           'evidence_paragraph_ids':refs.copy(),'phases':['source_scene'],'special_trigger':name}}
    return dict(asset_id=aid,asset_type='LOOK',name=name,parent_asset_id=owner,scope='GLOBAL',
                definition_status='LOCKED',description=f'{person["name"]}的{name}。服装款式和配色均为制作设计建议。',
                evidence=refs.copy(),definition=fields)


def _candidates(looks,order,at,removed,phase):
    """Discard out-of-period event wear. Keep a compatible ordinary option."""
    routine=[]
    for row in looks:
        ids=[order[e] for e in _range(row) if e in order]
        if special(row):
            if not ids or min(ids)<=at<=max(ids):return None
            continue
        if not ids or at in ids:return None
        if min(ids)>at:continue
        if _SIGN.search(_outfit_text(row)) and (removed or phase in ('custody','flight')):
            continue
        routine.append(row['asset_id'])
    if len(routine)>1:return None
    return routine or []


def _link(entry,sc,who):
    """Only source-addressed, unambiguous gaps may be resolved."""
    eid=sc['episode_id'];pids=sc['scene']['source_paragraph_ids']
    return [h for h in entry.get('unresolved',[]) if h.get('kind')=='MISSING_LOOK'
            and h.get('target_ref')==who and h.get('source_evidence_ids')
            and len(local_evidence_ids(h.get('source_evidence_ids',[]),eid,pids))==len(set(h['source_evidence_ids']))]


@dataclass(frozen=True)
class Proposal:
    aid: str
    owner: str
    trigger: str
    evidence: tuple
    signature: str

    def matches(self,row,refs):
        return (row.get('parent_asset_id')==self.owner and row.get('asset_id')==self.aid
                and self.trigger in refs and set(refs)==set(self.evidence)
                and definition(row).get('description_origin')=='design_suggestion'
                and native.digest(row)==self.signature)


def _project(staging,sources):
    """Project verified phase decisions onto a private copy of a complete plan."""
    from .catalog_wardrobe import _historical_scope_refs,check_wardrobe
    from .scene_resolution import event_index
    from .planning_batches import digest,assemble_batches
    from .catalog_gap_closure import targets
    frozen=staging['frozen']
    catalog=frozen['catalog']
    if digest(catalog)!=frozen['catalog_sha256']:return []
    if frozen['source_versions']!={s['episode_id']:s['locked_version'] for s in sources}:return []
    if len(sources)!=len(frozen['source_versions']):return []
    assemble_batches(frozen,staging['batches'])
    entries={e:ep for b in staging['batches'] for e,ep in b['relationships']['episodes'].items()}
    if not any(presence_type(r)=='visible' and not r.get('look_refs')
               for e in entries.values() if e.get('unresolved')
               for scene in e.get('scenes',[]) for r in scene.get('people',[])):return []
    holes=targets(staging,list(entries),remaining=True)
    eligible={(t['episode_id'],t['scene_id'],t.get('target_person_ref')) for t in holes.values()
              if t['kind']=='MISSING_LOOK' and t.get('target_ref')==t.get('target_person_ref')}
    owners={t['target_person_ref'] for t in holes.values() if t['kind']=='MISSING_LOOK'
            and t.get('target_person_ref') and t.get('target_person_ref')==t.get('target_ref')}
    if not owners:return []
    previous=copy.deepcopy(catalog)
    people={a['asset_id']:a for a in catalog if a.get('asset_type')=='CHARACTER'}
    actors={who:_person_names(a) for who,a in people.items()}
    names={a:_marker(ns) for a,ns in actors.items()}
    blocks=_source_blocks(sources)
    event=event_index(sources,blocks,list(people.values()))
    historical=_historical_scope_refs(blocks)
    order={s['episode_id']:i for i,s in enumerate(sources)}
    stock=inventory(catalog)
    by_id={a['asset_id']:a for a in catalog}
    certificate={}
    decisions=[]
    sequences=_records(sources,entries,blocks,owners)
    for who,seq in sorted(sequences.items()):
        person=people.get(who)
        if not person or not names.get(who):continue
        fields=definition(person)
        if (fields.get('crowd_reference') or fields.get('group_visual_policy') or
                fields.get('visual_reference_required') is False or fields.get('members')):continue
        owned=[by_id[k] for k in stock[who]['look_ids']]
        if not owned:continue
        removed=None
        for i,sc in enumerate(seq):
            eid=sc['episode_id'];scene=sc['scene'];actor=names[who]
            if scene.get('time_layer') not in _PRESENT:continue
            for row in _named_rows(sc,actor):
                tx=_text(row)
                if _removed(tx,actor) and not _NEG.search(tx) and not _LOOK_STATUS.search(tx):
                    removed=eid+':'+row['id']
                elif _REENTRY.search(tx) or _SWITCH.search(tx):removed=None
            if (eid,scene['scene_id'],who) not in eligible:continue
            if sc['person'].get('look_refs') or not _link(entries[eid],sc,who):continue
            if not _safe(sc,who,actors,names,event,historical):continue
            cue=_phase_cue(sc,who,names,removed,list(blocks[eid].values()))
            if not cue:
                carry=_carry(seq[i-1] if i else None,sc,who,actors,names,event,historical,by_id,order,removed)
                if not carry:continue
                aid,ref=carry
                entry=entries[eid]
                for link in _link(entry,sc,who):entry['unresolved'].remove(link)
                sc['person']['look_refs']=[aid]
                decisions.append(dict(person_ref=who,episode_id=eid,scene_id=scene['scene_id'],
                                      look_ref=aid,previous=[],source_ref=ref,phase='continuous_action',
                                      from_scene=seq[i-1]['scene']['scene_id'],design_suggestion=False))
                continue
            phase,pid,corroboration=cue
            preferred=_candidates(owned,order,sc['order'],removed,phase)
            if preferred is None or (not preferred and stock[who]['remaining']==0):continue
            # Do not overwrite a specific same-scene design, approval, costume
            # change or independently supported in-period choice.
            chain=[];refs=[]
            for part in seq[i:]:
                e=part['episode_id'];bound=part['person'].get('look_refs') or []
                if not _safe(part,who,actors,names,event,historical):break
                if chain:
                    if not _continuation(chain[-1],part,who,actors):break
                    change=_phase_cue(part,who,names,removed,list(blocks[e].values()))
                    if change and change[0]!=phase:break
                if bound:
                    aid=bound[0]
                    if aid not in by_id or by_id[aid].get('parent_asset_id')!=who:break
                    looks=by_id[aid];scope=[order[c] for c in _range(looks) if c in order]
                    if (aid not in preferred and not (scope and min(scope)>order[e]) and
                            not (removed and _SIGN.search(_outfit_text(looks)) and scope and max(scope)<sc['order'])):break
                elif (e,part['scene']['scene_id'],who) not in eligible or not _link(entries[e],part,who):break
                ref=e+':'+pid if not chain else _scope(part,who,actor)
                if not ref:break
                chain.append(part);refs.append(ref)
            if not chain:continue
            if preferred:
                aid=preferred[0]
            else:
                design=_look(by_id,person,phase,refs)
                aid=design['asset_id']
                certificate[aid]=Proposal(aid,who,refs[0],tuple(refs),native.digest(design))
                by_id[aid]=design
                catalog.append(design)
                owned.append(design)
                if stock[who]['remaining'] is not None:stock[who]['remaining']-=1
                person['definition']={**fields,'wardrobe_look_count':len(owned)}
            for part,ref in zip(chain,refs):
                e=part['episode_id'];sid=part['scene']['scene_id']
                row=part['person'];old=row.get('look_refs',[])
                entry=entries[e]
                links=_link(entry,part,who)
                for link in links:entry['unresolved'].remove(link)
                row['look_refs']=[aid]
                decisions.append(dict(person_ref=who,episode_id=e,scene_id=sid,look_ref=aid,
                                      previous=old,source_ref=ref,phase=phase,role_loss=removed,
                                      corroboration=(eid+':'+corroboration if corroboration else None),
                                      design_suggestion=not preferred))
    if not decisions:return []
    check_wardrobe(previous,catalog,sources,scene_repair=True,phase_proofs=certificate)
    frozen['catalog_sha256']=digest(catalog)
    for batch in staging['batches']:batch['catalog_sha256']=frozen['catalog_sha256']
    return decisions


def resolve_before_retry(auto, flow, project):
    """Use only committed source and provisional bindings; never change a live shot."""
    from .continuous_text import enabled
    from . import flow_planning as planning
    from .catalog_gap_closure import targets
    from .gap_continuity import anchor
    old=project.get('planning_staging') or {}
    draft=project.get('draft') or {}
    frozen=old.get('frozen') or {}
    if (not enabled(flow) or not flow.get('batch_policy') or flow.get('status')!='ACTIVE'
            or flow.get('stage')!='plan' or flow.get('plan_phase')!='relationships'
            or project.get('assets') or project.get('storyboards') or project.get('asset_prompts')
            or old.get('catalog_gap_decisions') or old.get('relationship_followups')
            or not draft.get('confirmed') or draft.get('source_stale')
            or not old.get('draft_version') or old['draft_version']!=draft.get('confirmed_version')
            or old.get('source_basis')!=planning.planning_source_basis(project)
            or flow.get('version')!=project.get('version') or not frozen.get('source_versions')):
        return False
    if not any(h.get('kind')=='MISSING_LOOK' for b in old['batches']
               for ep in b['relationships']['episodes'].values() for h in ep.get('unresolved',[])):
        return False
    staging=copy.deepcopy(old)
    sources=planning.planning_sources(project)
    decisions=_project(staging,sources)
    if not decisions:return False
    keys={(r['episode_id'],r['scene_id'],r['person_ref']) for r in decisions}
    previous=targets(old,list(frozen['source_versions']),remaining=True)
    closed=[t for t in previous.values() if t['kind']=='MISSING_LOOK'
            and (t['episode_id'],t['scene_id'],t.get('target_person_ref')) in keys]
    if not closed:return False
    for t in closed:
        for gid in (t['gap_id'],t.get('legacy_gap_id')):
            staging.get('catalog_gap_pending_feedback',{}).pop(gid,None)
    history=staging.get('catalog_gap_history',{})
    for gid,row in list(history.items()):
        if (row.get('kind')=='MISSING_LOOK' and
                (row.get('episode_id'),row.get('scene_id'),row.get('target_ref')) in keys):
            del history[gid]
    # Share the normal final assembly, prop/cast alignment and full validation.
    # On any exception the surrounding project transaction rolls back.
    candidate=copy.deepcopy(project)
    candidate['planning_staging']=staging
    audit={'batch_policy':flow['batch_policy'],'artifacts':{}}
    planning.store_relationship_batches(auto.engine,candidate,audit,{},staging)
    if candidate.get('planning_staging') and not any(
            v.get('unresolved') for b in staging['batches'] for v in b['relationships']['episodes'].values()):
        raise ValueError('场次造型复核后仍未通过完整验收。')
    auto.store.checkpoint(project,'verified_role_wardrobe')
    candidate['version']=project['version']
    project.clear()
    project.update(candidate)
    flow.setdefault('wardrobe_phase_resolutions',[]).append(dict(
        policy=POLICY,version=project['version'],decisions=decisions,
        closed_gap_ids=[t['gap_id'] for t in closed]))
    for t in closed:flow.get('catalog_gap_progress',{}).pop(anchor(t),None)
    deferred=[t for t in flow.get('catalog_gap_deferred_scenes',[]) if not any(
        (z['episode_id'],z['scene_id'],z['kind'])==(t['episode_id'],t['scene_id'],t['kind']) for z in closed)]
    if deferred:flow['catalog_gap_deferred_scenes']=deferred
    else:flow.pop('catalog_gap_deferred_scenes',None)
    flow.update(version=project['version'],error=None)
    if not project.get('planning_staging'):
        flow.pop('plan_phase',None)
        flow.pop('catalog_reconcile_active',None)
        if flow.pop('stop_after_plan',False):flow.update(status='PAUSED',error=None)
        flow['stage']='asset_prompts'
    return True

