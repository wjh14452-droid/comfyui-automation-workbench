"""Derive one immutable view of scene assignments from the confirmed source.

Only indexed action evidence links two existing, owned looks or existing forms.
An ordinary costume change never creates a new actor. A return is local to an
episode and the same physical space. Screenings and spoken speculation do not
establish a change.
"""
from collections import defaultdict
import json
import re

from .missing_look import definition
from .presence import presence_type
from .catalog_scope_evidence import _person_names
from .catalog_wardrobe import _named_disguise

POLICY='R52_SCENE_TIMELINE_V2'
_COLOR_PREFIX=re.compile(r'^(?:(?:纯|深|浅)?[银金灰白黑赤红棕蓝绿紫黄青褐铜橙粉]{1,2}(?:色的?)?|(?:(?:light|dark) )?(?:silver|golden|white|grey|gray|black|red|blue|brown)[ -]+)(?=.{2,}$)')


def _form_vocabulary(asset):
    # A catalog can describe a form by color while its action only gives
    # the concrete noun. Never shorten an identity or a person's name.
    terms=_forms(asset)
    if terms.intersection(_HUMAN):return terms
    return terms | {_COLOR_PREFIX.sub('',term) for term in terms}

_EVENT=re.compile(r'现出|露出|恢复|还原|变回|变成|变为|化(?:为|成|作|身|[\u4e00-\u9fff])|变身|解除|褪去|卸下|揭下|摘下|'
                  r'\b(?:reveal|resume|turn|shift|change|return|transform|become|unmask|remove)s?\b',re.I)
_NEGATIVE=re.compile(r'[?？]|尚未|还没|未曾|并未|没有|不曾|并非|疑似|仿佛|似乎|试图|未能|准备|打算|如果|以为|不是|想要|险些|差点|即将|将要|'
                     r'\b(?:if|may|might|could|will|never|not|no|tries to|about to|seems?|pretends?|imagines?|fails? to|almost)\b',re.I)
_PART=re.compile(r'手指|手臂|眼睛|瞳孔|利爪|指甲|发丝|头发|耳朵|尾巴|翅膀|局部|一只手|'
                 r'\b(?:claws?|eyes?|arms?|ears?|tail|hand|wings?|fingers?|paws?|partially)\b',re.I)
_HUMAN={'human','adult','child','boy','girl','person','人形','人类','成人','儿童','幼年','成年'}
_BODY=r'(?:身形|样貌|模样|真容|真身|本来面目|面庞|原貌|原本的样子|真实面容|真实面貌)'
_EVENT_WORD=re.compile(r'(?:化为|化成|变身为|变为|变回|化作|恢复(?:为|成)?|还原(?:为|成)?|变成|化身(?:为)?|化(?!妆))'
                       r'|(?:turns?|changes?|transforms?|shifts?) (?:back )?into |(?:resumes?|becomes?|returns? to) ',re.I)
_BACKGROUND=re.compile(r'闪回背景|回忆背景|梦境背景|地点未明|未指明地点|地点不详|未明确地点|'
                       r'\b(?:unspecified|unidentified|unknown) (?:place|location|background)\b|(?:flashback|dream) backdrop',re.I)
_TIME_JUMP=re.compile(r'次日|第二天|翌日|翌晨|数日后|多年后|(?:天|年|小时|月|周)后|\b(?:next (?:morning|day)|days? later|later that)\b',re.I)


def _plain(text):
    return re.sub(r'“[^”]*”|「[^」]*」|"[^"\r\n]*"', '', text)


def _clauses(text):
    return (s.strip() for s in re.split(r'[。；！!;\n]|(?<=[?？])|(?<=[a-zA-Z])\.\s+',_plain(text))
            if s.strip() and not _NEGATIVE.search(s))


def _names_pattern(names):
    names=sorted({n for n in names if isinstance(n,str) and len(n.strip())>=2},key=len,reverse=True)
    return r'(?<![a-z])(?:'+'|'.join(map(re.escape,names))+r')(?![a-z])' if names else None


def _revealed(text,names):
    actor=_names_pattern(names)
    if not actor:return False
    for clause in _clauses(text):
        if re.search(r'(?:现出|露出|变回|恢复|还原)(?:了|成)?\s*'+actor+r'(?:本人)?的'+_BODY,clause,re.I):
            return True
        if re.search(actor+r'\s*(?:终于|随即|慢慢|渐渐|一把|一下子|已|重新)?(?:'
                r'(?:现出|露出|恢复|还原)(?:了)?'+_BODY+r'|(?:卸下|揭下|解除|褪去)(?:了)?(?:脸上的)?(?:伪装|易容|假面具|人皮面具)|'
                r'(?:reveals?|resumes?|returns? to) (?:his|her|their) (?:true|real|original) (?:face|form|identity)|'
                r'(?:removes?|drops?) (?:his|her|their) disguise|unmasks? (?:himself|herself|themselves))',clause,re.I):
            return True
    return False


def _reveal(scene,actions,assets,defaults):
    if not any(_EVENT.search(txt) for _,txt in actions):return
    for i,person in enumerate(scene.get('people') or ()):
        if presence_type(person)!='visible' or '换装界点[' in (person.get('presence_rule') or ''):continue
        who=person.get('person_ref')
        refs=person.get('look_refs') or []
        if not refs or len(refs)>2 or not assets.get(who):continue
        options=[ref for ref in refs if definition(assets.get(ref,{})).get('look_slot')=='SOURCE_SCENE'
                 and assets.get(ref,{}).get('parent_asset_id')==who]
        if len(options)!=1:continue
        mask=options[0]
        normal=[ref for ref in refs if ref!=mask] or defaults.get(who,[])
        if len(normal)!=1 or assets.get(normal[0],{}).get('parent_asset_id')!=who:continue
        actor=assets[who]
        for n,(pid,text) in enumerate(actions):
            if not _EVENT.search(text) or not _revealed(text,_person_names(actor)):continue
            earlier=[s for _,s in actions[:n] if not _NEGATIVE.search(s)]
            if not _named_disguise(assets[mask],actor,earlier):continue
            rule=(person.get('presence_rule') or '').strip()
            scene['people'][i]={**person,'look_refs':[mask,normal[0]],
                'presence_rule':(rule+f' 换装界点[{pid}]。揭示前用第一套，揭示后用本人第二套。').strip()}
            break


def _background(scene,assets):
    refs=scene.get('location_refs') or []
    if len(refs)<2 or scene.get('time_layer') not in ('FLASHBACK','DREAM'):return
    ids=set(scene.get('source_paragraph_ids') or ())
    candidates={r.get('location_ref') for r in scene.get('location_evidence') or ()
                if set(r.get('source_evidence_ids') or ()) & ids}
    if len(candidates)!=1:return
    loc=next(iter(candidates))
    if loc not in refs or not _BACKGROUND.search(assets.get(loc,{}).get('name') or ''):return
    visible=[a for a in scene.get('people') or () if presence_type(a)=='visible']
    if visible and all(p.get('location_refs')==[loc] for p in visible) and all(
            not p.get('location_refs') or p['location_refs']==[loc] for p in scene.get('people',())):
        scene['location_refs']=[loc]


def _forms(asset):
    """Use the catalog's own form labels in either language, with no story-specific vocabulary."""
    fields=definition(asset)
    form=str(fields.get('visual_form') or '').casefold().strip()
    if not form:return set()
    if form in _HUMAN:
        return {form,'人形','人身','人类形态','人类模样','human','human form','正常人形',
                *({'小男孩','小女孩','孩童模样'} if form in {'child','boy','girl','儿童','幼年'} else set())}
    label=(asset.get('name') or '').casefold().replace(str(fields.get('source_name') or '').casefold(),'')
    words={form, *re.split(r'[\s·（()）\[\]【】/·_—-]+',label)}
    # Catalog names such as "纸鹤形态" or "metal form" are the source vocabulary.
    return {re.sub(r'(?:形态|形象|形|状态|本体| form)$','',w).strip() for w in words if w.strip()}-{''}


def _changes(text,actor,vocabulary,others):
    name=_names_pattern([actor])
    if not name:return
    for clause in _clauses(text):
        for hit in _EVENT_WORD.finditer(clause):
            before=clause[:hit.start()]
            who=list(re.finditer(name,before,re.I))
            if not who:continue
            gap=before[who[-1].end():]
            if _PART.search(re.split(r'[，,]',gap)[-1]):continue
            if len(gap)>35 or re.search(r'(?:看着|看见|让|要求|帮助|希望|想象|阻止|命令|[“「”」])|\b(?:asks?|wants?|helps?|watches?|sees?)\b',gap,re.I):continue
            if any(n.casefold() in gap.casefold() for n in others if len(n)>1):continue
            raw=clause[hit.end():].casefold()
            targets=set()
            for target,names in vocabulary.items():
                for label in names:
                    pattern=(r'^\s*(?:了)?(?:一(?:头|只|位|名|条|匹|个)|(?:his|her|their|a|an|the)\s+)?'
                             r'(?:原本的|原来的|本来的|巨大(?:的)?|巨|全身的|(?:纯)?[金银黑白红蓝灰](?:色的?)?|原有的|真实的|(?:original|true|real|giant|large|black|white|silver|golden)\s+)?'
                             +re.escape(label)+r'(?:形态|模样|形|状态|本体| form)?(?=$|[，,。；;\s！!、]|后|并|扑|走|冲|飞|猛|朝|落|站|奔|的瞬间)')
                    if re.match(pattern,raw):
                        targets.add(target)
                        break
            if len(targets)==1:
                yield next(iter(targets))


# A bare transformation ("shifts", "化形") gives an action but no destination.
# Require an exact paragraph witness belonging to one specific catalog form.
_BARE_ACTION=re.compile(r'化形|变身|变形|\b(?:shifts|transforms|shapeshifts)\b',re.I)
_BARE_SHIFT=re.compile(
    r'^(?:突然|瞬间|随即|立刻|猛地|当即|迅速|立即|缓缓|再次|\s)*'
    r'(?:化形|变身|变形|(?:suddenly\s+)?(?:shifts|transforms|shapeshifts))'
    r'(?=[，,。.!！；;、]|$)', re.I)


def witnessed_changes(text, actor, vocabulary, others, pid, people):
    direct=set(_changes(text,actor,vocabulary,others))
    if direct:return direct
    name=_names_pattern([actor])
    if not name or not pid or not re.fullmatch(r'P[0-9]+',pid):return set()
    witnessed=False
    for clause in _clauses(text):
        for match in re.finditer(name,clause,re.I):
            prefix=clause[:match.start()].strip(' ▲△★*-')
            if prefix and not re.search(r'[，,、]\s*$',prefix):continue
            if _BARE_SHIFT.match(clause[match.end():]):
                witnessed=True
                break
    if not witnessed:return set()
    destinations=set()
    for person in people:
        ref=person.get('person_ref')
        if ref not in vocabulary or presence_type(person)!='visible':continue
        rule=person.get('presence_rule') or ''
        for anchor in re.finditer(r'(?<![A-Za-z0-9])'+re.escape(pid)+r'(?![0-9])',rule):
            suffix=re.split(r'P[0-9]+|[，,；;。!\n]',rule[anchor.end():],maxsplit=1)[0].strip(' ：:，,处')
            if not _EVENT_WORD.match(suffix):continue
            targets=set(_changes(actor+' '+suffix,actor,vocabulary,others))
            if targets=={ref}:destinations.add(ref)
            elif targets:return set()
    return destinations


def _bind_phases(scene, phases, actors, label):
    """Retain the reviewed speaker. Only its explicit visual representation can change."""
    original=scene.get('catalog_review_bindings') or []
    updated=[]
    for row in original:
        anchors=row.get('source_paragraph_ids') or []
        chosen=row.get('asset_ids') or []
        if (not anchors or row.get('resolution')!='visual_person'
                or (row.get('source_name') or '').casefold()!=label.casefold()
                or len(chosen)!=1 or chosen[0] not in actors or any(pid not in phases for pid in anchors)):
            updated.append(row)
            continue
        # Split at the physical change, preserving all original evidence IDs and order.
        previous=None
        for pid in anchors:
            ref=phases[pid]
            if ref!=previous:
                updated.append({**row,'asset_ids':[ref],'source_paragraph_ids':[]})
                previous=ref
            updated[-1]['source_paragraph_ids'].append(pid)
    if updated!=original:scene['catalog_review_bindings']=updated


def _project_forms(scenes, actions, assets, *, legacy=False):
    groups=defaultdict(dict)
    names=set()
    for i,scene in enumerate(scenes):
        for row in scene.get('people',()):
            who=row.get('person_ref')
            asset=assets.get(who,{})
            names.update(_person_names(asset))
            fields=definition(asset)
            key=fields.get('form_identity')
            label=fields.get('source_name')
            if not (key and label and fields.get('visual_form')):continue
            refs=row.get('look_refs') or []
            if (presence_type(row)!='visible' or len(refs)!=1 or
                    assets.get(refs[0],{}).get('parent_asset_id')!=who):continue
            groups[key,label].setdefault(who,[]).append((i,row))
    for (_,label),pair in groups.items():
        if len(pair)!=2:continue
        vocabulary={who:(_forms if legacy else _form_vocabulary)(assets[who]) for who in pair}
        if not all(vocabulary.values()) or all(v.intersection(_HUMAN) for v in vocabulary.values()):continue
        others=names-set.union(*(_person_names(assets[who]) for who in pair))
        for i,scene in enumerate(scenes):
            loc=scene.get('location_refs') or []
            ids=scene.get('source_paragraph_ids') or []
            if len(loc)!=1 or scene.get('time_layer')!='PRESENT' or not ids:continue
            if not any(_EVENT_WORD.search(actions.get(k,'')) or _BARE_ACTION.search(actions.get(k,'')) for k in ids):continue
            here={r['person_ref']:r for r in scene.get('people',()) if r.get('person_ref') in pair}
            if not here or any(presence_type(row)!='visible' or len(row.get('look_refs') or [])!=1
                               or (row.get('location_refs') and row['location_refs']!=loc) for row in here.values()):continue
            # Link only to a contiguous neighbour or to the explicit reality anchor.
            def connected(j,row):
                other=scenes[j]
                if other.get('time_layer')!='PRESENT' or other.get('location_refs')!=loc:return False
                if row.get('location_refs') and row['location_refs']!=loc:return False
                if j==i:return True
                if scene.get('return_to'):
                    return j<i and other.get('scene_id')==scene['return_to']
                if abs(j-i)!=1:return False
                later=scenes[max(j,i)]
                return not any(_TIME_JUMP.search(actions.get(k,'')) for k in later.get('source_paragraph_ids',()))
            assigned={who:[(j,r) for j,r in rows if connected(j,r)] for who,rows in pair.items()}
            if not all(assigned.values()):continue
            missing=set(pair)-set(here)
            if any(len({tuple(r['look_refs']) for _,r in assigned[who]})!=1 for who in missing):continue
            witnesses={pid for rows in assigned.values() for _,r in rows
                       for pid in re.findall(r'P[0-9]+',r.get('presence_rule') or '')}
            changes={}
            evidence=[row for rows in assigned.values() for _,row in rows]
            for pid in ids:
                if pid not in witnesses:continue
                targets=witnessed_changes(actions.get(pid,''),label,vocabulary,others,pid,evidence)
                if len(targets)>1:
                    changes.clear()
                    break
                if targets:changes[pid]=next(iter(targets))
            if not changes:continue
            initial,=set(pair)-{next(iter(changes.values()))}
            # Adjacent evidence must agree with the direction of the change.
            if missing:
                other=next(iter(missing))
                if scene.get('return_to') and other==initial:
                    # A cast list containing both forms is not proof of which
                    # one survived a cut. Respect an explicit outgoing window.
                    anchor=next((scenes[j] for j,_ in assigned[other] if j<i),None)
                    if anchor:
                        listed={p.get('person_ref') for p in anchor.get('people',())}
                        ends=anchor.get('source_paragraph_ids') or []
                        windows=anchor.get('source_form_windows') or ()
                        live={r.get('person_ref') for r in windows
                              if ends and ends[-1] in r.get('source_paragraph_ids',())}
                        if (set(pair)<=listed or live.intersection(pair)) and live.intersection(pair)!={other}:
                            continue
                # A transformation and its reversal can both occur after the
                # flashback. The returning form may occupy only the middle.
                middle=(scene.get('return_to') and len(changes)>=2
                        and other not in (initial, changes[next(reversed(changes))])
                        and other in changes.values()
                        and any(j<i and scenes[j].get('scene_id')==scene['return_to']
                                for j,_ in assigned[other]))
                if not middle and not any((j<i and other==initial) or (j>i and other==changes[next(reversed(changes))])
                                          for j,_ in assigned[other]):continue
            phase=initial
            phases={}
            for pid in ids:
                phase=changes.get(pid,phase)
                phases[pid]=phase
            if set(phases.values())!=set(pair):continue
            if missing:
                donor=assigned[other][0][1]
                scene['people'].append({**donor,'location_refs':list(loc),'look_refs':list(donor['look_refs']),
                    'presence_rule':'同一身份的连续形态，仅按原文界点出镜。'+ '、'.join(changes)})
            timeline={row['person_ref']:row['source_paragraph_ids'] for row in scene.get('source_form_windows',())}
            timeline.update({who:[pid for pid in ids if phases[pid]==who] for who in pair})
            scene['source_form_windows']=[{'person_ref':ref,'source_paragraph_ids':span} for ref,span in timeline.items()]
            _bind_phases(scene,phases,set(pair),label)


def legacy_return_scopes(payload, project, episode_id):
    """Read compatibility for pre-timeline boards. Preserve saved voices and plans."""
    board=(project.get('storyboards') or {}).get(episode_id) or {}
    if not board or board.get('scene_timeline_policy')==POLICY:return
    rel=payload.get('formal_scene_relationships') or {}
    episode=rel.get('episode') or {}
    saved=((project.get('relationships') or {}).get('episodes') or {}).get(episode_id) or {}
    rows=saved.get('scenes') or []
    if not episode.get('scenes') or not any(s.get('return_to') for s in rows):return
    actions={r['paragraph_id']:r.get('text') or '' for r in payload.get('source_units',())
             if r.get('kind')=='action' and r.get('paragraph_id')
             and not r.get('uncertain') and not r.get('analysis_only')}
    if not any(_EVENT_WORD.search(t) or _BARE_ACTION.search(t) for t in actions.values()):return
    catalog={a['asset_id']:a for a in project.get('assets',()) if a.get('asset_id')}
    issued=defaultdict(list)
    for b in payload.get('visual_binding_directory',()):
        if b.get('binding_ref'):
            issued[b.get('person_ref'),b.get('look_ref')].append(b['binding_ref'])
    projected=[{**s,'people':list(s.get('people') or ())} for s in rows]
    _project_forms(projected, actions, catalog)
    originals={s.get('scene_id'):s for s in rows}
    projections={s.get('scene_id'):s for s in projected}
    output=[]
    for scene in episode['scenes']:
        sid=scene.get('scene_id')
        prior=originals.get(sid,{})
        new=projections.get(sid,{})
        if (not prior.get('return_to') or sid not in payload.get('locked_scene_cast_ids',())
                or prior.get('source_paragraph_ids')!=scene.get('source_paragraph_ids')
                or prior.get('location_refs')!=scene.get('location_refs')):
            output.append(scene)
            continue
        present={r.get('person_ref') for r in prior.get('people',())}
        hidden={r.get('person_ref') for off in payload.get('nonvisual_scene_people',())
                if off.get('scene_id')==sid for r in off.get('people',())}
        existing={r['person_ref'] for r in scene.get('source_form_windows') or ()}
        add=[];windows=[]
        for member in new.get('people',()):
            who=member.get('person_ref')
            if who in present or who in hidden or len(member.get('look_refs') or ())!=1:continue
            refs=issued.get((who,member['look_refs'][0]),[])
            if len(refs)!=1:continue
            family=definition(catalog[who]).get('form_identity')
            pair=[r for r in new.get('source_form_windows',())
                  if family and definition(catalog.get(r['person_ref'],{})).get('form_identity')==family]
            actors={r['person_ref'] for r in pair}
            if (len(actors)!=2 or who not in actors or not actors.intersection(present)
                    or actors.intersection(existing)):continue
            add.append({**member,'binding_refs':list(refs)})
            windows.extend(pair)
        if add:
            scene={**scene,'people':[*scene.get('people',()),*add],
                   'source_form_windows':[*scene.get('source_form_windows',()),*windows]}
        output.append(scene)
    if output!=episode['scenes']:
        payload['formal_scene_relationships']={**rel,'episode':{**episode,'scenes':output}}


def resolve(project, relations=None, *, changes=None):
    """Copy on write. Resolve on the original confirmed actions, before any rendering variant."""
    if relations is None:
        relations=(project.get('relationships') or {}).get('episodes') or {}
    result=relations
    assets=defaults=None
    for ep in project.get('episodes') or ():
        eid=ep.get('id')
        entry=relations.get(eid)
        if not isinstance(entry,dict) or not entry.get('scenes'):continue
        # A legacy locked storyboard must retain its historical scope on readback.
        if ((project.get('storyboards') or {}).get(eid) and not project.get('scene_timeline_policy') and not project['storyboards'][eid].get('scene_timeline_policy')
                and project.get('_new_storyboard_policy_episode')!=eid):
            continue
        text=ep.get('text') or ''
        event=_EVENT.search(text) or _BARE_ACTION.search(text)
        background=any(s.get('time_layer') in ('FLASHBACK','DREAM') and len(s.get('location_refs') or [])>1
                       for s in entry['scenes'])
        if not event and not background:continue
        if assets is None:
            assets={a['asset_id']:a for a in project.get('assets',[]) if a.get('asset_id')}
            defaults=defaultdict(list)
            for ref,asset in assets.items():
                if asset.get('asset_type')=='LOOK' and definition(asset).get('look_slot')=='LOOK_A':
                    defaults[asset.get('parent_asset_id')].append(ref)
        actions={}
        if event:
            from . import native
            parsed=json.loads(native._draft_row(eid,native._row_spec(project,ep))['draft'])
            actions={b['id']:b.get('text','') for b in parsed['blocks'] if b.get('kind')=='action'
                     and not b.get('uncertain') and not b.get('analysis_only')}
        scenes=[{**s,'people':list(s.get('people') or [])} for s in entry['scenes']]
        for scene in scenes:
            if background:_background(scene,assets)
            if actions:
                _reveal(scene,[(pid,actions[pid]) for pid in scene.get('source_paragraph_ids',()) if pid in actions],
                        assets,defaults)
        if actions:
            board=(project.get('storyboards') or {}).get(eid)
            legacy=bool(board and board.get('scene_timeline_policy')!=POLICY
                        and project.get('_new_storyboard_policy_episode')!=eid)
            _project_forms(scenes,actions,assets,legacy=legacy)
        if scenes==entry['scenes']:continue
        if result is relations:result=dict(relations)
        result[eid]={**entry,'scenes':scenes}
        if changes is not None:
            for old,new in zip(entry['scenes'],scenes):
                if old==new:continue
                changes.append(dict(episode_id=eid,scene_id=new['scene_id'],
                               fields=[k for k in ('people','source_form_windows','location_refs','catalog_review_bindings')
                                       if old.get(k)!=new.get(k)]))
    return result


def align(project,plan,job):
    """Commit only at the existing relationship publication boundary."""
    changes=[]
    table=plan['relationships']
    context={**project,'assets':plan['assets'],'relationships':table}
    resolved=resolve(context,changes=changes)
    if changes:
        table['episodes']=resolved
        job.setdefault('artifacts',{})['scene_timeline']=changes
    return bool(changes)
