"""Retain established opening LOOK choices for explicit scene continuations."""

import re
from . import native
from .presence import presence_type
from .scene_reference_integrity import continuation_ref, heading_number
from .catalog_scope_evidence import _person_names
from .relationship_look_continuity import (
    _actions, _BREAK, _CHANGE, _FORM, _HISTORICAL, _positive_time, _wardrobe_change, _ESTATE, _same_episode_order,
    _named_return, _actor_transforms, _RETURN,
)


_CONTINUE=re.compile(r'延续|承接|沿用|仍穿|continues? (?:in|wearing)|same (?:outfit|gown)',re.I)
_SWITCH=re.compile(r'换装|换成|换上|换下|改穿|穿回|重新穿|换衣|脱下|更衣|changes? (?:back )?into',re.I)

def _event_links(path,cast,names):
    """Resolve a face/base LOOK paired with a continued event outfit across rooms.

    Only an explicit continuation, a prior matching sole garment, and an unbroken
    time/place chain allow a single neutral intervening daily default to follow.
    """
    from .daily_wardrobe_stages import daily_stage
    from .outfit_policy import special
    from group_vehicle_asset_policy import group_look
    changes=[]
    if len(path)<2:return changes
    eid,scene,rows=path[-1]
    for actor in scene.get('people',()):
        owner=actor.get('person_ref')
        refs=actor.get('look_refs') or []
        note=actor.get('presence_rule') or ''
        if (presence_type(actor)!='visible' or len(refs)!=2 or not names.get(owner)
                or not _CONTINUE.search(note) or _SWITCH.search(note)):continue
        if not all(k in cast and cast[k].get('parent_asset_id')==owner and not group_look(cast[k]) for k in refs):continue
        events=[k for k in refs if special(cast[k]) and not daily_stage(cast[k])]
        if len(events)!=1 or sum(bool(daily_stage(cast[k])) for k in refs)!=1:continue
        chosen=events[0]
        estate=_ESTATE.match(scene.get('place') or '')
        stamp=_positive_time(rows)
        if not (estate and stamp):continue
        pending=[(eid,scene,actor)]
        next_id=eid
        for i in reversed(range(len(path))):
            ep,sc,blocks=path[i]
            if (sc.get('time_layer')!='PRESENT' or not _same_episode_order(ep,next_id)
                    or _positive_time(blocks)!=stamp or not (sc.get('place') or '').startswith(estate[1])):break
            next_id=ep
            spoken=[p for p in sc['people'] if p['person_ref']==owner and presence_type(p)=='visible']
            source='\n'.join(b.get('text','') for b in blocks if b.get('kind') in ('scene','action','narration'))
            if _BREAK.search(source) or _HISTORICAL.search(source):break
            if i<len(path)-1 and spoken and spoken[0].get('look_refs')==[chosen]:
                for e,s,p in pending:
                    changes.append(dict(episode_id=e,scene_id=s.get('scene_id'),person_ref=owner,
                                        original_look_refs=p['look_refs'],look_refs=[chosen],reason='event_outfit_continuation'))
                    p['look_refs']=[chosen]
                break
            others=[names[p['person_ref']] for p in sc['people'] if p['person_ref']!=owner and p['person_ref'] in names]
            if any(_wardrobe_change(source,names[owner],others,pattern) for pattern in (_CHANGE,_FORM)):break
            if i==len(path)-1 or not spoken:continue
            middle=spoken[0]
            if (len(pending)>1 or len(middle.get('look_refs') or [])!=1 or middle['look_refs'][0] not in refs
                    or middle['look_refs'][0]==chosen or _SWITCH.search(middle.get('presence_rule') or '')
                    or _CHANGE.search(middle.get('presence_rule') or '')):break
            pending.append((ep,sc,middle))
    return changes


def _returned_base(eid, scene, source, cast, names, last, returned):
    """Reject a stale event costume after a named change back to a known outfit.
    Track only that exact retired ID. Never overwrite a new outfit, group or flashback.
    """
    from .outfit_policy import special
    from .missing_look import definition
    from group_vehicle_asset_policy import group_look
    if scene.get('time_layer') not in (None,'PRESENT'):return []
    text = '\n'.join(row.get('text','') for row in _actions(source))
    if _BREAK.search('\n'.join(r.get('text','') for r in source if r.get('kind')=='scene') + '\n' + text[:120]):
        returned.clear()
    changes=[]
    for person in scene.get('people',()):
        owner=person.get('person_ref')
        if presence_type(person)!='visible' or owner not in names:continue
        refs=person.get('look_refs') or []
        previous=last.pop(owner,None)
        if (len(refs)!=1 or refs[0] not in cast or cast[refs[0]].get('parent_asset_id')!=owner
                or group_look(cast[refs[0]])):
            returned.pop(owner,None)
            continue
        current=refs[0]
        if _RETURN.search(text):
            unique=[n for n in names[owner] if sum(n in ns for ns in names.values())==1]
            preferred=_named_return(text,unique,[a for a in cast.values() if a.get('asset_type')=='LOOK'
                                     and a.get('parent_asset_id')==owner and not group_look(a)])
            if preferred and preferred==current and previous and previous!=current and special(cast[previous]):
                returned[owner]=(previous,current)
        if owner in returned:
            retired,base=returned[owner]
            former=cast[retired]
            window=(definition(former).get('usage_rules') or {}).get('episode_ids')
            if current==retired:
                others=[names[a['person_ref']] for a in scene.get('people',())
                        if a.get('person_ref') in names and a['person_ref']!=owner]
                if (not window or eid in window
                        or _wardrobe_change(text,names[owner],others,re.compile(r'换上|改穿|换回|穿回|扮成|身穿|穿着|换装|换衣|更衣|changes? into|wearing',re.I))
                        or _actor_transforms(text,names[owner])):
                    returned.pop(owner)
                else:
                    person['look_refs']=[base]
                    changes.append({'episode_id':eid,'scene_id':scene.get('scene_id'),'person_ref':owner,
                                    'original_look_refs':refs,'look_refs':[base],'reason':'retired_event_look'})
                    current=base
            elif current!=base:
                returned.pop(owner)
        last[owner]=current
    return changes


def retain(project, relationships, assets):
    episodes = relationships.get('episodes', {})
    cast = {row['asset_id']: row for row in assets}
    from group_vehicle_asset_policy import group_look, look_allows_person
    names = {ref: _person_names(asset) for ref, asset in cast.items() if asset.get('asset_type') == 'CHARACTER'}
    changes = []

    headings = {}
    last,returned={},{}
    path=[]
    continuity=[]
    for episode in project.get('episodes', []):
        eid = episode['id']
        entry = episodes.get(eid, {})
        if not entry.get('scenes'):
            if continuity:
                from .scene_continuity import reconcile
                changes.extend(reconcile(continuity,cast,names))
                continuity.clear()
            path.clear()
            last.clear()
            returned.clear()
            continue
        blocks = native.structure(episode['text'], project.get('source_projection_policy'))
        blocks = native.scene_header_projection(blocks)['blocks']
        by_paragraph = {row['id']: row for row in blocks}
        for scene in entry['scenes']:
            source = [by_paragraph[ref] for ref in scene.get('source_paragraph_ids', []) if ref in by_paragraph]
            header = next((row for row in source if row.get('kind') == 'scene'), {})
            path=[*path[-2:],(eid,scene,source)]
            if not project.get('storyboards'):
                changes.extend(_returned_base(eid,scene,source,cast,names,last,returned))
                continuity.append((eid,scene,source))
            if not project.get('assets') and not project.get('storyboards'):
                changes.extend(_event_links(path,cast,names))
            number = heading_number(header.get('text', ''))
            if not number:
                continue
            actions = _actions(source)
            action = actions[0] if actions else {}
            link = continuation_ref(action.get('text', ''))
            previous, last_time = headings.get(link, (None, None))
            current_time = _positive_time(source)
            text = '\n'.join(row.get('text','') for row in actions)
            if (previous and previous.get('time_layer') == scene.get('time_layer')
                    and not (last_time and current_time and last_time != current_time)
                    and not _BREAK.search(header.get('text','') + '\n' + text)
                    and not _HISTORICAL.search(text)
                    and set(previous.get('location_refs', [])) & set(scene.get('location_refs', []))):
                previous_people = {row['person_ref']: row for row in previous.get('people', [])
                                   if presence_type(row) == 'visible'}
                for person in scene.get('people', []):
                    if presence_type(person) != 'visible':
                        continue
                    ref = person['person_ref']
                    looks = previous_people.get(ref, {}).get('look_refs', [])
                    current = person.get('look_refs') or []
                    if len(looks) != 1 or not current or current == looks or not names.get(ref):
                        continue
                    # A group picture is a distinct visual asset. Do not collapse
                    # an individual's references into a shared group or vice versa.
                    if not all(a in cast and look_allows_person(cast[a], ref) and not group_look(cast[a])
                               for a in [*looks, *current]):
                        continue
                    others = [names[x['person_ref']] for x in scene['people']
                              if x.get('person_ref') != ref and x.get('person_ref') in names]
                    if any(_wardrobe_change(text, names[ref], others, p) for p in (_CHANGE, _FORM)):
                        continue
                    # The source explicitly resumes this scene. Offering the old
                    # and new LOOK as alternatives would allow arbitrary switches.
                    person['look_refs'] = list(looks)
                    changes.append({'episode_id': eid, 'scene_id': scene.get('scene_id'),
                                    'person_ref': ref, 'original_look_refs': current,
                                    'look_refs': list(looks), 'reason': 'numbered_scene_resume'})
            headings[number] = scene, current_time
    if continuity:
        from .scene_continuity import reconcile
        changes.extend(reconcile(continuity,cast,names))
    return changes
