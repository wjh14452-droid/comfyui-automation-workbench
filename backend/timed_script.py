"""Compile an episode's locked script into shootable ten-second groups.

Only source order and physical constraints are compiled. The model directs
the visible performance and camera, and resolves speaker/listener evidence.
"""
from dataclasses import dataclass
import math
from .storyboard_speech_choices import issued_menu, natural_budget
from .storyboard_scene_scope import scopes
from .scheduled_shots import _beats, KEY as PLAN_KEY

CONTRACT='R52_TIMED_SCRIPT_V3'


def attach(request):
    if (request.get('patch_contract') or not request.get('single_speech_route')
            or not request.get('storyboard_scene_scope_wire') or not request.get('storyboard_inline_cuts')
            or not request.get('director_instruction')):
        return False
    try:
        plan=compile_episode(request)
    except (ValueError, KeyError, TypeError, IndexError):
        return False
    from .cinematic_direction import enabled
    if enabled(request) and PLAN_KEY not in request:
        selected = _cut_options(request, plan)
        if selected:
            try:
                varied = compile_episode(dict(request, cinematic_clause_cuts=selected))
            except (KeyError, ValueError):
                pass  # preserve the original approved route
            else:
                request['cinematic_clause_cuts'] = selected
                plan = varied
    request[PLAN_KEY]=plan
    request['timed_script_contract']=CONTRACT
    return True



@dataclass(frozen=True)
class Shot:
    until:int
    paragraphs:tuple
    scopes:tuple
    speech:tuple
    floor:int
    target:int
    cost:float
    reaction:bool=False


def _options(request, beats):
    payload=request['payload']
    by_ref={v['turn_ref']:v for v in payload['required_dialogue']}
    table=issued_menu(request)[0]
    options={}
    from .scene_continuity import boundaries
    windows=boundaries(payload)
    from .shot_form_contract import transitions
    switches={pid for scene,pid,old in transitions(payload)}
    phase={}
    for owner,values in windows.items():
        for pid,look in values.items():
            phase.setdefault(pid,{})[owner]=look
    for scope in scopes(request):
        for pid in scope['source_paragraph_ids']:
            options.setdefault(pid,[]).append(scope['scope_ref'])
    for start,(pid,scene,*_) in enumerate(beats):
        allowed=options.get(pid,())
        keys=[];pids=[];lines=[]
        action=0;actions=0
        for j in range(start,min(len(beats),start+3)):
            p,s,key,minimum,target=beats[j]
            if s!=scene or p in pids or phase.get(pid)!=phase.get(p):break
            if pids and (pid in switches or p in switches):break
            allowed=tuple(x for x in allowed if x in options.get(p,()))
            if not allowed:break
            pids.append(p)
            if key:
                if len(keys)>=2:break
                ref,lo,hi=table[key]
                # A mandatory break within one long line is also a camera opportunity.
                if len(pids)>1 and keys and (lo or hi!=len(by_ref[ref]['text'])):break
                keys.append(key)
                delivery='visual_only' if by_ref[ref].get('allowed_delivery')==['visual_only'] else 'source'
                lines.append(dict(turn_ref=ref,part_start=lo,part_end=hi,delivery=delivery))
            else:
                action+=target;actions+=1
            if actions>1 and (keys or action>68):break
            seconds,spoken=natural_budget(lines,by_ref) if lines else (0,0)
            # Timings use integer tenths, always rounding the rejection floor up.
            speech=max(0,math.ceil(round(seconds*10,7)))
            want=max(speech,math.ceil(spoken*10))
            if len(keys)>1 and (want>70 or action>36):break
            if len(pids)>1 and actions and want+action*.75>84:break
            hard=max(10,min(30,round(.56*action)),speech+(1 if speech<93 else 0))
            if actions and speech:hard=max(hard,speech+min(10,action//5))
            if hard>95:continue
            goal=max(hard,14,round(max(want+.42*action, action+.55*want)))
            # Favor a clean reverse or a visible result over burying a reply or
            # two independent actions in the same shot. Keep brief dialogue
            # with its own action when that gives a more natural performance.
            cost=.48*(len(keys)>1)+.30*(actions>1)+.10*(len(pids)>2)
            if actions and keys and key is None:cost+=.10
            yield start,Shot(j+1,tuple(pids),allowed,tuple(keys),hard,min(95,goal),cost)


def _groups(request):
    from . import cinematic_direction as cinema
    beats = _beats(request)
    available = {}
    for at, shot in _options(request, beats):
        available.setdefault(at, []).append(shot)
    blocks = list(_select_groups(beats, available))
    if cinema.enabled(request):
        risks = cinema.kinetic_boundaries(request['payload'], beats)
        _complete_impulses(blocks, available, risks)
    yield from blocks


def _complete_impulses(blocks, available, risks):
    """Move one silent outcome across an unsafe cut. Preserve every speech window.

    All shots come from validated alternatives (cast, scene, minimum time).
    Do not change the segment count, the dialogue allocation or locked schedules.
    """
    for index in range(len(blocks)-1):
        left, right = blocks[index:index+2]
        at = left[-1].until
        if at not in risks or at+1 in risks or at+1 >= right[-1].until:
            continue
        impact = next((s for s in available.get(at, ()) if s.until == at+1 and not s.speech), None)
        if impact is None or not set(impact.scopes).intersection(left[-1].scopes):
            continue
        before = tuple(s for s in left if not s.reaction) + (impact,)
        if len(before) > 4 or sum(s.floor for s in before) > 100 or sum(s.target for s in before) > 150:
            continue
        # A first shot combining the impact and speech may need to be unbundled.
        after = tuple(s for s in right[1:] if not s.reaction)
        if right[0].until > at+1:
            rest = next((s for s in available.get(at+1, ()) if s.until == right[0].until
                         and s.speech == right[0].speech), None)
            if rest is None:
                continue
            after = (rest,) + after
        if not after or sum(s.floor for s in after) > 100:
            continue
        if len(after) == 1:
            a = after[0]
            if a.floor > 95:
                continue
            after += (Shot(a.until,(a.paragraphs[-1],),a.scopes,(),5,24,0.,True),)
        blocks[index:index+2] = [before, after]


def _select_groups(beats, available):
    best={len(beats):(0,())}
    for start in range(len(beats)-1,-1,-1):
        def consider(i,block,minimum,target,cost):
            if minimum>100 or len(block)>4:return
            if i in best and block:
                tail=best[i][0]
                n=len(block)
                if n>1 or minimum<=95:
                    # Leave room for the dialogue floors and actual movement.
                    # A fourth view is useful only when there is another beat;
                    # never create a gesture, split a line or force a quota.
                    score=tail+1.0+cost+.80*(n==1)+.13*(n==2)+.025*(n==4)
                    score+=(max(0,target-108)/24)**2+(max(0,75-target)/40)**2
                    score+=.24*(i<len(beats) and beats[i-1][0]==beats[i][0])
                    if start not in best or score<best[start][0]:
                        best[start]=(score,block)
            if len(block)>=4 or i==len(beats) or beats[i][1]!=beats[start][1]:return
            for shot in available.get(i,()):
                consider(shot.until,block+(shot,),minimum+shot.floor,target+shot.target,cost+shot.cost)
        consider(start,(),0,0,0)
    if not beats or 0 not in best:raise ValueError('本集原文没有可用的分镜时间表。')
    start=0
    while start<len(beats):
        block=best[start][1]
        end=block[-1].until
        if len(block)==1:
            a=block[0]
            block=block+(Shot(end,(a.paragraphs[-1],),a.scopes,(),5,24,0.,True),)
        yield block
        start=end


def _cut_options(request, plan):
    # Only split an existing spoken beat at an issued pause. Never regroup other
    # shots or move an action, an adjacent answer or a single word across clips.
    table = issued_menu(request)[0]
    eligible = []
    for group in plan.values():
        if len(group) >= 4:
            continue
        for row in group.values():
            key = row['speech_ref']
            if (key and not row['reply_ref'] and len(row['paragraph_ids']) == 1
                    and row['end'] - row['start'] >= 4.5):
                eligible.append(key)
    if not eligible:
        return []
    candidate = dict(request, cinematic_clause_cuts=eligible)
    choices = issued_menu(candidate)[0]
    return [key for key in eligible if key in table and key not in choices]


def _insert_cuts(request, plan, base):
    from .storyboard_speech_choices import _seconds
    turns = {t['turn_ref']:t for t in request['payload']['required_dialogue']}
    prior = issued_menu(base)[0]
    issued = issued_menu(request)[0]
    by_start = {(ref, lo):key for key, (ref,lo,hi) in issued.items()}
    for name, group in plan.items():
        expanded = []
        for row in group.values():
            key = row['speech_ref']
            if not key or key in issued:
                expanded.append(row)
                continue
            ref, lo, hi = prior[key]
            left = by_start[ref,lo]
            mid = issued[left][2]
            right = by_start[ref,mid]
            if issued[right][2] != hi:
                raise ValueError('对白切点不连续')
            a = math.ceil(round(_seconds(ref,lo,mid,turns[ref])*10,7))
            b = math.ceil(round(_seconds(ref,mid,hi,turns[ref])*10,7))
            duration = round((row['end']-row['start'])*10)
            if a+b>duration:
                raise ValueError('当前切点没有足够的对白时间')
            offset = max(a,min(duration-b, round(duration*a/(a+b))))
            end = round(row['start']+offset/10,1)
            expanded.extend((dict(row,speech_ref=left,end=end),
                             dict(row,speech_ref=right,start=end)))
        plan[name] = {f'shot_{i}':shot for i,shot in enumerate(expanded,1)}
    return plan


def compile_episode(request):
    from .cinematic_direction import enabled
    if enabled(request) and request.get('cinematic_clause_cuts'):
        base = dict(request)
        base.pop('cinematic_clause_cuts')
        return _insert_cuts(request, compile_episode(base), base)
    from . import cinematic_direction as cinema
    # Only redistribute spare tenths. Preserve speech floors, groups, shot order
    # and the original segment count, including the optional reaction shot.
    loads = cinema.movement_loads(request['payload']) if cinema.enabled(request) else {}
    schedule={}
    for n,group in enumerate(_groups(request),1):
        budget=100-sum(s.floor for s in group)
        weights=[max(3,s.target-s.floor) for s in group]
        if loads:
            for i, shot in enumerate(group):
                if not shot.reaction and not shot.speech:
                    load = sum(loads.get(part, 0) for part in shot.paragraphs)
                    weights[i] += min(15, load * 5)
        segment={}
        cursor=0
        for i,shot in enumerate(group):
            extra=round(budget*weights[i]/sum(weights[i:]))
            budget-=extra
            end=cursor+shot.floor+extra
            segment['shot_'+str(i+1)]=dict(
                paragraph_ids=list(shot.paragraphs),scope_options=list(shot.scopes),
                speech_ref=shot.speech[0] if shot.speech else None,
                reply_ref=shot.speech[1] if len(shot.speech)>1 else None,
                start=cursor/10,end=end/10,reaction_only=shot.reaction)
            cursor=end
        schedule[f'S{n:03}']=segment
    return schedule
