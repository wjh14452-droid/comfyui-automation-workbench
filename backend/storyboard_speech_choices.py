"""Issued speech choices; only the workbench resolves source character offsets."""
import hashlib
import math

def _key(ref,a,b):
    return 'SP_'+hashlib.sha256(f'{ref}:{a}:{b}'.encode()).hexdigest()[:12]

def _seconds(ref,a,b,turn):
    from .storyboard_repair import speech_seconds
    text=turn.get('text')
    if not isinstance(text,str) or type(a) is not int or type(b) is not int or not 0<=a<b<=len(text):
        return 0.0
    return speech_seconds(text[a:b],turn)

def _walk(value):
    if isinstance(value,dict):
        yield value
        for v in value.values():yield from _walk(v)
    elif isinstance(value,list):
        for v in value:yield from _walk(v)

def menu(request, *, planning=False):
    from .storyboard_wire_ownership import boundaries
    from .storyboard_repair import _speech_over_capacity
    payload=request.get('payload') or {}
    turns={t['turn_ref']:t for t in payload.get('required_dialogue',[])}
    # Include existing locked endpoints, including partial ranges from an older receipt.
    recorded={r:set() for r in turns}
    for row in _walk(payload):
        ref=row.get('turn_ref')
        if ref in recorded:
            for k in ('part_start','part_end'):
                if type(row.get(k)) is int:recorded[ref].add(row[k])
    # Limit repair choices to the actual source intervals issued for the
    # selected spans. Nearby context and an already delivered prefix are not
    # writable merely because they share the same turn ID.
    locked=[]
    groups=payload.get('timing_repair_groups') or []
    if groups:
        locked=[d for group in groups for d in group.get('locked_dialogue_parts',[])]
    else:
        for field in ('expected_range_dialogue_parts','expected_segment_dialogue_parts','locked_dialogue_parts'):
            if isinstance(payload.get(field),list):
                locked=payload[field];break
    exact={}
    for row in locked:
        if not isinstance(row,dict):continue
        ref=row.get('turn_ref');a=row.get('part_start');b=row.get('part_end')
        if ref in turns and type(a) is int and type(b) is int and 0<=a<b<=len(turns[ref]['text']):
            exact.setdefault(ref,[]).append((a,b))
    table={};by_turn={};preferred={}
    for ref,t in turns.items():
        text=t['text'];end=len(text);safe=boundaries(t)
        if not end:continue
        pauses=set(t.get('pause_candidate_offsets') or ())&set(safe)
        points={0,end}|pauses|(recorded[ref]&set(safe))
        if request.get('ordered_phrase_menu') and not request.get('patch_contract'):
            from .source_content import source_listener_changes
            points.update(set(source_listener_changes(t,payload.get('person_roster',()))) & set(safe))
        # For long unpunctuated phrases, supply a few lexical-safe alternatives,
        # rather than make the model count characters or guess numeric indexes.
        # Keep existing split IDs decodable when delivery hints are added.
        from .storyboard_repair import speech_seconds
        anchors=sorted(points)
        for a,b in zip(anchors,anchors[1:]):
            if speech_seconds(text[a:b])<=5.5:continue
            left=a
            while speech_seconds(text[left:b])>5.5:
                options=[x for x in safe if left<x<b and speech_seconds(text[left:x])<=5.0]
                if not options:break
                pivot=options[-1]
                near=[x for x in options if speech_seconds(text[left:x])>=3.5]
                # A small choice around a natural-length phrase, no word split.
                points.update(near[-3:] or [pivot]);left=pivot
        pts=sorted(points);rows=[]
        # Old receipts keep all issued IDs on decode. For new audible plans
        # hide an impossible whole-line option only when the issued slices
        # offer a complete, speakable route through that same line.
        audible_only = (planning and not request.get('patch_contract')
                        and not (t.get('ambiguous_visual') or t.get('ambiguous_visual_mixed'))
                        and 'visual_only' not in (t.get('allowed_delivery') or ()))
        can_partition = (audible_only and len(pts)>2 and
                         all(not _speech_over_capacity(_seconds(ref,a,b,t),10)
                             for a,b in zip(pts,pts[1:])))
        for i,a in enumerate(pts[:-1]):
            for b in pts[i+1:]:
                if locked and not any(lo<=a<b<=hi for lo,hi in exact.get(ref,[])):
                    continue
                seconds=_seconds(ref,a,b,t)
                if can_partition and _speech_over_capacity(seconds,10):
                    continue
                if seconds>10 and (a,b)!=(0,end) and not (a in recorded[ref] and b in recorded[ref]):
                    continue
                key=_key(ref,a,b)
                table[key]=(ref,a,b)
                # Explicit source words are examples, not extra material to pronounce.
                rows.append({'speech_ref':key,'exact_words':text[a:b],
                             'spoken_seconds_floor':math.ceil(seconds*10)/10})
        by_turn[ref]=rows
        preferred[ref]=pts
    return table,by_turn,preferred

SEGMENT_SECONDS = 10
SPEECH_WINDOW_SECONDS = 8.5  # A preference among fallback splits only.


def preferred_end(turn, start, ends, stop):
    # A whole remaining turn beats any artificial pause. For a long turn
    # prioritize a complete sentence, then a clause, then issued word gaps.
    if stop in ends:
        return stop
    text=turn['text']
    pauses=set(turn.get('pause_candidate_offsets') or ())
    natural=[i for i in ends if i in pauses]
    sentences=[i for i in natural if text[:i].rstrip(' \t”’"」』）)]').endswith(tuple('。！？.!?'))]
    pool=sentences or natural or ends
    if sentences or natural:
        return max(pool)
    return min(pool,key=lambda i:abs(_seconds(turn['turn_ref'],start,i,turn)-SPEECH_WINDOW_SECONDS))


def scene_by_paragraph(payload):
    from .storyboard_wire_ownership import _scenes
    return {pid:s['scene_id'] for s in _scenes(payload) for pid in s.get('source_paragraph_ids',())}


def window_budget(duration, pace=None):
    # Only genuinely free time can be used for actions outside the dialogue.
    tenths=math.ceil(round(duration*10,9))
    reading=tenths if pace is None else max(tenths,math.ceil(round(pace*10,9)))
    result={'rough_spoken_seconds':tenths/10,
            'available_for_nonoverlapping_action_seconds':max(0,100-reading)/10}
    if pace is not None and reading:
        result['natural_seconds']=reading/10
    return result


def natural_budget(lines, turns):
    """Spoken floor for validation, conversational target for grouping only."""
    from .storyboard_repair import _ordered_speech_estimate
    han,words,floor=_ordered_speech_estimate(lines,turns)
    # Retain the same punctuation/turn costs, allowing natural articulation.
    from .storyboard_repair import BRISK_FACTOR, _speech_counts
    delta=han*(1/5.5-1/6)+words*(1/3-1/3.4)
    for line in lines:
        t=turns.get(line.get('turn_ref'),{})
        if t.get('source_pace')!='brisk' or line.get('delivery')=='visual_only':
            continue
        h,w=_speech_counts(t['text'][line['part_start']:line['part_end']])
        delta-=(h*(1/5.5-1/6)+w*(1/3-1/3.4))*(1-1/BRISK_FACTOR)
    return floor, floor+delta


def windows(request,table,points):
    payload=request['payload'];scene_for=scene_by_paragraph(payload)
    turns=payload.get('required_dialogue',[]);reverse={v:k for k,v in table.items()};by_ref={t['turn_ref']:t for t in turns}
    # Avoid suggesting continuous speech across a sequence of separate actions.
    # This affects suggestions only. A single reaction may play under speech.
    actions=0
    before={}
    for unit in payload.get('source_units',()):
        if unit.get('kind')=='action' and not unit.get('analysis_only'):
            actions+=1
        before[unit.get('paragraph_id')]=actions
    previous_actions=None
    output=[];current=[];duration=0;natural=0;previous_scene=None
    def combined(keys):
        return natural_budget([
            {'turn_ref':table[key][0],'part_start':table[key][1],'part_end':table[key][2]}
            for key in keys],by_ref)
    def flush():
        nonlocal current,duration
        if current:
            output.append({'speech_refs':current,**window_budget(duration,natural)})
        current=[];duration=0
    for t in turns:
        if t.get('ambiguous_visual') or t.get('ambiguous_visual_mixed') or t.get('allowed_delivery')==['visual_only']:
            flush();continue
        ref=t['turn_ref'];end=len(t['text']);pts=points.get(ref,[])
        if not pts:continue
        scene=scene_for.get(t.get('source_paragraph_id'))
        count=before.get(t.get('source_paragraph_id'))
        if scene!=previous_scene or (count is not None and previous_actions is not None and count-previous_actions>=2):
            flush()
        previous_scene=scene
        previous_actions=count
        from .source_content import source_listener_changes
        addresses=source_listener_changes(t,payload.get('person_roster',())) if request.get('ordered_phrase_menu') else {}
        pos=0
        while pos<end:
            stop=min((v for v in addresses if pos<v and v in pts),default=end)
            spans=[v for v in pts if pos<v<=stop and (ref,pos,v) in reverse]
            # The floor is a safety bound, not the pace to plan around.
            fits=[v for v in spans if combined([reverse[ref,pos,v]])[1]<=SEGMENT_SECONDS+1e-9]
            b=preferred_end(t,pos,fits,stop) if fits else min(spans,default=stop)
            k=reverse.get((ref,pos,b))
            if not k:break
            floor,pace=combined(current+[k])
            if current and pace>SEGMENT_SECONDS+1e-9:
                flush()
                floor,pace=combined([k])
            current.append(k);duration=floor;natural=pace;pos=b
            if pos<stop:flush()
    flush()
    # Even an episode containing only a short audible turn needs its shot budget.
    return output

def phrase_menu(table,menus,windows,turns):
    """One ordered route plus a full pair for a meaningful in-shot split."""
    primary={}
    for w in windows:
        for key in w['speech_refs']:
            primary.setdefault(table[key][0],[]).append(key)
    selected={}
    reverse={span:key for key,span in table.items()}
    for ref,keys in primary.items():
        turn=turns[ref]
        spans=[table[k] for k in keys]
        if spans[0][1]!=0 or spans[-1][2]!=len(turn['text']) or any(
                left[2]!=right[1] for left,right in zip(spans,spans[1:])):
            continue  # Never narrow a menu to a partial route.
        rows={r['speech_ref']:r for r in menus[ref]}
        out=[]
        for number,key in enumerate(keys,1):
            _,a,b=table[key]
            out.append(dict(rows[key],primary=number))
            if rows[key]['spoken_seconds_floor']<3:continue
            pairs=[]
            for m in turn.get('pause_candidate_offsets',()):
                if not a<m<b:continue
                left,right=reverse.get((ref,a,m)),reverse.get((ref,m,b))
                if left and right and min(rows[left]['spoken_seconds_floor'],rows[right]['spoken_seconds_floor'])>=1:
                    pairs.append((abs(rows[left]['spoken_seconds_floor']-rows[right]['spoken_seconds_floor']),left,right))
            if pairs:
                _,left,right=min(pairs)
                out.extend(dict(rows[part],split_pair=number) for part in (left,right))
        menus[ref]=out
    for rows in menus.values():
        for row in rows:
            key=row['speech_ref']
            selected[key]=table[key]
    return selected,menus


def _single_route(table, menus, groups, turns, *, varied=()):
    """One exact route on new plans. Never mix a whole ID with its children."""
    routes={ref:[] for ref in turns}
    for group in groups:
        for key in group['speech_refs']:
            routes[table[key][0]].append(key)
    selected={};issued={};expansion={}
    for ref,turn in turns.items():
        rows={row['speech_ref']:row for row in menus.get(ref,())}
        route=routes[ref]
        # Screen text and ambiguous visual cues have no mandatory spoken window.
        if not route and turn.get('text'):
            route=[_key(ref,0,len(turn['text']))]
        cursor=0
        parts=[]
        for key in route:
            if key not in rows or table[key][1]!=cursor:
                raise ValueError('对白规划未覆盖连续原文：'+ref)
            _,a,b=table[key]
            cursor=b
            # One optional visual cut can be supported by two consecutive
            # clauses. Issue the two clauses only, in the SAME pace window.
            pairs=[]
            if routes[ref] and rows[key]['spoken_seconds_floor'] >= (4.2 if key in varied else 5.5):
                for split in turn.get('pause_candidate_offsets') or ():
                    if not a<split<b:continue
                    left=_key(ref,a,split);right=_key(ref,split,b)
                    if left not in rows or right not in rows:continue
                    x=rows[left]['spoken_seconds_floor'];y=rows[right]['spoken_seconds_floor']
                    if min(x,y)>=1.2:pairs.append((abs(x-y),split,left,right))
            expansion[key]=list(min(pairs)[2:]) if pairs else [key]
            for part in expansion[key]:
                selected[part]=table[part]
                parts.append(dict(rows[part],order=len(selected)))
        if cursor!=len(turn['text']):
            raise ValueError('对白规划未覆盖原句末尾：'+ref)
        issued[ref]=parts
    for group in groups:
        group['speech_refs']=[part for key in group['speech_refs'] for part in expansion[key]]
    return selected,issued


def issued_menu(request):
    """Resolve exactly the choices that a new director request sends on the wire."""
    table,menus,points=menu(request,planning=True)
    groups=[] if request.get('patch_contract') else windows(request,table,points)
    if request.get('ordered_phrase_menu') and not request.get('patch_contract'):
        turns={t['turn_ref']:t for t in request['payload'].get('required_dialogue',())}
        if request.get('single_speech_route'):
            from .cinematic_direction import enabled
            varied = request.get('cinematic_clause_cuts', ()) if enabled(request) else ()
            table,menus=_single_route(table,menus,groups,turns,varied=varied)
        elif groups:  # Reconstruct exactly the alternatives on archived receipts.
            table,menus=phrase_menu(table,menus,groups,turns)
    return table,menus,groups


def plan_capacity(turns, groups):
    """An optimistic lower bound, plus the natural grouping. Never count screen text."""
    from .storyboard_repair import _speech_counts, _pace_allowance
    floor=0.
    for turn in turns:
        if turn.get('ambiguous_visual') or turn.get('ambiguous_visual_mixed') or 'visual_only' in (turn.get('allowed_delivery') or ()):
            continue
        text=turn.get('text') or ''
        han,words=_speech_counts(text)
        floor+=han/6+words/3.4-_pace_allowance(text,turn)
    return dict(minimum_segments=max(1,math.ceil(round(floor/SEGMENT_SECONDS,9))),
                suggested_groups=len(groups))


def recommended_sequence(locked,table,turns):
    """A compact, exact, gapless coverage checklist; a planning suggestion."""
    by_ref={t['turn_ref']:t for t in turns}
    reverse={v:k for k,v in table.items()};result=[]
    for item in locked:
        ref,a,b=item.get('turn_ref'),item.get('part_start'),item.get('part_end')
        if ref not in by_ref or type(a) is not int or type(b) is not int:continue
        t=by_ref[ref];pos=a
        while pos<b:
            fits=[hi for owner,lo,hi in reverse if owner==ref and lo==pos and pos<hi<=b and _seconds(ref,pos,hi,t)<=SEGMENT_SECONDS]
            end=preferred_end(t,pos,fits,b) if fits else min((hi for owner,lo,hi in reverse if owner==ref and lo==pos and pos<hi<=b),default=b)
            key=reverse.get((ref,pos,end))
            if not key:break
            result.append(key);pos=end
    return result
