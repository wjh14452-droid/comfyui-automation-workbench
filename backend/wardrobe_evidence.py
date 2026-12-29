"""Script-only evidence shared by outfit choices and acceptance."""
import re

from .missing_look import _evidence
from .outfit_policy import DISTINCT, EVENT_LOOKS, WEARING


# A garment actually on a body is different from a garment in someone's hands.
# Leave the referent to scene context. This is evidence, never an assignment.
_ON_BODY = re.compile(
    r'(?:身上|胸前|胸口|肩上|背上|腰间|领口)(?:穿着|的|那件|那身|那套){1,2}'
    r'[^，。！？；、\n]{0,9}?(?:病号服|病服|毕业袍|衣|袍|衫|裙|裤|外套|制服|西装|礼服)'
    r'|\b(?:front|collar|lapel|sleeve|cuff|hem) of (?:his|her|their|[\w -]{1,24}[’\']s) '
    r'(?:[\w-]+ ){0,3}(?:gown|uniform|coat|shirt|jacket|pajamas|pyjamas|dress|robe)\b', re.I)
_OFF_BODY = re.compile(
    r'脱下|脱掉|脱去|取下|摘下|解下|手上|手中|手里|托盘|递给|拿着|抱着|捧着|手持|换下的|脱下的|挂着|叠好|折好|'
    r'\b(?:holding|holds?|folded|hanging|carrying|hands? over)\b', re.I)


def on_body(text):
    for match in _ON_BODY.finditer(text):
        clause=re.split(r'[，。！？；,;!?\n]', text[:match.end()])[-1]
        if not _OFF_BODY.search(clause):
            return match
    return None


def wearing(text):
    return bool(WEARING.search(text) or (on_body(text) and any(words.search(text) for _,words in EVENT_LOOKS.values())))


# Compare only original, affirmative dressing actions. Model-written colour,
# asset titles, actor names and elapsed episode count cannot create a variant.
_CUT = re.compile(
    r'露背|开背|(?:后背|背部)开叉|露肩|无袖|长袖|短袖|宽松|修身|紧身|贴身|高领|低领|'
    r'长款|短款|拖尾|抹胸|挂脖|吊带|孕妇款|孕妇装|双排扣|单排扣|开衩|深[VＶ]|拖地|睡裙|睡袍|'
    r'\b(?:nightgown|bathrobe|nightdress|deep[ -]v|floor[ -]length)\b|'
    r'\b(?:open[- ]back(?:ed)?|backless|halter(?:neck)?|strapless|loose(?:-fitting)?|fitted|sleeveless|'
    r'(?:long|short)[- ]sleeved?|maternity|high-necked|double-breasted|single-breasted)\b', re.I)
_COLOR = re.compile(
    r'(?:香槟|象牙白|酒红|粉红|藏蓝|深蓝|浅蓝|米白|墨绿|黑|白|红|蓝|绿|黄|金银|银|金|灰|紫|粉)色|'
    r'\b(?:black|white|red|blue|green|yellow|gold(?:en)?|silver|grey|gray|purple|pink|champagne)\b', re.I)
_FORMAL_GARMENT = re.compile(r'礼服|\b(?:tuxedo|formal gown|evening gown)\b',re.I)
_SAME = re.compile(r'仍(?:旧|然)?穿着?那|同一[件套条袭身]|原来那|还是那|同款|\b(?:same|still in the)\b',re.I)


def variant_features(text, slot):
    """Use modifiers of this garment only, without reading the entire scene."""
    # The event may be supplied by the scene heading. Only compare the
    # garment in the action. Do not classify an arbitrary gown as a banquet.
    kind = (_FORMAL_GARMENT if slot=='SPECIAL_BANQUET' and _FORMAL_GARMENT.search(text)
            else EVENT_LOOKS[slot][1])
    if not wearing(text) or _SAME.search(text):
        return set(),set()
    cuts,colors=set(),set()
    for clause in re.split(r'[，,。！？；;!?\n]',text):
        for hit in kind.finditer(clause):
            fragment=clause[max(0,hit.start()-19):hit.end()+6]
            for item in _CUT.findall(fragment):
                cuts.add(re.sub(r'^(?:露背|开背|(?:后背|背部)开叉)$','开背',item.casefold()))
            colors.update(v.casefold() for v in _COLOR.findall(fragment))
    return cuts,colors


def distinct_variant(current, earlier, slot, blocks):
    """Different source-backed designs can have the same event category."""
    def actions(look):
        for ref in _evidence(look,blocks):
            eid,pid=ref.split(':',1)
            block=blocks[eid][pid]
            if block.get('kind')=='action' and not block.get('analysis_only') and not block.get('uncertain'):
                yield ref,block.get('text') or ''
    latter=list(actions(current))
    if any(_SAME.search(t) and EVENT_LOOKS[slot][1].search(t) for _,t in latter):
        return False
    if any(DISTINCT.search(t) and EVENT_LOOKS[slot][1].search(t) for _,t in latter):
        return True
    former=list(actions(earlier))
    if {ref for ref,_ in former} & {ref for ref,_ in latter}:
        return False
    def details(rows):
        cuts,colors=set(),set()
        for _,text in rows:
            a,b=variant_features(text,slot)
            cuts.update(a)
            colors.update(b)
        return cuts,colors
    return any(a and b and a.isdisjoint(b) for a,b in zip(details(former),details(latter)))


def bridge_event_evidence(looks, reviews, prior, blocks, scene_for):
    """Attach an original action to a reviewed, uninterrupted intervening scene.

    Never choose a LOOK, create an appearance or chain inferred evidence.
    The model must already have linked the same LOOK on both sides.
    """
    from .catalog_scope_evidence import _heading_places
    from .source_scene_wardrobe_reuse import _unique_wearers
    from .relationship_look_continuity import (
        _BREAK, _HISTORICAL, _FORM, _CHANGE, _names_in, _positive_time,
        _same_episode_order, _wardrobe_change)
    from .missing_look import definition
    if not isinstance(reviews,list):
        return []
    requested={}
    for review in reviews:
        if not isinstance(review,dict) or not isinstance(review.get('scene_ref'),str):
            return []
        refs=review.get('look_refs')
        if not isinstance(refs,list) or not all(isinstance(ref,str) for ref in refs):
            return []
        requested[review['scene_ref']]=set(refs)
    scenes={}
    for eid,rows in blocks.items():
        for pid,row in rows.items():
            if row.get('kind')=='scene':
                scenes[eid+':'+pid]=[row]
            elif row.get('kind')=='action' and not (row.get('uncertain') or row.get('analysis_only')):
                key=scene_for[eid+':'+pid]
                if key in scenes:scenes[key].append(row)
    order=list(scenes)
    neighbours={mid:(left,right) for left,mid,right in zip(order,order[1:],order[2:])}
    people={a['asset_id']:a for a in prior if a.get('asset_type')=='CHARACTER'}
    names=_unique_wearers(people)
    owners={a['asset_id']:a.get('parent_asset_id') for a in [*prior,*looks]}
    changes=[]
    for look in looks:
        aid=look['asset_id']
        owner=look.get('parent_asset_id')
        labels=names.get(owner)
        if not labels:continue
        refs=_evidence(look,blocks)
        direct={scene_for[ref] for ref in refs}
        for key,selected in requested.items():
            if aid not in selected or key in direct or key not in neighbours:continue
            if any(ref!=aid and owners.get(ref)==owner for ref in selected):continue
            left,right=neighbours[key]
            if not all(s in direct and aid in requested.get(s,()) for s in (left,right)):continue
            start,eid,end=(s.split(':',1)[0] for s in (left,key,right))
            if not (_same_episode_order(start,eid) and _same_episode_order(eid,end)):continue
            old,cur=scenes[left],scenes[key]
            old_places=_heading_places(old[0])
            if (len(old_places)!=1 or old_places!=_heading_places(cur[0]) or
                    not _positive_time(old) or _positive_time(old)!=_positive_time(cur)):continue
            if not any(_names_in(x.get('text',''),labels) for x in old[1:]):continue
            subject=next((x for x in cur[1:] if _names_in(x.get('text',''),labels)),None)
            if not subject:continue
            text='\n'.join(x.get('text') or '' for x in cur)
            if _BREAK.search(text) or _HISTORICAL.search(text) or _HISTORICAL.search(old[0]['text']):continue
            others=[v for k,v in names.items() if k!=owner and v]
            if any(_wardrobe_change(text,labels,others,p) for p in (_FORM,_CHANGE)):continue
            ref=eid+':'+subject['id']
            refs.append(ref)
            look['evidence']=list(refs)
            fields=definition(look)
            usage=fields.get('usage_rules') or {}
            fields['usage_rules']={**usage,'evidence_paragraph_ids':list(refs)}
            look['definition']=fields
            changes.append({'code':'wardrobe_continuous_scene_evidence','asset_id':aid,
                            'scene_ref':key,'source_ref':ref,'linked_scenes':[left,right]})
    return changes

