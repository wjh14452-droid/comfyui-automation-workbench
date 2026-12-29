"""Carry only a visible person's established removable layers to the English shot.
The selected LOOK still supplies identity. No inference from dialogue or image names.
"""
import re

from .presence import presence_type

_COAT = r'(?:大衣|外套|外衣|披风|斗篷|外袍|夹克)'
_OFF = re.compile(r'(?:未穿|没穿|未披回|不再穿|没有穿|脱掉|脱下|脱了|取下|解下)[^，。、；]{0,12}'+_COAT+
                  r'|'+_COAT+r'(?:已|仍)?脱下|(?:without (?:his |her |the )?|removed (?:his |her |the )?)(?:overcoat|coat|jacket)\b',re.I)
_ON = re.compile(r'(?:披着|披上|肩上披|身上披|披在(?:她|他|自己)肩(?:上|头)|被披上|裹着)[^；。，]{0,12}'+_COAT+
                 r'|(?:肩上|身上).{0,8}'+_COAT+r'|'+_COAT+r'披在(?:她|他|自己)肩上|(?:coat|jacket|cape) (?:still )?(?:draped )?(?:over|on|around) (?:his|her|the) shoulders',re.I)
_CLEAR = re.compile(r'收回|拿回|归还|还给|脱还|穿回|取回|披回|穿上|换好|换装|改穿|换上|重穿|还回|扔掉|扔下|丢下|摘下|摘掉|脱去手套|放回')
_SKIP = re.compile(r'即将|打算|尚未|准备|还没|不肯|没有脱|并未脱|不是|差点|险些|想要|试图|企图')
_WORN = re.compile(r'戴着?|佩戴|另戴|戴上|仍戴|继续戴|wears?|wearing',re.I)
_EARLY = re.compile(r'已脱|仍未穿|仍披|继续戴|沿用|延续|保持|开场|仍穿|仍戴|承接|恢复闪回前|继续沿用')
_SWITCHBACK = re.compile(r'脱下|脱了|掀开|褪下|甩开|脱掉|穿回|披回|递还|交还|摘下|摘掉|取下|重新戴|还给|穿上|换上|取回|披上|丢下')
_NOTES = {
    'off':'is still without the removed outer layer, with the same underlying clothes',
    'on':'keeps the established outer layer draped over the shoulders with the same underlying outfit',
    'mask':'continues to wear the established mask',
    'gloves':'keeps both established gloves on',
}
_ZH = {'off':'仍为脱下外层后的原内搭','on':'肩上仍披着既定外层，保留原内搭',
       'mask':'仍戴着原面具','gloves':'仍戴着原手套'}

def _facts(rule):
    if not rule or _SKIP.search(rule):return ()
    flags=[]
    clauses=re.split('[。；;]',rule)
    for clause in clauses:
        if _CLEAR.search(clause.replace('未披回','未穿')):continue
        if re.search(r'(?:正要|差点|险些|还没|尚未|并未|没有|不愿|不肯|避免)(?:穿|换|脱|披|戴)|(?:看着|看见|见到|注视|望向|看向).{1,12}(?:换|穿|脱|披|戴)',clause):continue
        if re.search(r'(?:披着|裹着|披上|身上|肩上)[^；。]{0,16}脱下的'+_COAT+r'|(?:把|将)[^，。]{0,8}脱下的[^，。]{0,10}'+_COAT+r'披在(?:她|他|自己)肩',clause):
            # Third-person transitive wording can describe either party.
            # Only identify a receiver if the rule itself says worn.
            if re.search('披着|裹着|已披上',clause):flags.append('on')
        elif _OFF.search(clause):
            flags.append('off')
        elif _ON.search(clause):
            flags.append('on')
        if _WORN.search(clause) and not re.search('未戴|没有戴|没戴|不戴|未佩戴|佩戴者|给[^，。]{1,10}戴',clause):
            if re.search(r'面具|\bmask\b',clause,re.I):flags.append('mask')
            if re.search(r'手套|\bgloves\b',clause,re.I):flags.append('gloves')
    if 'on' in flags and 'off' in flags:return ()
    return tuple(dict.fromkeys(flags))

def timeline(project,eid,payload):
    scenes=((((project.get('relationships') or {}).get('episodes') or {}).get(eid) or {}).get('scenes') or ())
    # No rescan of the script per segment. The roster is already bound to
    # this episode. Facts never leak between parallel places or time layers.
    actions={u.get('paragraph_id'):u.get('text') or '' for u in payload.get('source_units') or ()
             if u.get('kind') in ('action','narration') and not u.get('analysis_only')}
    out={}
    for scene in scenes:
        ids=scene.get('source_paragraph_ids') or []
        for actor in scene.get('people') or ():
            if presence_type(actor)!='visible': continue
            rule=actor.get('presence_rule') or ''
            flags=_facts(rule)
            if not flags:continue
            active=set(actor.get('location_refs') or scene.get('location_refs') or ())
            who=actor.get('person_ref')
            for flag in flags:
                garment={'mask':'面具','gloves':'手套'}.get(flag,_COAT)
                candidates=[pid for pid in ids if re.search(garment,actions.get(pid,'')) and not _SKIP.search(actions[pid])]
                start=-1
                # Named change beats unrelated time words such as "keep the original
                # shirt". "Carrying the state after removal" needs no new action.
                anchors=[pid for pid in candidates if pid in rule and _SWITCHBACK.search(actions[pid])]
                inherited=re.search('仍|延续|承接|继续|已脱|恢复闪回前|沿用(?:前场|前集|上集|上场|脱下|未披回|未穿)',rule)
                if anchors or not _EARLY.search(rule) or (not inherited and '沿用' in rule):
                    if not anchors:anchors=[pid for pid in candidates if pid in rule]
                    if not anchors:
                        anchors=[pid for pid in candidates if (_SWITCHBACK if flag in ('on','off') else _WORN).search(actions[pid])]
                    if not anchors and flag in ('mask','gloves'):
                        anchors=[pid for pid in ids if _WORN.search(actions.get(pid,'')) and '面具' in actions[pid]]
                    if len(anchors)!=1:continue
                    start=ids.index(anchors[0])
                for n,pid in enumerate(ids):
                    if n<=start:continue
                    # The act of changing belongs only to its source shot.
                    # An ambiguous second change ends the automatic carry.
                    if pid in candidates and _SWITCHBACK.search(actions[pid]):break
                    for loc in active:
                        out.setdefault((pid,loc,who),[]).append(flag)
    return out

def hints(table,plan,bindings):
    if not table:return {}
    directory={b.get('binding_ref'):b.get('person_ref') for b in bindings}
    result={}
    for i,shot in enumerate(plan.get('shots',()),1):
        ids=shot.get('source_paragraph_ids') or []
        if not ids:continue
        for v in shot.get('visible_characters') or ():
            ref=v.get('binding_ref');who=directory.get(ref)
            if not who:continue
            flags=set.intersection(*(set(table.get((pid,shot.get('scene_ref'),who),())) for pid in ids))
            if flags and not {'on','off'}<=flags:
                result.setdefault(str(i),{})[ref]=sorted(flags)
    return result

def note(binding, flags, english=True):
    pieces=[(_NOTES if english else _ZH)[f] for f in flags if f in _NOTES]
    if not pieces:return ''
    if not english:return binding+'，'.join(pieces)+'。'
    return binding+' '+' and '.join(pieces)+'.'

def apply(result, hints, plan):
    for shot in result.get('shots',()):
        i=shot.get('shot_index')
        cues=hints.get(str(i))
        if not cues or not isinstance(i,int) or not 0<i<=len(plan.get('shots',())):continue
        visible={v.get('binding_ref') for v in plan['shots'][i-1].get('visible_characters') or ()}
        direction=shot.get('video_direction') or ''
        for ref,flags in cues.items():
            if ref not in visible or ref not in direction:continue
            clause=note(ref,flags)
            if not clause or clause in direction:continue
            # Do not repeat an equivalent instruction or the transfer itself.
            own=' '.join(re.findall(re.escape(ref)+r'(?:(?!BIND_)[^.;]){0,165}',direction))
            known={'mask':r'\bmask\b','gloves':r'\bgloves?\b',
                   'on':r'(?:draped|still wears|keeps|over (?:her|his|the) shoulders|wrapped in|retains).{0,40}(?:coat|layer|jacket|cape)|(?:coat|layer|jacket|cape).{0,30}shoulders',
                   'off':r'(?:without|out of|off|removed|no longer wearing|minus).{0,40}(?:coat|outer layer|jacket|cape)|(?:coat|jacket|outer layer).{0,20}(?:remains off|still off)'}
            clause=note(ref,[f for f in flags if f in known and not re.search(known[f],own,re.I)])
            if clause:
                direction=direction.rstrip()+' '+clause
        shot['video_direction']=direction
