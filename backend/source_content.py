"""Source-backed obligations for newly issued text jobs."""
import re
from collections import defaultdict
from source_voice_syntax_v4 import DEVICE_VOICE, OFF_CAMERA_PERSON, block_voice_source

from .missing_look import _evidence, _source_blocks, _name_key, definition, look_options
from .presence import presence_type
from .catalog_scope_evidence import (_ALTERED_LOCATION, _heading_places, _location_names, _person_names,
                                     contextual_role, eligible_location_ids, location_index, location_source_modes,
                                     mode_permits, person_anchor, physical_key, qualified_place_alias,
                                     record_location_source_modes, source_scene_index, without_flashback_marker)

_GROUP = re.compile(r'^(?:(?:hello|hi|listen|attention|good (?:morning|evening)),?\s+(?:everyone|everybody|folks|guests)\b|各位[，,！!。]|大家(?:好|听我说))', re.I)
_COLLECTIVE_LABEL = re.compile(r'(?:众人|人群|大家|[二两三四五六七八九十\d]+人|[\u4e00-\u9fff]+们|crowd|everyone|all)', re.I)
_VENUE_COLLECTIVE = re.compile(
    r'在场(?:的)?(?:宾客|来宾|嘉宾|观众|游客|乘客|食客|学生|家长|员工|村民|住户|记者|群众)'
    r'|(?:the )?audience|all (?:guests|spectators|attendees)', re.I)
_WHOLE_VENUE_ROLE = re.compile(r'(?:全场|满场|阖场)(?:的)?([\u3400-\u9fff]{2,20})')
_INDIVIDUAL_VENUE_ROLE = re.compile(
    r'^(?:唯一|唯[一独]|仅[有存剩]|只[有剩]|单[独个]|最后|最|首[位个名]|第[一二三四五六七八九十]'
    r'|一[位名个人]|某|有位|领头|带头)'
    r'|(?:唯一|的一[位名个人]|[甲乙丙丁]|代表|主持人|负责人|发言人|领队|队长|组长|主事|焦点|主角)$'
)
_COLLECTIVE_DELIVERY = re.compile(r'齐声|齐吼|齐喊|齐呼|同声|合声|一齐|山呼')

_COUNTED_LABEL = re.compile(r'([二两三四五六七八九十2-9])大([\u3400-\u9fff]{2,18})')
_UNISON = re.compile(r'(?:齐声|一齐|异口同声|同声)(?:地)?(?:开口|[说道喊叫呼答唱吼读诵])|齐(?:喊|吼|呼)')
_COUNT_TEXT = ('','', '二两2','三3','四4','五5','六6','七7','八8','九9','十')


def _counted_role(key):
    m=_COUNTED_LABEL.fullmatch(key)
    if not m or _INDIVIDUAL_VENUE_ROLE.search(m[2]) or m[2].endswith('之一'):return None
    return next((n,m[2]) for n,chars in enumerate(_COUNT_TEXT) if m[1] in chars)


_SINGLE_DELIVERY = re.compile(r'之首|之一|其中一[人名位]|[（(][^）)]{0,18}(?:独自|单独|独自发言|独白|分别|依次|轮流|未齐声|没有齐声|并非齐声)')
_CANCELLED_UNISON = re.compile(r'打算|本想|正要|想要|刚要|试图|准备|未能|没有|未曾|并非|被制止|被打断|没能|随后由|轮到|接着由|[“「"]')


def _preceding_unison(key,action,cast):
    """A counted title is insufficient by itself. Require adjacent, affirmative unison."""
    if (action.get('kind')!='action' or action.get('uncertain') or action.get('analysis_only')
            or not (role:=_counted_role(key))):return False
    count,title=role
    clause=re.split(r'[。！？；]',(action.get('text') or '').rstrip(' \n。！？；'))[-1]
    cue=_UNISON.search(clause)
    if not cue or _CANCELLED_UNISON.search(clause):return False
    prefix=clause[:cue.start()]
    if not (title in prefix or re.search(r'['+_COUNT_TEXT[count]+r']人$',prefix)
            or any(_member_lists(role,text) for text in cast)):return False
    if re.search(r'没|未|不|并非|禁止|拒绝|仅|只有|[“「"]',prefix):return False
    return bool(re.search(r'(?<![一二两三四五六七八九十百\d])['+_COUNT_TEXT[count]+r'](?:位|名|人|个|大)[^，,]{0,32}$',prefix))


def project_location_evidence(catalog, sources, *, new_location_ids=()):
    """Persist the episodic scope proven directly by an unambiguous scene anchor."""
    by_id = {asset['asset_id']: asset for asset in catalog}
    blocks = _source_blocks(sources)
    new_ids = set(new_location_ids)
    record_location_source_modes(catalog,blocks,new_ids)
    names, anchors = location_index(catalog, blocks)
    qualified = {}
    for (_, _, key), aid in anchors.items():
        if aid in new_ids and '·' in key and names.get(key) == {aid} and key in _location_names(by_id[aid]):
            qualified[key] = aid
    if qualified:
        # The repair may establish an exact qualified location for the first
        # time. Reuse it in the same batch only on literal matching headings.
        for episode, rows in blocks.items():
            for paragraph, row in rows.items():
                if row.get('kind') != 'scene' or row.get('analysis_only') or row.get('uncertain'):
                    continue
                labels = _heading_places(row,rows)
                if len(labels) == 1 and (key := physical_key(labels[0])) in qualified:
                    aid=qualified[key]
                    if mode_permits(location_source_modes(by_id[aid],blocks),labels[0]):
                        anchors.setdefault((episode, paragraph, key), aid)
    audit = []
    for (episode, paragraph, _), aid in anchors.items():
        fields = definition(by_id[aid])
        usage = fields.get('usage_rules') or {}
        if episode not in (usage.get('episode_ids') or ()):
            source_ref = episode+':'+paragraph
            fields['usage_rules'] = {**usage, 'episode_ids': [*(usage.get('episode_ids') or ()), episode]}
            if aid in new_ids and aid in qualified.values():
                refs = usage.get('evidence_paragraph_ids') or []
                fields['usage_rules']['evidence_paragraph_ids'] = list(dict.fromkeys([*refs, source_ref]))
            by_id[aid]['definition'] = fields
            audit.append({'code': 'location_scope_from_heading', 'asset_id': aid, 'source_ref': source_ref})
    return audit


def _whole_venue_speaks(label):
    # 全场 quantifies a role as a group. Labels that select or identify one
    # individual within the room still need their own speaker binding.
    match = _WHOLE_VENUE_ROLE.fullmatch(label)
    return match is not None and _INDIVIDUAL_VENUE_ROLE.search(match[1]) is None


def collective_speech(catalog, blocks):
    confirmed = set()
    for episode, rows in blocks.items():
        previous = {};cast=[]
        for pid, row in rows.items():
            preceding = previous
            if row.get('kind')=='scene':cast=[]
            if (row.get('kind') in ('action','context') and not row.get('uncertain') and not row.get('analysis_only')
                    and ('（' in (row.get('text') or '') or '(' in (row.get('text') or ''))):
                cast.append(row['text'])
            if row.get('kind') != 'blank':
                previous = row
            if (row.get('kind')!='dialogue' or row.get('uncertain') or row.get('analysis_only')
                    or block_voice_source(row)==DEVICE_VOICE):continue
            key = _name_key(row.get('speaker') or '')
            tagged = preceding.get('text', '').strip().lstrip('▲△').split('（', 1)
            ref = episode+':'+pid
            explicit_label=re.split(r'[:：]',row.get('text') or '',maxsplit=1)[0]
            if (_SINGLE_DELIVERY.search(explicit_label) or key in ('1人','一人')
                    or (re.match(r'^(?:[二两三四五六七八九十2-9]+[名位大]|全体|众)',key)
                        and _INDIVIDUAL_VENUE_ROLE.search(key))):continue
            if (_COLLECTIVE_LABEL.fullmatch(key) or _VENUE_COLLECTIVE.fullmatch(key) or _whole_venue_speaks(key)
                    or re.fullmatch(r'(?:[二两三四五六七八九十2-9]+名|全体|众)[\u4e00-\u9fff]+|(?:guards|officers|soldiers|doctors|assistants|reporters|guests)',key,re.I)
                    or _COLLECTIVE_DELIVERY.search(explicit_label) or _preceding_unison(key,preceding,cast)
                    or (len(tagged)==2 and preceding.get('kind')=='action'
                        and _name_key(tagged[0])==key and _COLLECTIVE_DELIVERY.search(tagged[1]))):
                confirmed.add(ref)
    return confirmed


def _member_lists(role,text):
    n,title=role
    pattern=r'['+_COUNT_TEXT[n]+r']大[\u3400-\u9fff]{0,12}'+re.escape(title)+r'[（(]([^()（）\n]{3,110})[）)]'
    result=[]
    for item in re.findall(pattern,text):
        names=tuple(v.strip() for v in re.split('[、,，]',item))
        if (len(names)==len(set(names))==n and all(name.startswith(title) and len(name)>len(title) for name in names)):
            result.append(names)
    return result


def collective_turns(blocks,confirmed):
    """Only propagate an explicit, unique member list from this very scene."""
    out=[]
    for eid,rows in blocks.items():
        context=[]
        for pid,b in rows.items():
            if b.get('kind')=='scene':context=[]
            if b.get('kind') in ('action','context') and not b.get('uncertain') and not b.get('analysis_only'):
                context.append((pid,b.get('text') or ''))
            ref=eid+':'+pid
            if ref not in confirmed:continue
            label=b.get('speaker') or ''
            fact=dict(source_ref=ref,source_name=label)
            if role:=_counted_role(_name_key(label)):
                lists={names:eid+':'+aid for aid,text in context for names in _member_lists(role,text)}
                if len(lists)==1:
                    names,anchor=next(iter(lists.items()))
                    fact.update(member_names=list(names),members_ref=anchor)
            out.append(fact)
    return out


def speaker_source_index(sources, required=None, *, blocks=None, collective=None):
    """Only single voices need individual attribution. Keep collective lines separately."""
    result={}
    if blocks is None:blocks=_source_blocks(sources)
    if collective is None:collective=collective_speech([],blocks)
    for episode,rows in blocks.items():
        seen=set()
        for pid,row in rows.items():
            label=row.get('speaker')
            if (row.get('kind')!='dialogue' or row.get('uncertain') or row.get('analysis_only')
                    or not isinstance(label,str) or not label or not pid or block_voice_source(row)==DEVICE_VOICE):
                continue
            ref=episode+':'+pid
            if ref in collective:continue
            if required is not None:
                if ref not in required:continue
            elif label in seen:continue
            seen.add(label)
            result.setdefault(label,[]).append(ref)
    return result


_SCREEN_VIEW=re.compile(r'[（(]\s*(?:(?:监控|屏幕|录像|视频|电视)画面(?:中)?|(?:照片|相片|录像|监控|屏幕)中|on screen|in (?:a |the )?(?:photo|footage))\s*[）)]',re.I)


from typing import NamedTuple


class _SpeakerIndex(NamedTuple):
    names: dict
    scope: dict
    evidence: dict
    scenes: dict
    voice_only: set
    parents: dict
    screen: set
    first_seen: dict
    source_voices: dict
    qualified: dict


def _speaker_catalog_index(catalog, blocks):
    """Index eligible identity names separately from the sources supporting each one."""
    names=defaultdict(list)
    scope={}
    evidence={}
    voice_only=set()
    parents={}
    screen=set()
    first_seen={}
    source_voices={}
    looks=look_options(catalog)
    scenes=source_scene_index(blocks)
    for person in catalog:
        if person.get('asset_type')!='CHARACTER':
            continue
        aid=person['asset_id']
        data=definition(person)
        # A singular original speaker is an independent source identity. A
        # group reference describes the collective image, never a random
        # individual member's voice. Explicit collective speech is handled
        # before this index is queried.
        if data.get('crowd_reference') is True or bool(data.get('group_visual_policy')):
            continue
        parents[aid]=person.get('parent_asset_id')
        if any(_SCREEN_VIEW.search(str(name)) for name in (person.get('name'),data.get('source_name'))):
            screen.add(aid)
        labels=_person_names(person)
        if data.get('visual_reference_required') is False and not looks.get(aid):
            voice_only.add(aid)
            source=data.get('source_name') or person.get('name')
            if isinstance(source,str) and block_voice_source({'kind':'dialogue','speaker':source})==OFF_CAMERA_PERSON:
                source_voices[aid]=source.strip().casefold()
        for label in labels:
            names[label].append(aid)
        usage=definition(person).get('usage_rules')
        episodes=usage.get('episode_ids') if isinstance(usage,dict) else None
        refs=_evidence(person,blocks)
        if any(contextual_role(label) for label in labels):
            refs=[ref for ref in refs if person_anchor(blocks[ref.split(':',1)[0]][ref.split(':',1)[1]],labels)]
        evidence[aid]=set(refs)
        scope[aid]={ref.split(':',1)[0] for ref in refs}
        if isinstance(episodes,list):
            scope[aid].update(ep for ep in episodes if isinstance(ep,str))
        # Relationship batches contain only selected episodes. The first
        # grounded appearance must not move when we project a smaller batch.
        anchors={int(m[1]) for value in (person.get('evidence') or [])
                 if isinstance(value,str) and (m:=re.fullmatch(r'EP(\d+):P\d+',value))}
        if anchors:
            first_seen[aid]=min(anchors)
    qualified={}
    if any(len(ids)>1 for ids in names.values()):
        from .relationship_identity_scope import qualified_speaker_facts
        sources=[{'episode_id':eid,'draft':{'blocks':list(rows.values())}} for eid,rows in blocks.items()]
        qualified={r['source_ref']:r['person_ref'] for r in qualified_speaker_facts(catalog,sources)}
    return _SpeakerIndex(names,scope,evidence,scenes,voice_only,parents,screen,first_seen,source_voices,qualified)


def _scoped_speaker_options(index, label, episode, paragraph, *, on_camera=False):
    names,scope,evidence,scenes=index.names,index.scope,index.evidence,index.scenes
    voice_only,parents,screen=index.voice_only,index.parents,index.screen
    first_seen,source_voices=index.first_seen,index.source_voices
    candidates=names.get(_name_key(label),[])
    ref=episode+':'+paragraph
    # Screen-only depictions do not own a namesake's ordinary speech or thoughts.
    # A direct source anchor takes precedence over the view qualifier.
    if screen and len(candidates)>1 and not any(ref in evidence[a] for a in candidates):
        matching=[a for a in candidates if (a in screen)==bool(_SCREEN_VIEW.search(label))]
        candidates=matching or candidates
    if on_camera:
        # An earlier voice-only identity must be supported by this turn to
        # take ownership of a visible occurrence of the same label.
        candidates=[aid for aid in candidates if aid not in voice_only or ref in evidence[aid]]
    if len(candidates)<=1 and not contextual_role(label):
        return candidates
    exact=[aid for aid in candidates if ref in evidence[aid]]
    qualified=index.qualified.get(ref)
    if qualified in candidates and not exact:
        return [qualified]
    if contextual_role(label):
        scene=scenes.get(ref)
        return exact or [aid for aid in candidates if scene is not None
                         and any(scenes.get(r)==scene for r in evidence[aid])]
    if exact:
        return exact
    scoped = [aid for aid in candidates if episode in scope[aid]]
    if scoped:
        return scoped
    # A later namesake with no earlier scope cannot retroactively erase an
    # established VO attribution. Never infer identity from a generic role,
    # an unqualified label, a missing anchor or a competing earlier source.
    if not on_camera and len(candidates)>1 and not any(parents[a] for a in candidates) and re.fullmatch(r'EP\d+',episode):
        now=int(episode[2:])
        prior=[aid for aid in candidates if first_seen.get(aid,0)<=now]
        if (len(prior)==1 and 0<first_seen.get(prior[0],0)<now
                and source_voices.get(prior[0])==label.strip().casefold()
                and not any(int(ep[2:])<=now for aid in candidates if aid!=prior[0]
                            for ep in scope[aid] if re.fullmatch(r'EP\d+',ep))):
            return prior
    # An event-specific child shares its parent's identity. Outside all of
    # those explicit event ranges the parent remains the unambiguous speaker.
    roots = [aid for aid in candidates if not parents[aid]]
    if len(roots) == 1 and all(parents[aid] == roots[0] and scope[aid]
                               for aid in candidates if aid != roots[0]):
        return roots
    return []


def normalize_catalog_offscreen_voices(delta, prior, sources):
    """Recover a new legacy VOICE record only when the exact line proves a solo human voice."""
    additions=delta['new_assets']
    voices=[row for row in additions if row.get('asset_type')=='VOICE' and not row.get('parent_asset_id')]
    if not voices:
        return []
    blocks=_source_blocks(sources)
    catalog=[*prior,*additions]
    owners=_speaker_catalog_index(catalog,blocks)
    collective=collective_speech(catalog,blocks)
    audit=[]
    for asset in voices:
        names=_person_names(asset)
        turns=[]
        for ref in _evidence(asset,blocks):
            episode,pid=ref.split(':',1)
            row=blocks[episode][pid]
            if row.get('kind')!='dialogue':
                continue
            label=row.get('speaker') or ''
            if (row.get('uncertain') or row.get('analysis_only') or not label or _name_key(label) not in names
                    or block_voice_source(row)!=OFF_CAMERA_PERSON or ref in collective
                    or _scoped_speaker_options(owners,label,episode,pid)):
                break
            turns.append(ref)
        else:
            if turns:
                asset['asset_type']='CHARACTER'
                asset['definition']={**definition(asset),'visual_reference_required':False}
                audit.append({'code':'offscreen_voice_identity','asset_id':asset['asset_id'],
                              'source_evidence_ids':turns})
                owners=_speaker_catalog_index(catalog,blocks)
    return audit


def catalog_gaps(catalog, sources, *, scoped_speakers=True, blocks=None, crowd_speech=None, continuing=()):
    if blocks is None:blocks = _source_blocks(sources)
    names,anchored_places = location_index(catalog, blocks)
    speakers = _speaker_catalog_index(catalog,blocks)
    if crowd_speech is None:crowd_speech = collective_speech(catalog, blocks)
    crowd_names={name for asset in catalog if asset.get('asset_type')=='CHARACTER'
                 and (definition(asset).get('crowd_reference') is True or definition(asset).get('group_visual_policy'))
                 for name in _person_names(asset)}
    by_id={asset['asset_id']:asset for asset in catalog}
    modes={a['asset_id']:location_source_modes(a,blocks) for a in catalog if a.get('asset_type')=='LOCATION'}
    gaps = {}
    for episode, rows in blocks.items():
        for pid, row in rows.items():
            if row.get('analysis_only') or row.get('uncertain'):
                continue
            labels = []
            if row.get('kind') == 'dialogue':
                name = row.get('speaker') or ''
                key = _name_key(name)
                if key and (voice := block_voice_source(row)) != DEVICE_VOICE and episode+':'+pid not in crowd_speech and episode+':'+pid not in continuing:
                    options=(_scoped_speaker_options(speakers,name,episode,pid,
                                 on_camera=voice!=OFF_CAMERA_PERSON) if scoped_speakers
                             else speakers.names.get(key,[]))
                    if not options or (scoped_speakers and contextual_role(name) and len(options)>1):
                        detail='原稿说话人缺少本集证据支持的人物身份' if scoped_speakers else '原稿说话人缺少人物身份'
                        if options:
                            detail='本段职业称谓对应多个人物，需按本场原文确认唯一身份'
                        elif scoped_speakers and len(speakers.names.get(key,()))>1:
                            detail='同名人物缺少本句归属依据，请在发言身份的证据中引用本句原文编号'
                        elif key in crowd_names:
                            detail='已有群像只覆盖画面；本句是独立发言，须用原对白编号绑定本场发言者'
                        labels.append(('UNLINKED_SOURCE_SPEAKER', name, detail))
            if row.get('kind') == 'scene':
                for place in _heading_places(row,blocks[episode]):
                    key = physical_key(place)
                    choices=eligible_location_ids(names.get(key,()),modes,place)
                    owner=next(iter(choices)) if len(choices)==1 else None
                    known_episodes=(definition(by_id[owner]).get('usage_rules') or {}).get('episode_ids',()) if owner else ()
                    if episode not in known_episodes and (episode, pid, key) not in anchored_places:
                        if len(choices)>1:
                            detail='原文地点有多个同名候选，请按本场证据确认适用编号（'+'、'.join(sorted(choices))+'）'
                        else:
                            detail='原稿地点缺少本集适用的场景图资产'
                        labels.append(('MISSING_LOCATION_SCOPE', place, detail))
            for code, label, detail in labels:
                identifier = _name_key(label) if code=='UNLINKED_SOURCE_SPEAKER' else label
                issue = gaps.setdefault((code, identifier, detail if code=='MISSING_LOCATION_SCOPE' else ''), {'code':code, 'source_name':label,
                    'source_evidence_ids':[], 'episode_ids':[], 'message':label+'：'+detail})
                if episode not in issue['episode_ids']:
                    issue['episode_ids'].append(episode)
                ref = episode+':'+pid
                if ref not in issue['source_evidence_ids']:
                    issue['source_evidence_ids'].append(ref)
                if code=='UNLINKED_SOURCE_SPEAKER':
                    mode='individual_off_camera' if voice==OFF_CAMERA_PERSON else 'individual_on_camera'
                    current=issue.get('speaker_scope',mode)
                    issue['speaker_scope']=mode if current==mode else 'mixed_individual'
    return list(gaps.values())

def _spoken_group_target(turn, unit):
    """A direct, unquoted second-person group in the source speaker's own line."""
    if (turn.get('voice_mode') != 'spoken' or turn.get('ambiguous_os') or turn.get('ambiguous_visual')
            or unit.get('kind') != 'dialogue'):
        return False
    text = turn.get('text', '').strip()
    source = re.split(r'[:：]', unit.get('text', ''), maxsplit=1)
    heading = source[0].strip()
    # Tone and delivery annotations do not change the source speaker.
    # Keep an explicitly directed heading for prepare_listeners to resolve.
    heading = re.sub(r'\s*[（(](?!\s*(?:对|向|朝|冲))[^（）()]*[）)]\s*$', '', heading)
    if (len(source) != 2 or source[1].strip() != text
            or heading != turn.get('speaker')):
        return False
    # Anchor the grammatical subject at the start. Reported or quoted speech,
    # internal narration and a third person's dealings with a group do not qualify.
    # A named greeting immediately followed by an explicit collective
    # greeting addresses the whole audience, including that person.
    collective = re.sub(r'^[\u4e00-\u9fff]{1,4}(?:叔|伯|姨|婶|老师|先生|女士|医生)[！!]\s*'
                        r'(?=各位)', '', text, count=1)
    vocative = re.match(r'^(?:你们(?:几个|几位|大家)|各位(?:同学|老师|来宾|朋友|先生|女士|同事|代表|乡亲|村民)?们?)'
                        r'(?:[，,！!。！？？：:]|请|听我说|大家好|好[！!。])', collective)
    if vocative or _GROUP.match(text):
        return True
    return bool(re.match(r'^(?:(?:我(?:们)?)?(?:本来|原本)?|(?:本来|原本)我(?:们)?)'
                         r'(?:不想|不愿|没打算|不打算|愿意|想要|要|决定|准备)?(?:再)?'
                         r'(?:跟|和|同|提醒|警告|告诉|请)你们(?:这群|这帮|几个(?=[，,：:！!。])|几位(?=[，,：:！!。]))', text))

def _project_collective_members(payload,units,aliases):
    """Reuse the locked collective turn. A member list never creates cast or a new turn."""
    scenes=(payload.get('formal_scene_relationships') or {}).get('episode',{}).get('scenes') or ()
    turns={t.get('source_paragraph_id'):t for t in payload.get('required_dialogue',())
           if str(t.get('speaker_ref','')).startswith('SPK_') and t.get('turn_ref')
           and t.get('voice_mode')=='spoken' and not t.get('ambiguous_visual') and not t.get('ambiguous_os')}
    if not turns:return
    eid=payload.get('episode_id') or ''
    for scene in scenes:
        confirmed={pid:r.get('source_name') for r in scene.get('catalog_review_bindings',())
                   if r.get('resolution')=='collective_voice' for pid in r.get('source_paragraph_ids',())
                   if pid in turns and pid in units and turns[pid].get('speaker')==r.get('source_name')}
        if not confirmed:continue
        rows={pid:units[pid] for pid in scene.get('source_paragraph_ids',()) if pid in units}
        for pid,name in confirmed.items():
            if pid in rows:rows[pid]={**rows[pid],'speaker':name}
        visible={p['person_ref'] for p in scene.get('people',()) if p.get('presence_type')=='visible'}
        for fact in collective_turns({eid:rows},{eid+':'+pid for pid in confirmed}):
            if not fact.get('member_names'):continue
            candidates=[aliases.get(_name_key(name),set()) & visible for name in fact['member_names']]
            if any(len(ids)!=1 for ids in candidates):continue
            members=[next(iter(ids)) for ids in candidates]
            if len(set(members))!=len(members):continue
            turn=turns[fact['source_ref'].split(':',1)[1]]
            payload.setdefault('collective_speakers',{})[turn['turn_ref']]=members


_DUTY_ADDRESS = re.compile(r'^(?:[男女])?(保镖|保安|护卫|守卫|警察|警员|侍卫|侍者|助理|秘书|医生|大夫|护士|记者|服务员|司机|店员|律师|警卫|guard|bodyguard|assistant|doctor|nurse|reporter)$',re.I)

def _listener_in_scene(label,turn,payload):
    """Do not borrow a lone matching job title from a different scene."""
    role=_DUTY_ADDRESS.fullmatch(label)
    if not role:return None
    scenes=((payload.get('formal_scene_relationships') or {}).get('episode') or {}).get('scenes') or ()
    hits=[r for r in scenes if turn.get('source_paragraph_id') in (r.get('source_paragraph_ids') or ())]
    if len(hits)!=1:return None
    cast={a.get('person_ref') for a in hits[0].get('people') or () if a.get('presence_type') not in ('mentioned','absent')}
    candidates=set()
    for owner in payload.get('person_roster',()):
        ref=owner.get('person_ref')
        if not ref or ref==turn.get('speaker_ref') or ref not in cast:continue
        actual=re.split(r'[（(]',str(owner.get('name') or ''),1)[0]
        if re.match(r'(?:众|若干|[两三四五六几多\d]+名)|.+(?:们|群像|团队)$',actual):continue
        if label.startswith(('男','女')) and actual.startswith(('男','女')) and actual[0]!=label[0]:continue
        for name in [actual,*(owner.get('names_and_aliases') or ())]:
            title=_DUTY_ADDRESS.fullmatch(str(name or '').strip())
            if title and title[1].casefold()==role[1].casefold():candidates.add(ref)
    if len(candidates)==1:return {'person_ref':next(iter(candidates))}
    # The role is unresolved or collective. A known named source mention
    # never comes through here; leave addressee_ref empty without changing cast.
    return {'group':True}

def _appositive(text, offset):
    """A name followed by a description identifying a third party is not a call."""
    return bool(re.match(r"(?:[A-Za-z'-]+|[\u4e00-\u9fff]{2,9})\s*[,，]\s*"
        r"(?:(?:the|that|this)\s+(?:man|woman|one|person|guy|girl|boy|doctor|lawyer|stranger)\s+"
        r"(?:(?:that|who|whom)\s+)?(?:you|I|we|they|he|she)\b|(?:那个|这个)?你(?:曾经|以前|一直|最)?(?:深爱|爱过|认识|等了|喜欢|说|提到)[^，。！？?]{0,7}的(?:那|这)?(?:个|位)?(?:男|女)?人(?=，|。|就是|是|$))",
        text[offset:],re.I))

def prepare_listeners(payload):
    units = {u['paragraph_id']:u for u in payload.get('source_units', ())}
    aliases = defaultdict(set)
    for person in payload.get('person_roster', ()):
        if not person.get('person_ref'):
            continue
        for name in [person.get('name'), *(person.get('names_and_aliases') or ())]:
            if name:
                aliases[_name_key(name)].add(person['person_ref'])
    _project_collective_members(payload,units,aliases)
    for turn in payload.get('required_dialogue', ()):
        if turn.get('voice_mode') == 'internal' or turn.get('ambiguous_os') or turn.get('ambiguous_visual'):
            continue
        unit = units.get(turn.get('source_paragraph_id'), {})
        heading = re.split(r'[:：]', unit.get('text', ''), maxsplit=1)[0]
        target = re.search(r'[（(](?:对着|朝着|对|向|冲)\s*([^（）()，,]+?)(?:说道|说|喊|问)?[）)]', heading)
        if target:
            label = target[1].strip()
            if label in ('众人','大家','所有人','人群'):
                turn['source_listener'] = {'group':True}
            elif (scoped:=_listener_in_scene(label,turn,payload)) is not None:
                turn['source_listener']=scoped
            elif len(aliases[_name_key(label)]) == 1:
                turn['source_listener'] = {'person_ref':next(iter(aliases[_name_key(label)]))}
        elif _spoken_group_target(turn, unit):
            turn['source_listener'] = {'group':True}

def prepare_final_addresses(payload, analysis):
    """Authorize direct, sentence-initial calls from the frozen bilingual cast only."""
    turns = payload.get('required_dialogue', ())
    calls = []
    for turn in turns:
        text = turn.get('text') or ''
        if (turn.get('voice_mode') != 'spoken' or turn.get('source_listener')
                or turn.get('ambiguous_os') or turn.get('ambiguous_visual')
                or not turn.get('speaker_ref') or re.search('[“”「」‘’"]', text)):
            continue
        call = re.search(r"(?<=[!！?？。])\s*([A-Z][a-zA-Z'-]{1,35}|[\u4e00-\u9fff]{2,9})[!！]+\s*$", text)
        if call:
            calls.append((turn, call[1], None))
        for vocative in re.finditer(r"(?<=[!！?？。.])\s*([A-Z][a-zA-Z'-]{1,35}|[\u4e00-\u9fff]{2,9})[,，]\s*(?=\S)",text):
            # A sentence beginning with a name plus comma, never a third-person mention.
            if not _appositive(text,vocative.start(1)):
                calls.append((turn, vocative[1], vocative.start(1)))
    if not calls:
        return
    owners = defaultdict(set)
    for person in payload.get('person_roster', ()):
        if person.get('person_ref'):
            for name in (person.get('name'), *(person.get('names_and_aliases') or ())):
                if isinstance(name, str) and name.strip():
                    owners[name.strip().casefold()].add(person['person_ref'])
    # A bilingual cast entry must link the heading AND the name immediately
    # before the English parenthesis. Reject collisions even outside this scene.
    english = defaultdict(set)
    for row in analysis.splitlines() if isinstance(analysis, str) else ():
        entry = re.match(r"^\s*([\u4e00-\u9fff·]{1,32})[：:]\s*(?:[^，,。；：:（）()]{1,16}[，,]\s*)?"
                         r"([\u4e00-\u9fff·]{1,32})[（(]([A-Z][A-Za-z'-]+)(?: [A-Z][A-Za-z'-]+){0,4}[）)]", row)
        if entry:
            english[entry[3].casefold()].add((entry[1], entry[2]))
    scenes = ((payload.get('formal_scene_relationships') or {}).get('episode') or {}).get('scenes', ())
    for turn, name, offset in calls:
        key = name.casefold()
        refs = set(owners[key])
        if english[key]:
            if len(english[key]) != 1:
                continue
            short, full = next(iter(english[key]))
            if len(owners[short]) != 1 or owners[full] != owners[short]:
                continue
            refs.update(owners[short])
        if len(refs) != 1 or turn['speaker_ref'] in refs:
            continue
        target = next(iter(refs))
        hits = [s for s in scenes if turn.get('source_paragraph_id') in (s.get('source_paragraph_ids') or ())]
        if len(hits) != 1 or not any(p.get('person_ref') == target and p.get('presence_type') == 'visible'
                                    for p in hits[0].get('people', ())):
            continue
        if offset is None:
            turn['final_address'] = {'name':name, 'person_ref':target}
        elif target != turn.get('speaker_ref'):
            turn.setdefault('direct_addresses',{})[str(offset)]={'name':name,'person_ref':target}


def source_listener_changes(turn, roster):
    """Return only explicit direct re-addresses, keyed by original character offset."""
    text = turn.get('text') or ''
    if (turn.get('voice_mode') != 'spoken' or turn.get('ambiguous_os')
            or turn.get('ambiguous_visual') or (turn.get('source_listener') or {}).get('group')):
        return {}
    call = turn.get('final_address')
    if call and not turn.get('source_listener'):
        tail = re.search(r'(?<=[!！?？。])\s*(' + re.escape(call['name']) + r')[!！]+\s*$', text)
        if tail:
            return {tail.start(1):call['person_ref']}
    direct = {int(pos):item['person_ref'] for pos,item in (turn.get('direct_addresses') or {}).items()
              if not turn.get('source_listener') and str(pos).isdigit()
              and text[int(pos):].startswith(item['name']) and not _appositive(text,int(pos))
               and item['person_ref']!=turn.get('speaker_ref')}
    if not any(mark in text for mark in ',，'):
        return direct
    owners = defaultdict(set)
    for person in roster:
        ref = person.get('person_ref')
        if ref and ref != turn.get('speaker_ref'):
            for alias in (person.get('name'), *(person.get('names_and_aliases') or ())):
                if isinstance(alias, str) and alias.strip():
                    owners[alias.strip()].add(ref)
    names = [name for name, refs in owners.items() if len(refs) == 1]
    if not names:
        return direct
    pattern = '|'.join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    calls = re.compile(r'(?:^|(?<=[。！？!?；;.]))\s*(' + pattern + r')\s*[,，]', re.I)
    result = {}
    for match in calls.finditer(text):
        if _appositive(text,match.start(1)):continue
        prefix = text[:match.start(1)]
        if (prefix.count('“') != prefix.count('”') or prefix.count('「') != prefix.count('」')
                or prefix.count('"') % 2 or prefix.count('‘') > prefix.count('’')):
            continue
        # Case insensitive English matches must still identify a unique person.
        refs = {ref for name in names if name.casefold() == match[1].casefold() for ref in owners[name]}
        if len(refs) == 1:
            result[match.start(1)] = next(iter(refs))
    first = next(iter(result), None)
    heading = (turn.get('source_listener') or {}).get('person_ref')
    if (first is None or text[:first].strip() or len(set(result.values())) < 2
            or (heading and heading != result[first])):
        return direct
    return dict(sorted({**result,**direct}.items()))


def addressed_slice(turn, roster, start, end, *, points=None):
    if type(start) is not int or type(end) is not int or end <= start:
        return None
    if points is None:
        points = source_listener_changes(turn, roster)
    covered = [offset for offset in points if offset <= start]
    if not covered or any(start < offset < end for offset in points):
        return None
    return points[max(covered)]


def _redirected_reply(turn, after, offset, payload):
    """Confirm a proposed return to the preceding speaker, without inferring a listener from a mentioned name."""
    text=turn['text']
    if not re.match(r"(?:you\b|你(?!们)|您(?!们))",text[offset:].lstrip(),re.I):
        return False
    pid=turn.get('source_paragraph_id')
    units=payload.get('source_units') or ()
    index=next((i for i,u in enumerate(units) if u.get('paragraph_id')==pid),None)
    if index is None or index<2:
        return False
    previous,action,current=units[index-2:index+1]
    if action.get('kind')!='action' or any(x.get('analysis_only') for x in (previous,action,current)):
        return False
    header=re.split('[：:]',current.get('text',''),1)[0]
    if not re.search(r'[（(](?:回头|转身|转过身|回过头|转头)(?:喊|说|质问|反问)?[）)]',header):
        return False
    if not re.search(r'(?<!没)(?<!未)(?<!不)(回头|转身|转过身|回过头|转头)(喊|说|质问|反问)',action.get('text','')):
        return False
    prior=previous.get('paragraph_id')
    predecessors=[t for t in payload.get('required_dialogue',()) if t.get('source_paragraph_id')==prior]
    if len(predecessors)!=1 or predecessors[0].get('speaker_ref')!=after or predecessors[0].get('voice_mode')!='spoken':
        return False
    in_scene={pid,action.get('paragraph_id'),prior}
    episode=(payload.get('formal_scene_relationships') or {}).get('episode') or {}
    scenes=[s for s in episode.get('scenes',()) if in_scene <= set(s.get('source_paragraph_ids',()))]
    return len(scenes)==1 and {after,turn['speaker_ref']} <= {
        p.get('person_ref') for p in scenes[0].get('people',()) if p.get('presence_type')=='visible'}


def _bracketed_turn(text, offset, turn, payload, roster, speaker, before, after):
    """Speech to A, then an accusation directed at B, with source actions on both sides."""
    opening=re.match(r"\s*([A-Z][\w'-]{1,32}|[\u4e00-\u9fff]{2,6})(?:\.{2,}|…+|[!！,，])",text)
    if not opening:return False
    rest=text[offset:].strip()
    if not (re.search(r'\b(?:you|your)\b|你|您',rest,re.I)
            and re.search(r'(?<!\w)'+re.escape(opening[1])+r'(?!\w)',rest,re.I)):return False
    pid=turn.get('source_paragraph_id')
    units=payload.get('source_units') or []
    idx=next((i for i,u in enumerate(units) if u.get('paragraph_id')==pid),None)
    if not idx or idx+1>=len(units):return False
    side=[units[idx-1],units[idx+1]]
    if any(u.get('kind')!='action' or u.get('analysis_only') or
           re.search('没有|并未|不曾|并不|假如|如果|[“「"]',u.get('text','')) for u in side):return False
    anchors={pid,*(u.get('paragraph_id') for u in side)}
    scenes=((payload.get('formal_scene_relationships') or {}).get('episode') or {}).get('scenes') or ()
    locked=[s for s in scenes if anchors<=set(s.get('source_paragraph_ids') or ())]
    if len(locked)!=1:return False
    cast={p.get('person_ref') for p in locked[0].get('people',()) if p.get('presence_type')=='visible'}
    if not {speaker,before,after}<=cast:return False
    aliases=defaultdict(set)
    for person in roster:
        if person.get('person_ref') in cast:
            for name in (person.get('name'),*(person.get('names_and_aliases') or ())):
                if name and len(name)>=2:aliases[name].add(person['person_ref'])
    if aliases.get(opening[1]) and aliases[opening[1]]!={before}:return False
    def match(u,target):
        a=u.get('text','').strip().lstrip('▲△◆ ').strip()
        return any(a.startswith(name) for name,ids in aliases.items() if ids=={speaker}) and any(
            re.search(r'(?:盯着|看向|瞪向|转向|望向|面向|凝视|转身对|对着)\s*'+re.escape(name)+r'[。！.，, ]*$',a)
            for name,ids in aliases.items() if ids=={target})
    return match(side[0],before) and match(side[1],after)


def _directed_address_change(turn, line, before, roster, payload):
    """Confirm two already named listeners. Never infer a face from a title."""
    after = line.get('addressee_ref')
    speaker = turn.get('speaker_ref')
    if (not payload or not after or not speaker or len({speaker, before, after}) != 3
            or turn.get('voice_mode') != 'spoken' or turn.get('source_listener')
            or turn.get('ambiguous_os') or turn.get('ambiguous_visual')):
        return False
    text, offset = turn.get('text', ''), line.get('part_start')
    if (type(offset) is not int or not 0 < offset < len(text)
            or text[:offset].rstrip()[-1:] not in ('.','!','?','。','！','？')
            or re.search('[“”「」‘’"]', text)):
        return False
    if before is None:
        return _redirected_reply(turn,after,offset,payload)
    if _bracketed_turn(text,offset,turn,payload,roster,speaker,before,after):
        return True
    # An isolated vocative in each part, never a name in the middle of prose.
    call = re.compile(r"([A-Z][a-zA-Z'-]{1,22}|[\u4e00-\u9fff]{1,9})[!！,，]")
    one, two = call.match(text.lstrip()), call.match(text[offset:].lstrip())
    if not one or not two or one[1] == two[1]:
        return False
    anchor = turn.get('source_paragraph_id')
    units = payload.get('source_units') or ()
    i = next((i for i,u in enumerate(units) if u.get('paragraph_id') == anchor), None)
    if not i or units[i-1].get('kind') != 'action' or units[i-1].get('analysis_only'):
        return False
    episode = (payload.get('formal_scene_relationships') or {}).get('episode') or {}
    rows = [s for s in episode.get('scenes', ())
            if {anchor,units[i-1].get('paragraph_id')} <= set(s.get('source_paragraph_ids') or ())]
    if len(rows) != 1:
        return False
    cast = {p.get('person_ref') for p in rows[0].get('people', ()) if p.get('presence_type') == 'visible'}
    if not {speaker,before,after} <= cast:
        return False
    owners = defaultdict(set)
    for p in roster:
        if p.get('person_ref') in cast:
            for name in [p.get('name'), *(p.get('names_and_aliases') or ())]:
                if isinstance(name, str) and name.strip():
                    owners[name.strip()].add(p['person_ref'])
    for label,ref in ((one[1],before),(two[1],after)):
        if label in owners and owners[label] != {ref}:
            return False
    # Translated titles need a second, independent cue in the original action.
    if two[1] not in owners and two[1] not in {'Madam','Sir','Miss','Ma’am',"Ma'am",'夫人','先生','女士','小姐'}:
        return False
    if one[1] not in owners and not re.fullmatch(r"[A-Z][a-z'-]+", one[1]):
        return False
    action = units[i-1].get('text') or ''
    if re.search('没有|并未|不曾|并不|假如|如果|[“「"]', action):
        return False
    def named(ref):
        return '(?:' + '|'.join(re.escape(n) for n,refs in owners.items() if refs == {ref} and n in action) + ')'
    actor, first, second = map(named, (speaker,before,after))
    if '(?:)' in (actor,first,second):
        return False
    return bool(re.search(actor + r'[^。！？]{0,28}先(?:朝向?|对着?|向)' + first
              + r'(?:尖叫|哭喊|求饶|喊|说|求救|问)[^。！？]{0,14}?(?:随即|随后|接着|然后|再)'
              + r'(?:[^。！？，]{0,10}转向' + second + r'|(?:看到|看见|望见)[^。！？，]{0,10}'
              + second + r'[^。！？]{0,30}转向[他她])', action))


def advance_listener(recipients, turn, line, roster, payload=None):
    """Only a new direct address in the source can change a continued speaker's target."""
    ref, target = line.get('turn_ref'), line.get('addressee_ref')
    if ref in recipients and recipients[ref] != target:
        if target is None or (target != addressed_slice(turn, roster, line.get('part_start'), line.get('part_end'))
                and not _directed_address_change(turn, line, recipients[ref], roster, payload)):
            return False
    recipients[ref] = target
    return True


def _reciprocal_pair(shot, turns, units, binding_people):
    """Two on-screen speakers both echoing their own ID in a documented exchange."""
    lines=shot.get('dialogue') or []
    if len(lines)!=2 or len(shot.get('visible_characters',()))!=2:return False
    rows=[turns.get(line.get('turn_ref')) or {} for line in lines]
    speakers=[t.get('speaker_ref') for t in rows]
    if not all(speakers) or len(set(speakers))!=2:return False
    if set(speakers)!={binding_people.get(v.get('binding_ref')) for v in shot['visible_characters']}:return False
    number=rows[0].get('source_turn_index')
    if type(number) is not int or rows[1].get('source_turn_index')!=number+1:return False
    plan=shot.get('director_plan') or ''
    if not re.search(r'反驳|问答|追问|回应|对答|接话|\b(?:answers|replies|retorts)\b',plan,re.I):return False
    for t,line in zip(rows,lines):
        pid=t.get('source_paragraph_id')
        if (line.get('delivery')!='source' or line.get('addressee_ref')!=t['speaker_ref']
                or line.get('speaker_choice') or t.get('voice_mode')!='spoken' or t.get('source_listener')
                or t.get('ambiguous_os') or t.get('ambiguous_visual') or t.get('ambiguous_visual_mixed')
                or pid not in shot.get('source_paragraph_ids',()) or pid not in units
                or line.get('part_start')!=0 or line.get('part_end')!=len(t.get('text',''))):
            return False
        if re.search(r'自言自语|自语|对自己|喃喃|内心|画外|旁白|独白|录音|电话|\b(?:aside|to (?:him|her)self|voice.over|phone)\b',
                     units[pid].get('text','')+plan,re.I):return False
    return True


def _exchange_listener(shot, line, turn, sequence, units, zones, people, bindings):
    """Resolve a spurious self-ID only when a locally evidenced reply has one target."""
    who=turn.get('speaker_ref')
    n=turn.get('source_turn_index')
    pid=turn.get('source_paragraph_id')
    if (not who or line.get('addressee_ref')!=who or type(n) is not int
            or line.get('delivery')!='source' or line.get('speaker_choice')
            or turn.get('voice_mode')!='spoken' or turn.get('source_listener')
            or turn.get('ambiguous_os') or turn.get('ambiguous_visual') or turn.get('ambiguous_visual_mixed')
            or pid not in shot.get('source_paragraph_ids',()) or len(zones.get(pid,()))!=1):
        return
    text=turn.get('text') or ''
    plan=shot.get('director_plan') or ''
    if re.search(r'自言自语|自语|自问|对自己|喃喃|内心|旁白|独白|录音|电话|广播|对众人|\b(?:aside|to (?:him|her)self|voice.over|phone|monologue)\b',
                 units.get(pid,{}).get('text','')+plan,re.I):return
    if not (re.search(r'\b(?:you|your|tell me|answer me)\b|你(?!们)|您|告诉我|回答我',text,re.I)
            and re.search(r'要求|问话|反问|回应|追问|质问|回答|对答|接话|反驳|\b(?:replies|answers|retorts|asks|demands)\b',plan,re.I)):return
    visible={bindings.get(v.get('binding_ref')) for v in shot.get('visible_characters',())}
    if who not in visible or None in visible:return
    scope=people[next(iter(zones[pid]))]
    off=set(re.findall(r'OFFSCREEN\(([^)]+)\)',plan))
    off={bindings.get(ref,ref) for ref in off}
    candidates=(visible|off)-{who}
    if len(candidates)!=1 or not {who,*candidates}<=scope:return
    recipient=next(iter(candidates))
    # With a wider cast, the person just heard off camera must be the one
    # explicitly answered. Do not infer from proximity, labels or wardrobe.
    for other in (sequence.get(n-1),sequence.get(n+1)):
        if not other or other.get('speaker_ref')!=recipient or other.get('voice_mode')!='spoken':continue
        if zones.get(other.get('source_paragraph_id'))!=zones[pid]:continue
        if other.get('ambiguous_os') or other.get('ambiguous_visual'):continue
        if other.get('source_listener') and other['source_listener'].get('person_ref')!=who:continue
        if scope==visible=={who,recipient} or (off=={recipient} and visible=={who}
                and other is sequence.get(n-1) and re.search(r'随后|回应|接话|反问|反驳|\b(?:reply|replies|answers|retorts)\b',plan,re.I)):
            return recipient


def _complete_split_listener(turn,occurrences,roster,zones,scene_people,payload,changes):
    """Propagate one evidenced recipient through omitted fields in a continuous utterance."""
    speaker=turn.get('speaker_ref')
    ref=turn.get('turn_ref')
    pid=turn.get('source_paragraph_id')
    if not speaker or not pid or len(zones.get(pid,()))!=1 or turn.get('source_listener'):
        return
    values={part.get('addressee_ref') for _,part in occurrences}
    if None not in values or len(values)!=2 or speaker in values:return
    recipient=next(iter(values-{None}))
    if {speaker,recipient}-scene_people[next(iter(zones[pid]))]:return
    if recipient not in {row.get('person_ref') for row in roster}:return
    cursor=0
    for shot,line in occurrences:
        if (line.get('part_start')!=cursor or type(line.get('part_end')) is not int or line['part_end']<=cursor
                or pid not in shot.get('source_paragraph_ids',()) or line.get('delivery')=='visual_only'
                or re.search(r'独白|转向|自语|转身问|电话|录音|旁白|turns? to|phone|monologue',shot.get('director_plan') or '',re.I)):
            return
        if cursor and _directed_address_change(turn,line,None,roster,payload):
            return
        cursor=line['part_end']
    if cursor!=(turn.get('char_length') or len(turn.get('text',''))):return
    for _,line in occurrences:
        if line.get('addressee_ref') is None:
            line['addressee_ref']=recipient
            changes.append({'turn_ref':ref,'previous':None,'listener':{'person_ref':recipient},
                            'reason':'continuous_utterance'})


def bind_listeners(obj, payload):
    turns = {t['turn_ref']:t for t in payload.get('required_dialogue', ()) if t.get('turn_ref')}
    listeners = {ref:t['source_listener'] for ref,t in turns.items() if t.get('source_listener')}
    units = {u.get('paragraph_id'): u for u in payload.get('source_units', ())}
    for ref, turn in turns.items():
        if ref not in listeners and _spoken_group_target(turn, units.get(turn.get('source_paragraph_id'), {})):
            listeners[ref] = {'group': True}
    binding_people = {b['binding_ref']:b['person_ref'] for b in payload.get('visual_binding_directory', ())}
    name_owners = defaultdict(set)
    for person in payload.get('person_roster', ()):
        for name in (person.get('name'), *(person.get('names_and_aliases') or ())):
            if isinstance(name,str) and len(name.strip())>=2:
                name_owners[name.strip()].add(person.get('person_ref'))
    zones = defaultdict(set)
    scene_people = {}
    for scene in ((payload.get('formal_scene_relationships') or {}).get('episode') or {}).get('scenes', ()):
        zone = scene.get('scene_id')
        if zone:
            scene_people[zone]={p.get('person_ref') for p in scene.get('people', ())}
            for anchor in scene.get('source_paragraph_ids', ()):
                zones[anchor].add(zone)
    parts = defaultdict(list)
    address_changes = {ref:source_listener_changes(turn, payload.get('person_roster', ())) for ref, turn in turns.items()}
    sequence = {t.get('source_turn_index'):t for t in turns.values()}
    changes = []
    for item in obj.get('segments', ()):
        for shot in item.get('segment',item).get('shots', ()):
            if (_reciprocal_pair(shot,turns,units,binding_people) and
                    all(d['turn_ref'] not in listeners and not address_changes[d['turn_ref']] for d in shot['dialogue'])):
                for line,other in zip(shot['dialogue'],reversed(shot['dialogue'])):
                    target=turns[other['turn_ref']]['speaker_ref']
                    changes.append({'turn_ref':line['turn_ref'],'previous':line['addressee_ref'],
                                    'listener':{'person_ref':target},'reason':'reciprocal_exchange'})
                    line['addressee_ref']=target
            for line in shot.get('dialogue', ()):
                ref = line.get('turn_ref')
                explicit = addressed_slice(turns[ref], (), line.get('part_start'), line.get('part_end'), points=address_changes[ref]) if address_changes.get(ref) else None
                if explicit and 'addressee_ref' in line:
                    if line['addressee_ref'] != explicit:
                        changes.append({'turn_ref':ref,'previous':line['addressee_ref'],'listener':{'person_ref':explicit},'reason':'source_vocative'})
                        line['addressee_ref'] = explicit
                    continue
                if ref in listeners and 'addressee_ref' in line and line['addressee_ref'] != listeners[ref].get('person_ref'):
                    changes.append({'turn_ref':ref,'previous':line['addressee_ref'],'listener':listeners[ref]})
                    line['addressee_ref'] = listeners[ref].get('person_ref')
                elif ref in turns and ref not in listeners and 'addressee_ref' in line:
                    parts[ref].append((shot, line))
    for ref, occurrences in parts.items():
        turn = turns[ref]
        if (not address_changes[ref] and len(occurrences)==1
                and occurrences[0][1].get('part_start')==0 and occurrences[0][1].get('part_end')==len(turn.get('text',''))):
            shot,line=occurrences[0]
            target=_exchange_listener(shot,line,turn,sequence,units,zones,scene_people,binding_people)
            if target:
                changes.append({'turn_ref':ref,'previous':line['addressee_ref'],'listener':{'person_ref':target},'reason':'direct_exchange'})
                line['addressee_ref']=target
        if len(occurrences) < 2 or turn.get('voice_mode') != 'spoken' or turn.get('ambiguous_os') or turn.get('ambiguous_visual'):
            continue
        if not address_changes[ref]:
            _complete_split_listener(turn,occurrences,payload.get('person_roster',()),zones,scene_people,payload,changes)
        first_shot, first_line = occurrences[0]
        speaker = turn.get('speaker_ref')
        recipient = first_line['addressee_ref']
        if first_line.get('part_start') != 0 or not speaker or recipient in (None, speaker):
            continue
        # A descriptive mention in a split turn does not transfer the listener.
        for _,line in occurrences[1:]:
            start=line.get('part_start')
            if (type(start) is int and start>0 and _appositive(turn.get('text',''),start)
                    and not address_changes[ref] and line.get('addressee_ref')!=recipient
                    and turn.get('source_paragraph_id') in first_shot.get('source_paragraph_ids',())):
                changes.append({'turn_ref':ref,'previous':line.get('addressee_ref'),
                                'listener':{'person_ref':recipient},'reason':'descriptive_mention'})
                line['addressee_ref']=recipient
        if any(line['addressee_ref'] not in (None, speaker, recipient) for _, line in occurrences):
            continue
        source_id = turn.get('source_paragraph_id')
        if not source_id or source_id not in first_shot.get('source_paragraph_ids', ()):
            continue
        first_visible = {binding_people.get(actor.get('binding_ref')) for actor in first_shot.get('visible_characters', ())}
        first_plan = first_shot.get('director_plan') or ''
        named = [re.escape(name) for name, owners in name_owners.items() if owners == {recipient}]
        labels=[re.escape('PERSON('+recipient+')'),*named]
        directed = bool(re.search(r'(?<!没)(?<!未)(?<!不)(?:面向|朝向|对着|朝|向|对)'
                                  r'[^。！？；;，,]{0,10}(?:'+ '|'.join(labels)
                                  +r')[^。！？；;]{0,26}(?:说|发令|发言|开口|告知|提醒|回答|问|对白)',first_plan))
        scope=zones.get(source_id,())
        scoped_listener=(speaker in first_visible and directed and len(scope)==1
                         and {speaker,recipient}<=scene_people[next(iter(scope))])
        previous_end=first_line.get('part_end')
        for shot, line in occurrences[1:]:
            continuous = type(previous_end) is int and line.get('part_start')==previous_end
            previous_end=line.get('part_end') if continuous else None
            if not continuous or line['addressee_ref'] not in (None, speaker):
                continue
            anchors=shot.get('source_paragraph_ids', ())
            visible = {binding_people.get(row.get('binding_ref')) for row in shot.get('visible_characters', ())}
            same_pair = visible == {speaker, recipient}
            reaction_to_established_pair = {speaker, recipient}.issubset(first_visible) and line.get('delivery') == 'off_screen'
            known_scene = scoped_listener and any(zones.get(a)==zones[source_id] for a in anchors)
            if ((source_id in anchors and (same_pair or reaction_to_established_pair)) or known_scene):
                changes.append({'turn_ref':ref,'previous':line['addressee_ref'],'listener':{'person_ref':recipient},
                                'reason':'same_turn_continuation'})
                line['addressee_ref'] = recipient
    return changes


def prepare_actions(request):
    """Freeze explicit action clauses independently of the model's shot descriptions."""
    from .edit_transitions import direct_cuts
    from .director_blocking import action_clauses, CUE_RULE
    from .storyboard_transitions import classify, RULE
    payload = request['payload']
    prepared = classify(payload)
    if prepared is not payload:
        payload.update(prepared)
        request['system'] += '\n'+RULE
    speaking = {t.get('source_paragraph_id') for t in payload.get('required_dialogue', ())}
    beats = {}
    for unit in payload.get('source_units', ()):
        pid = unit.get('paragraph_id')
        if unit.get('analysis_only') or unit.get('kind') != 'action' or not pid or pid in speaking:
            continue
        text = direct_cuts(unit.get('text','')).strip().lstrip('▲△●◆').strip()
        if not text:continue
        beats[pid] = action_clauses(text)
    payload['required_action_clauses'] = beats
    if beats:
        request['system'] += '\n'+CUE_RULE


_ACTION_REF=re.compile(r'\[ACTION (P[0-9]+)\.([0-9]+)\]')
_BELL_COUNT=re.compile(r'(?:门铃(?:声)?|铃声)[，、\s]*(?:连续|接连|连着|一共|共|又|再|清脆地|短促地|突然|一连|连|响起|响了|响|了|鸣响|\s)*([两一二三四五六七八九十\d]+)\s*(?:声|下|次)')


def _bell_counts(text):
    digits={'一':1,'两':2,'二':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'九':9,'十':10}
    counts=set()
    for token in _BELL_COUNT.findall(text):
        if token.isdecimal():counts.add(int(token))
        elif token in digits:counts.add(digits[token])
    return counts


def discard_redundant_markers(obj,payload):
    """A redundant action tag for an already assigned speech is not an action."""
    turns={t['turn_ref']:t['source_paragraph_id'] for t in payload.get('required_dialogue',())
           if t.get('turn_ref') and t.get('source_paragraph_id')}
    spoken={u.get('paragraph_id') for u in payload.get('source_units',()) if u.get('kind')=='dialogue'}
    spoken.difference_update(payload.get('required_action_clauses') or {})
    dropped=[]
    for i,row in enumerate(obj.get('segments',()),1):
        for h,shot in enumerate(row.get('segment',row).get('shots',()),1):
            text=shot.get('director_plan') or ''
            if '[ACTION ' not in text:continue
            covered={turns.get(d.get('turn_ref')) for d in shot.get('dialogue',()) if d.get('delivery')!='visual_only'}
            ids=spoken.intersection(covered,shot.get('source_paragraph_ids',()))
            def discard(m):
                if m[1] in ids and m[2]=='1':
                    dropped.append({'segment':i,'shot':h,'marker':m[0]})
                    return ''
                return m[0]
            cleaned=_ACTION_REF.sub(discard,text)
            if cleaned.strip():shot['director_plan']=cleaned
    return dropped


def action_issues(obj,payload,*,assignment=None,spans=None):
    """Compile the source once. Never change the issued list or the original receipt."""
    from .director_blocking import continues, shot_targets, split_performance
    beats=payload.get('required_action_clauses') or {}
    anchors=defaultdict(list)
    shots={}
    explicit=defaultdict(dict)
    splits={}
    overrides={} if spans is None else spans
    issues=[]
    prior=None
    for index,row in enumerate(obj.get('segments',())):
        for number,shot in enumerate(row.get('segment',row).get('shots',()),1):
            target=(index,number)
            shots[target]=shot
            refs=set(shot.get('source_paragraph_ids',()))
            direction=shot.get('director_plan','')
            for pid in refs.intersection(beats):
                anchors[pid].append(target)
            for m in _ACTION_REF.finditer(direction):
                pid,part=m[1],int(m[2])-1
                issued=beats.get(pid,())
                owned=explicit[pid]
                if pid in refs and 0<=part<len(issued) and part not in owned:
                    owned[part]=target
                    continue
                # Some receipts count a continuing camera view as an extra action.
                # Accept only the next view of the last issued cue, with no gaps.
                extra=bool(issued) and part==len(issued) and len(owned)==len(issued)
                cue=part-1 if extra else part
                if (prior is not None and pid in refs and owned.get(cue)==prior
                        and (pid,cue) not in splits and continues(shots[prior],shot)):
                    cuts=split_performance(issued[cue],shots[prior],shot,extra)
                    if cuts:
                        overrides[prior,pid,cue]=cuts[0]
                    overrides[target,pid,part]=cuts[1] if cuts else ''
                    splits[pid,cue]=(target,cuts)
                    continue
                issues.append({'code':'INVALID_ACTION_REF','paragraph_id':pid,'segment_index':index,
                               'shot_index':number-1,'detail':f'第{index+1}段第{number}镜的动作编号无效或重复：'+m[0]})
            prior=target
            # An unambiguous, explicit count can conflict even when phrasing differs.
            # Silence about the count is fine; the source track supplies it.
            if '铃' in direction:
                expected=_bell_counts(' '.join(line for pid in refs for line in beats.get(pid,())))
                actual=_bell_counts(direction)
                if len(expected)==1 and len(actual)==1 and expected!=actual:
                    issues.append({'code':'ACTION_COUNT_CONFLICT','segment_index':index,
                                   'detail':f'第{index+1}段第{number}镜门铃次数冲突，原稿{next(iter(expected))}声，分镜{next(iter(actual))}声。'})
    for pid,clauses in beats.items():
        if not anchors[pid]:
            # The separate source-paragraph coverage validator locates missing anchors.
            continue
        if assignment is not None:
            targets=shot_targets(clauses,anchors[pid],explicit[pid],shots)
            for part,(clause,target) in enumerate(zip(clauses,targets,strict=True)):
                follow,pieces=splits.get((pid,part),(None,None))
                for (i,h),line in zip((target,follow),pieces or [clause]):
                    assignment.setdefault(str(i+1),{}).setdefault(str(h),[]).append(line)
    return issues


def expand_action_refs(obj,payload,spans=None):
    if spans is None:
        spans={}
        issues=action_issues(obj,payload,spans=spans)
        if issues:raise ValueError(issues[0]['detail'])
    for i,row in enumerate(obj.get('segments',())):
        for h,shot in enumerate(row.get('segment',row).get('shots',()),1):
            text=shot.get('director_plan','')
            if '[ACTION ' in text:
                def render(m):
                    key=((i,h),m[1],int(m[2])-1)
                    if key in spans:return spans[key]
                    return payload['required_action_clauses'][m[1]][key[2]]
                shot['director_plan']=_ACTION_REF.sub(render,text)


def consolidate_locations(catalog, retained_ids, sources):
    """Merge evidenced designs without dropping a source-supported place binding."""
    blocks=_source_blocks(sources)
    by_place=defaultdict(list)
    by_id={a['asset_id']:a for a in catalog}
    location_context={a['asset_id']:location_source_modes(a,blocks)
                      for a in catalog if a.get('asset_type')=='LOCATION'}
    source_places={physical_key(place) for rows in blocks.values() for row in rows.values()
                   if row.get('kind')=='scene' and not (row.get('analysis_only') or row.get('uncertain'))
                   for place in _heading_places(row,rows)}
    discarded={}
    for asset in sorted(catalog,key=lambda a:a['asset_id'] not in retained_ids):
        if asset.get('asset_type')!='LOCATION':continue
        aid=asset['asset_id']
        fields=definition(asset)
        if _ALTERED_LOCATION.search(asset.get('name','')):
            continue
        if any(state.get('requires_additional_reference') for state in fields.get('physical_states') or ()
               if isinstance(state,dict) and state.get('evidence')):continue
        label=fields.get('source_name') or asset.get('name') or ''
        label=re.sub(r'(?:[（(](?:日景|夜景|白天|夜晚|day|night)[）)]|[· /-](?:日景|夜景|白天|夜晚|day|night))$','',label,flags=re.I)
        key=physical_key(label)
        if not key:continue
        modes=location_context[aid]
        if len(modes)>1:continue
        geography=fields.get('building') or fields.get('parent_location') or fields.get('address') or ''
        identifier=(key,str(geography))
        # The new row must cite its primary place in frozen source. Match same
        # physical place, not the same display title across different settings.
        _,anchors=location_index([asset],blocks) if aid not in retained_ids else ({},{})
        primary=any(k==key for _,_,k in anchors)
        # Historical day/night duplicates may have only an episodic scope.
        # Accept that limited case, but do not promote unproved aliases.
        display=asset.get('name') or ''
        lighting_variant=key in source_places and physical_key(display)==key and bool(re.search(
            r'[（(](?:日景|夜景|白天|夜晚|day|night)[）)]$',display,re.I))
        primary=primary or lighting_variant
        matches=[old for old in by_place[identifier]
                 if not (modes and location_context[old] and not modes.intersection(location_context[old]))]
        if aid in retained_ids or not primary or len(matches)!=1:
            by_place[identifier].append(aid)
            continue
        previous=matches[0]
        target=by_id[previous]
        target_definition=target.setdefault('definition',{})
        old=target_definition.setdefault('usage_rules',{})
        new=fields.get('usage_rules') or {}
        verified_keys={k for _,_,k in anchors}
        aliases=[x for x in fields.get('aliases') or ()
                 if isinstance(x,str) and physical_key(x) in verified_keys
                 and mode_permits(modes,x) and not _ALTERED_LOCATION.search(x)]
        # Never silently turn an unmerged, separately named interior/exterior
        # area into an alias, even if its name appears on a candidate record.
        other_modes={name for other,scopes in location_context.items()
                     if other not in (aid,previous) and modes and scopes and not modes.intersection(scopes)
                     for name in _location_names(by_id[other])}
        def same_region(name):
            alias_key=physical_key(name)
            return not ('·' in key and '·' in alias_key and key.split('·',1)[0]!=alias_key.split('·',1)[0])
        aliases=[name for name in aliases if physical_key(name) not in other_modes and same_region(name)]
        if aliases:
            target_definition['aliases']=list(dict.fromkeys([*(target_definition.get('aliases') or []),*aliases]))
        if not location_context[previous] and len(modes)==1:
            target_definition['source_space_mode']=next(iter(modes))
        for field in ('episode_ids','evidence_paragraph_ids','phases'):
            if new.get(field):
                old[field]=list(dict.fromkeys([*(old.get(field) or ()),*new[field]]))
        if asset.get('evidence'):
            target['evidence']=list(dict.fromkeys([*(target.get('evidence') or ()),*asset['evidence']]))
        discarded[aid]=previous
    return [a for a in catalog if a['asset_id'] not in discarded],discarded

_FLOOR_WINDOW = re.compile(r'^[△▲◆\s]*(?P<place>(?:第)?[一二两三四五六七八九十\d]+(?:楼|层)的?[^，。！？\n]{0,10}?窗)')
_AT_WINDOW = re.compile(r'(?:站|坐|立|靠)在窗(?:前|边|旁|后)|(?:窗内|窗口内)')
_INDOOR_WINDOW_VIEW = re.compile(r'窗内|从室内|在窗后|(?:拉上|拉开|合上)(?:了)?窗帘')


def relationship_space_evidence(blocks):
    """Return directly established spaces with frozen paragraphs, without rewriting the draft."""
    rows = list(blocks.values())
    evidence = []
    for i, row in enumerate(rows):
        if row.get('analysis_only') or row.get('uncertain'):
            continue
        text = row.get('text') or ''
        if row.get('kind') == 'scene' and without_flashback_marker(text) != text:
            labels = _heading_places(row,blocks)
            if len(labels) == 1:
                evidence.append({'paragraph_id':row['id'], 'place':labels[0], 'time_layer':'FLASHBACK'})
        elif row.get('kind') == 'action' and (match := _FLOOR_WINDOW.match(text)):
            actions = []
            for following in rows[i:i+4]:
                if following.get('kind') == 'scene':
                    break
                if following.get('kind') == 'action' and not (following.get('analysis_only') or following.get('uncertain')):
                    actions.append(following)
            details = '\n'.join(action.get('text') or '' for action in actions)
            if _AT_WINDOW.search(details) and _INDOOR_WINDOW_VIEW.search(details):
                evidence.append({'paragraph_id':row['id'], 'place':match['place'], 'space_mode':'内',
                                 'action_ids':[action['id'] for action in actions[1:]]})
    return evidence


def _evidenced_flashback_location(episode, row, locations, labels, modes, proof):
    title = row['place']
    key = physical_key(title)
    source_ref = episode+':'+row['paragraph_id']
    choices = {aid for aid in locations if mode_permits(modes[aid],title)
               and (key in labels[aid] or (source_ref in proof[aid] and
                    any(label == key.split('·')[-1] for label in labels[aid])))}
    anchored = {aid for aid in choices if source_ref in proof[aid]}
    return anchored or choices


def _window_key(value):
    return physical_key(value).replace('的','').removesuffix('内')


def _doorway_cutaways(previous,scene,blocks,people):
    """A preceding room remains visible across a door, only for the named actor
    explicitly kept behind that door by this shot and by the locked text."""
    if not previous or scene.get('time_layer')!=previous.get('time_layer') or scene.get('return_to'):return {}
    from .relationship_look_continuity import _positive_time,_scene_rows,_BREAK
    times={_positive_time(_scene_rows(s,blocks)) for s in (previous,scene)}
    if len(times)>1:return {}
    old=previous.get('location_refs') or []
    if len(old)!=1 or old[0] not in (scene.get('location_refs') or []):return {}
    former={p.get('person_ref') for p in previous['people'] if p.get('presence_type')=='visible'
            and (not p.get('location_refs') or old==p['location_refs'])}
    names={name for name,refs in people.items() if len(refs)==1 and refs[0] in former}
    candidates=[p.get('person_ref') for p in scene['people']
                if p.get('person_ref') in former and p.get('location_refs')==old and p.get('presence_type')=='visible']
    if not names or not candidates:return {}
    kept=[]
    for pid in scene.get('source_paragraph_ids') or []:
        row=blocks.get(pid,{})
        if row.get('kind') not in ('action','scene') or row.get('uncertain') or row.get('analysis_only'):continue
        text=(row.get('text') or '').casefold()
        if _BREAK.search(text):return {}
        if row.get('kind')!='action':continue
        for name in names:
            if people[name][0] not in candidates:continue
            escaped=re.escape(name)
            if re.search(r'(?:门后|门内|门背后|房门内侧)的?\s*'+escaped+r'|'+escaped+r'(?:仍|依然|正)?(?:在|躲在|站在|留在|靠在)(?:房)?门(?:后|内|背后)|\b'+escaped+r'\s+(?:is |remains |stays )?(?:behind|inside) the door\b',text):
                kept.append(pid)
                break
    return {old[0]:kept} if kept else {}


def bind_source_places(relationships,sources,catalog,*,scene_scope=None,verified_locations=None,mentioned_only=()):
    """Keep the heading's main location and separately validate additional positions."""
    from .source_evidence_refs import local_evidence_ids
    source=_source_blocks(sources)
    names,anchored=location_index(catalog,source)
    locations={a['asset_id']:a for a in catalog if a.get('asset_type')=='LOCATION'}
    modes={aid:location_source_modes(row,source) for aid,row in locations.items()}
    proof={aid:set(_evidence(a,source)) for aid,a in locations.items()}
    doorway_names=defaultdict(list)
    for actor in catalog:
        if actor.get('asset_type')=='CHARACTER':
            for name in _person_names(actor):
                if len(name)>=2:doorway_names[name.casefold()].append(actor['asset_id'])
    labels={aid:_location_names(a) for aid,a in locations.items()}
    repairs=[]
    for episode,entry in relationships.get('episodes',{}).items():
        main=[]
        blocks=source.get(episode,{})
        spaces={row['paragraph_id']:row for row in relationship_space_evidence(blocks)}
        targets=(scene_scope or {}).get(episode)
        present_locations=defaultdict(set)
        for row in entry.get('scenes',()):
            if row.get('time_layer')=='PRESENT':
                for aid in row.get('location_refs') or ():
                    present_locations[aid].add(row['scene_id'])
        previous_scene=None
        for scene in entry.get('scenes',()):
            previous,previous_scene=previous_scene,scene
            writable=targets is None or scene.get('scene_id') in targets
            paragraphs=scene.get('source_paragraph_ids') or []
            headings={}
            heading_keys=set()
            heading_titles=[]
            current=()
            flashback=None
            for pid in paragraphs:
                row=blocks.get(pid,{})
                if row.get('kind')!='scene':
                    continue
                historical=spaces.get(pid)
                places=[historical['place']] if historical else _heading_places(row,blocks)
                keys=[physical_key(place) for place in places]
                choices=set()
                for key,place in zip(keys,places):
                    aid=anchored.get((episode,pid,key))
                    choices.update({aid} if aid else eligible_location_ids(names.get(key,()),modes,place))
                if historical:
                    choices=_evidenced_flashback_location(episode,historical,locations,labels,modes,proof)
                    if len(choices)==1:
                        flashback=historical
                if not keys:
                    continue
                headings[pid]=choices
                heading_titles.extend(places)
                heading_keys.update(keys)
                found=tuple(sorted(choices))
                if writable and current and found!=current:
                    raise ValueError('场次跨越不同原稿地点，需要按该场标题拆分：'+episode+':'+pid)
                current=found
            if headings:
                main=list(current)
            if not writable:
                continue
            prior=scene.get('location_refs') or []
            if any(aid not in locations for aid in prior):
                continue  # The caller rejects unissued IDs as technical errors.
            declared=names.get(physical_key(scene.get('place')),set())
            main_refs=([] if not current and declared and not declared.intersection(main) else main)
            original_time_layer=scene.get('time_layer')
            if (not headings and original_time_layer in ('FLASHBACK','DREAM') and len(prior)==1
                    and (verified_locations or {}).get((episode,scene['scene_id'],prior[0]))):
                from .scene_evidence import neutral_location
                if neutral_location(locations[prior[0]]):
                    # Scoped to this scene. Leave the preceding real heading
                    # intact for the return to the present.
                    main_refs=prior.copy()
            if flashback:
                scene['time_layer']='FLASHBACK'
            supplied=defaultdict(list)
            for row in scene.get('location_evidence') or []:
                if isinstance(row,dict) and row.get('location_ref') in prior:
                    aid=row['location_ref']
                    refs=local_evidence_ids(row.get('source_evidence_ids') or [],episode,paragraphs)
                    supplied[aid].extend(refs)
            action_keys={pid:physical_key(blocks[pid].get('text')) for pid in paragraphs
                         if blocks.get(pid,{}).get('kind') in ('action','narration')}
            doorway=_doorway_cutaways(previous,scene,blocks,doorway_names) if len(prior)>1 and not flashback else {}
            kept={}
            dropped={}
            replaced={}
            grounded={}
            windows=[]
            for pid in paragraphs:
                cue=spaces.get(pid)
                if not cue or not cue.get('action_ids'):
                    continue
                window_ids=set(cue['action_ids']) & set(paragraphs)
                if not window_ids:
                    continue
                key=_window_key(cue['place'])
                local_refs={episode+':'+p for p in window_ids|{pid}}
                choices=[aid for aid in locations if '外' not in modes[aid]
                         and (aid in prior or local_refs.intersection(proof[aid]))
                         and any(part==key for label in labels[aid] for part in (
                             _window_key(label),_window_key(label.split('·')[-1])))]
                targets_for_window=[aid for aid in choices if aid in prior] or choices
                use=targets_for_window[0] if len(targets_for_window)==1 else None
                windows.append((pid,window_ids,use))
                hints=entry.setdefault('unresolved',[])
                def matches_window(hint):
                    return (hint.get('kind')=='MISSING_LOCATION'
                            and _window_key(hint.get('target_ref'))==key
                            and pid in local_evidence_ids(hint.get('source_evidence_ids') or [],episode,paragraphs))
                if use:
                    grounded[use]=[p for p in paragraphs if p in window_ids]
                    hints[:]=[hint for hint in hints if not isinstance(hint,dict) or not matches_window(hint)]
                elif not any(matches_window(hint) for hint in hints if isinstance(hint,dict)):
                    hints.append({'kind':'MISSING_LOCATION','target_ref':cue['place'],
                                  'source_evidence_ids':[pid],
                                  'description':f'{scene["scene_id"]} 原稿明确在楼上窗内，需要确认这一实际空间的参考。'})
            for aid in prior:
                refs=[pid for pid in paragraphs if
                      ((pid in headings and aid in headings[pid]) or
                       (pid in action_keys and (episode+':'+pid in proof[aid] or
                        any(len(label)>=2 and label in action_keys[pid] for label in labels[aid]))))]
                usage=definition(locations[aid]).get('usage_rules') or {}
                usage=usage if isinstance(usage,dict) else {}
                declared_episodes=usage.get('episode_ids')
                event_bound=bool((usage.get('start_event') or usage.get('end_event')) and
                    isinstance(declared_episodes,list) and declared_episodes and episode not in declared_episodes)
                if not main_refs and aid==prior[0] and not event_bound:
                    short_title=(len(prior)==len(heading_keys)==1 and any(
                        mode_permits(modes[aid],title)
                        and (physical_key(title) in labels[aid] or qualified_place_alias(physical_key(title),labels[aid]))
                        for title in heading_titles))
                    if not headings or short_title:
                        main_refs=[aid]
                        if headings:
                            main=main_refs
                trusted=(verified_locations or {}).get((episode,scene['scene_id'],aid),set())
                if (flashback and len(main_refs)==1 and aid not in main_refs
                        and present_locations[aid]-{scene['scene_id']}
                        and not mode_permits(modes[aid],flashback['place']) and not refs and not trusted):
                    # An earlier present-day location is not a default inside an explicit flashback.
                    replaced[aid]=main_refs[0]
                    continue
                for anchor,window_ids,use in windows:
                    related=window_ids|{anchor}
                    if (aid not in main_refs and aid!=use and modes[aid]=={'外'}
                            and set(supplied[aid]).intersection(related)
                            and not ((set(supplied[aid])|set(refs))-related)
                            and not trusted):
                        replaced[aid]=use
                        break
                if aid in replaced:
                    continue
                evidence=[pid for pid in supplied[aid] if (
                    (pid in headings and aid in headings[pid]) or
                    (pid in action_keys and (not event_bound or pid in trusted)))]
                refs=list(dict.fromkeys([*refs,*evidence,*doorway.get(aid,())]))
                if aid in main_refs or refs:
                    kept[aid]=refs
                else:
                    dropped[aid]=supplied[aid]
            for aid,refs in grounded.items():
                kept[aid]=list(dict.fromkeys([*(kept.get(aid) or ()),*refs]))
            replacement=list(dict.fromkeys([*main_refs,*kept]))
            if 'location_evidence' in scene or any(refs for aid,refs in kept.items() if aid not in main_refs):
                scene['location_evidence']=[{'location_ref':aid,'source_evidence_ids':refs}
                                            for aid,refs in kept.items() if aid not in main_refs and refs]
                for row in scene['location_evidence']:
                    aid=row['location_ref']
                    refs=grounded.get(aid)
                    if refs and set(refs)<=set(row['source_evidence_ids']):
                        row['source_evidence_ids']=refs
                        row['source_grounded']=True
            prior_occupants={aid:[p for p in scene.get('people',()) if aid in p.get('location_refs',())]
                             for aid in dropped}
            if replaced:
                for person in scene.get('people',()):
                    refs=person.get('location_refs')
                    if isinstance(refs,list):
                        person['location_refs']=list(dict.fromkeys(replaced.get(aid,aid) for aid in refs
                                                                  if replaced.get(aid,aid) is not None))
            if flashback and len(main_refs)==1:
                for person in scene.get('people',()):
                    if not person.get('location_refs') and presence_type(person)=='visible':
                        # An explicit original heading gives the unique location only when no other space was kept.
                        if replacement==main_refs:
                            person['location_refs']=main_refs.copy()
            if dropped:
                hints=entry.setdefault('unresolved',[])
                for aid,refs in dropped.items():
                    # A named listener in another room may be explicitly
                    # mentioned only. Their room is not an extra camera setup.
                    occupants=prior_occupants[aid]
                    if (not any(r in action_keys for r in refs) and not any(presence_type(p)=='visible' for p in occupants)
                            and ((episode,scene['scene_id'],aid) in mentioned_only or
                                 (occupants and all(presence_type(p)=='mentioned' for p in occupants)))):
                        continue
                    anchor=list(dict.fromkeys(refs)) or next(([pid] for pid in paragraphs
                        if blocks.get(pid,{}).get('kind') in ('action','scene')),paragraphs[:1])
                    if not anchor:
                        continue
                    if not any(h.get('kind')=='MISSING_LOCATION' and
                               set(anchor).intersection(local_evidence_ids(h.get('source_evidence_ids') or [],episode,paragraphs)) and
                               aid in (h.get('description') or '') for h in hints if isinstance(h,dict)):
                        hints.append({'kind':'MISSING_LOCATION','source_evidence_ids':anchor,
                                      'unconfirmed_location_ref':aid,
                                      'description':f'{scene["scene_id"]} 次要位置 {aid}（{locations[aid]["name"]}）未能按本场原文确认。请只核对该位置与相关人物，保留有依据的其他位置。'})
                for person in scene.get('people',()):
                    if isinstance(person.get('location_refs'),list):
                        person['location_refs']=[aid for aid in person['location_refs'] if aid not in dropped]
            if replacement!=prior or scene.get('time_layer')!=original_time_layer:
                scene['location_refs']=replacement
                repairs.append({'episode_id':episode,'scene_id':scene.get('scene_id'),'original':prior,
                                'replacement':replacement,'unconfirmed_location_refs':list(dropped),
                                **({'replaced_location_refs':replaced} if replaced else {})})
    return repairs


def repair_replayed_location_scope(catalog, sources, before, after):
    """Move an obsolete range marker only when replay proves the exact sole heading owner."""
    blocks=_source_blocks(sources)
    locations={a['asset_id']:a for a in catalog if a.get('asset_type')=='LOCATION'}
    audit=[]
    for eid,entry in after['episodes'].items():
        previous={row['scene_id']:row for row in before['episodes'][eid]['scenes']}
        for scene in entry['scenes']:
            prior=previous.get(scene['scene_id']) or {}
            old,new=prior.get('location_refs',[]),scene.get('location_refs',[])
            if len(old)!=1 or len(new)!=1 or old==new:
                continue
            titles=[(pid,_heading_places(blocks.get(eid,{}).get(pid,{}),blocks.get(eid))) for pid in scene['source_paragraph_ids']
                    if blocks.get(eid,{}).get(pid,{}).get('kind')=='scene']
            if len(titles)!=1 or len(titles[0][1])!=1:
                continue
            pid,labels=titles[0]
            key=physical_key(labels[0])
            old_names,new_names=(_location_names(locations[aid]) for aid in (old[0],new[0]))
            if (key in old_names or qualified_place_alias(key,old_names)
                    or not (key in new_names or qualified_place_alias(key,new_names))):
                continue
            ref=eid+':'+pid
            old_usage=definition(locations[old[0]]).get('usage_rules') or {}
            refs=old_usage.get('evidence_paragraph_ids') or []
            if ref not in refs or ref in (locations[old[0]].get('evidence') or ()):
                continue
            old_usage['evidence_paragraph_ids']=[item for item in refs if item!=ref]
            new_usage=locations[new[0]].setdefault('definition',{}).setdefault('usage_rules',{})
            new_usage['evidence_paragraph_ids']=list(dict.fromkeys([*(new_usage.get('evidence_paragraph_ids') or ()),ref]))
            new_usage['episode_ids']=list(dict.fromkeys([*(new_usage.get('episode_ids') or ()),eid]))
            audit.append({'code':'recovered_location_heading_scope','source_ref':ref,
                          'previous_asset_id':old[0],'asset_id':new[0]})
    return audit


def wardrobe_candidates(catalog, retained_ids, sources, analysis="", *, finalize_daily=True):
    """Apply the locked child/Q outfit scope and keep the model's adult designs."""
    from .catalog_wardrobe import one_form
    from .outfit_policy import special, wardrobe_tier
    blocks=_source_blocks(sources)
    collective=collective_speech(catalog,blocks)
    speakers=defaultdict(list)
    for eid,rows in blocks.items():
        for pid,row in rows.items():
            label=row.get('speaker')
            if row.get('kind')=='dialogue' and label and not row.get('analysis_only'):
                source=block_voice_source(row)
                if source!=DEVICE_VOICE and eid+':'+pid not in collective:
                    ref=eid+':'+pid
                    speakers[_name_key(label)].append(ref)
    choices=defaultdict(list)
    evidence_by_person={}
    for person in catalog:
        if person.get('asset_type')=='CHARACTER':
            for label in _person_names(person):
                choices[label].append(person['asset_id'])
            evidence_by_person[person['asset_id']]=set(_evidence(person,blocks))

    speaker_refs=defaultdict(list)
    for label,refs in speakers.items():
        possible=choices[label]
        if len(possible)==1:
            speaker_refs[possible[0]].extend(refs)
        elif possible:
            for ref in refs:
                owners=[aid for aid in possible if ref in evidence_by_person[aid]]
                if len(owners)==1:
                    speaker_refs[owners[0]].append(ref)
    looks=defaultdict(list)
    for a in catalog:
        if a.get('asset_type')=='LOOK':looks[a.get('parent_asset_id')].append(a)
    omitted=set()
    audit=[]
    gaps=[]
    for person in catalog:
        if person.get('asset_type')!='CHARACTER':continue
        aid=person['asset_id'];d=definition(person)
        refs=list(dict.fromkeys(speaker_refs[aid]))
        role=d.get('role_tier')
        if wardrobe_tier(person)=='IMPORTANT' and d.get('visual_reference_required') is True and not refs:
            refs=sorted(evidence_by_person[aid])
        if not refs:continue
        explicit=stated_role(d.get('source_name') or person.get('name'),analysis)
        if explicit and aid not in retained_ids:
            role,lead=explicit
            d['role_tier']=role
            if lead:d['lead_role']=lead
            else:d.pop('lead_role',None)
        if aid not in retained_ids and role not in ('LEAD','IMPORTANT','ORDINARY'):
            role='LEAD' if d.get('lead_role') in ('male_lead','female_lead') else 'ORDINARY'
            d['role_tier']=role
            audit.append({'code':'source_role_default','asset_id':aid,'role_tier':role})
        if role not in ('LEAD','IMPORTANT','ORDINARY'):continue
        personal=looks[aid]
        if d.get('visual_reference_required') is False and not personal:
            # A dialogue label alone cannot override the model's explicit visual decision.
            # The later scene contract requires a LOOK when the character is actually shown.
            continue
        single_form=one_form(person)
        limit=1 if single_form else None
        if limit and len(personal)>limit:
            # Only child/Q visual identities use the one-outfit rule.
            kept=[a for a in personal if a['asset_id'] in retained_ids]
            remaining=[a for a in personal if a['asset_id'] not in retained_ids]
            remaining.sort(key=lambda a:(special(a), not bool(a.get('evidence'))))
            if not kept and remaining:kept.append(remaining.pop(0))
            remaining.sort(key=lambda a:not bool(a.get('evidence')))
            kept.extend(remaining[:max(0,limit-len(kept))])
            unused={a['asset_id'] for a in personal}-{a['asset_id'] for a in kept}
            omitted.update(unused)
            if unused:audit.append({'code':'unpublished_outfit_limit','person_ref':aid,'retained':[a['asset_id'] for a in kept],'unused':sorted(unused)})
            personal=kept
        tier=wardrobe_tier(person)
        is_lead=tier=='LEAD'
        required=3 if finalize_daily and is_lead and not single_form else 1
        needs_daily=required==3 or (tier=='IMPORTANT' and not single_form)
        daily=[a for a in personal if not special(a)] if needs_daily else personal
        if len(daily)<required:
            gaps.append({'code':'MISSING_LOOK','asset_id':aid,'episode_ids':sorted({ref.split(':')[0] for ref in refs}),
                         'source_evidence_ids':refs,'message':f'{aid} 缺少归属本人的固定造型，已交付 {len(daily)} 套，需要 {required} 套'+('日常装。' if needs_daily else '。')})
        elif tier=='IMPORTANT' and d.get('visual_reference_required') is True and not single_form:
            # Check only actual in-scope dialogue evidence, excluding explicit
            # off-camera speech. Do not infer garment appearance locally.
            visible_refs=[ref for ref in refs if block_voice_source(blocks[ref.split(':',1)[0]][ref.split(':',1)[1]])!=OFF_CAMERA_PERSON]
            def covers(look,eid):
                usage=definition(look).get('usage_rules') or {}
                scope=usage.get('episode_ids') if isinstance(usage,dict) else None
                # A routine daily LOOK with no explicit event/phase lock is
                # reusable. A mere missing episode number is not a new outfit
                # obligation. Event-only looks need their actual scope.
                if not special(look):return True
                return isinstance(scope,list) and eid in scope
            missing=[ref for ref in visible_refs if not any(covers(look,ref.split(':',1)[0]) for look in personal)]
            if missing:
                gaps.append({'code':'MISSING_LOOK','asset_id':aid,'episode_ids':sorted({ref.split(':',1)[0] for ref in missing}),
                    'source_evidence_ids':missing,
                    'message':f'{aid} 重要配角在本批有实际日常对白戏，但只有其他集的特殊LOOK；按原稿核对真实适用的日常造型，或用证据确认特殊场景。'})
    return [a for a in catalog if a['asset_id'] not in omitted],audit,gaps


def spoken_name(name):
    """Voice delivery can vary without introducing a second character identity."""
    return re.sub(r'\s*[（(](?:内心|画外音?|心声|O\.?S\.?|V\.?O\.?)[）)]\s*$','',name,flags=re.I).strip()

_SOURCE_ROLES = {
    '男主':('LEAD','male_lead'), '男主角':('LEAD','male_lead'),
    '女主':('LEAD','female_lead'), '女主角':('LEAD','female_lead'),
    '重要配角':('IMPORTANT',None), '普通配角':('ORDINARY',None),
}
_ROLE = '(' + '|'.join(_SOURCE_ROLES) + ')'


def stated_role(name, analysis):
    """One unambiguous declaration, in either order, confined to one line."""
    if not isinstance(analysis, str) or not name:
        return None
    who = re.escape(spoken_name(name)) + r'(?:[ \t]*(?:（[^）\r\n]+）|\([^)\r\n]+\)))?'
    colon = r'[ \t]*[：:][ \t]*'
    explicit = (r'^[ \t]*(?:' + who + colon + _ROLE + '|' + _ROLE + colon + who
                + r')(?=[ \t]*(?:[，,。；;]|\r?$))')
    roles = {_SOURCE_ROLES[first or second] for first,second in re.findall(explicit, analysis, re.M)}
    return next(iter(roles)) if len(roles) == 1 else None


def _continuing_speaker_look(history, current, person, options, names):
    """Recover only a unique visible speaker returning to the same ongoing
    exchange. A name mentioned within a line never reaches this function."""
    from .relationship_look_continuity import (_positive_time,_same_episode_order,
        _wardrobe_change,_CHANGE,_FORM,_HISTORICAL,_BREAK)
    eid,scene,rows=current
    locations=scene.get('location_refs') or []
    if len(locations)!=1 or not names.get(person):return []
    stamp=_positive_time(rows)
    anchor=scene.get('time_layer')
    shared={p['person_ref'] for p in scene['people'] if p.get('presence_type')=='visible'}
    if not shared:return []
    for before,prev,prior_rows in reversed(history):
        if (scene.get('return_to') or not _same_episode_order(before,eid) or
                prev.get('time_layer')!=anchor or locations!=prev.get('location_refs') or
                _positive_time(prior_rows)!=stamp):return []
        text='\n'.join(b.get('text') or '' for b in rows if b.get('kind') in ('scene','action'))
        others=[names[k] for k in shared if k in names]
        if _BREAK.search(text) or _HISTORICAL.search(text) or any(
                _wardrobe_change(text,names[person],others,pattern) for pattern in (_CHANGE,_FORM)):return []
        roster={p['person_ref']:p for p in prev['people'] if p.get('presence_type')=='visible'}
        shared.intersection_update(roster)
        if not shared:return []
        if person in roster:
            refs=roster[person].get('look_refs') or []
            return list(refs) if len(refs)==1 and refs[0] in options else []
        eid,scene,rows=before,prev,prior_rows
    return []


def _confirmed_turns(context, sources, catalog):
    """Index only reviewed person decisions anchored to the very same source turn."""
    from .source_evidence_refs import local_evidence_ids
    result=defaultdict(set)
    if not context:return result
    versions={s['episode_id']:s.get('locked_version') for s in sources}
    blocks=_source_blocks(sources)
    people={a['asset_id'] for a in catalog if a.get('asset_type')=='CHARACTER'}
    for group in context.get('episodes',[]):
        eid=group.get('episode_id')
        if eid not in blocks:continue
        for decision in group.get('verified_gap_results',[]):
            if (decision.get('episode_id')!=eid or decision.get('kind')!='MISSING_CHARACTER'
                    or decision.get('outcome') not in ('added','reuse') or not decision.get('scene_id')
                    or not versions.get(eid) or decision.get('source_version')!=versions[eid]):continue
            owners=people.intersection(decision.get('asset_ids') or ())
            if not owners:continue
            allowed=list(blocks[eid])
            targets=local_evidence_ids(decision.get('target_source_evidence_ids'),eid,allowed)
            refs=local_evidence_ids([x.get('source_ref') for x in decision.get('evidence',[]) if isinstance(x,dict)],eid,allowed)
            label=_name_key(decision.get('target_ref') or '')
            for pid in set(targets).intersection(refs):
                result[eid,decision['scene_id'],pid,label].update(owners)
    return result


def _turn_owner(index,blocks,primary,candidates,eid,pid,label,confirmed):
    # A homonym in the cast list does not compete with a proven speaker
    # unless the source actually assigns both that speaking role.
    if len(candidates)<2:return candidates
    if confirmed:
        return list(confirmed) if len(confirmed)==1 and confirmed.issubset(candidates) else candidates
    if not contextual_role(label):return candidates
    ref=eid+':'+pid
    scene=index.scenes.get(ref)
    key=_name_key(label)
    if scene is None or any(ref in index.evidence[a] for a in candidates):return candidates
    named=[a for a in candidates if primary.get(a)==key]
    if len(named)!=1 or any(not primary.get(a) for a in candidates):return candidates
    speaking=set()
    for aid in candidates:
        for other in index.evidence[aid]:
            if index.scenes.get(other)!=scene:continue
            row=blocks[eid].get(other.split(':',1)[1],{})
            if row.get('kind')=='dialogue' and not row.get('uncertain') and _name_key(row.get('speaker') or '')==key:
                speaking.add(aid)
    return named if speaking==set(named) else candidates


def source_speaker_bindings(relationships,sources,catalog,*,scene_scope=None,verified_context=None):
    """Freeze only exact identities for this scene, disambiguating with the speaker's own source evidence."""
    blocks=_source_blocks(sources)
    collective=collective_speech(catalog,blocks)
    index=_speaker_catalog_index(catalog,blocks)
    from .source_evidence_refs import local_evidence_ids
    looks=look_options(catalog)
    names={a['asset_id']:_person_names(a) for a in catalog if a.get('asset_type')=='CHARACTER'}
    trail=[]
    confirmed=_confirmed_turns(verified_context,sources,catalog)
    primary={a['asset_id']:_name_key(definition(a).get('source_name') or '') for a in catalog if a.get('asset_type')=='CHARACTER'}

    def mark_gap(entry, scene, eid, pid, kind, target_ref, description):
        unresolved=entry.setdefault('unresolved',[])
        if not any(hint.get('kind')==kind and hint.get('target_ref')==target_ref and pid in local_evidence_ids(
                hint.get('source_evidence_ids') or [],eid,scene['source_paragraph_ids']) for hint in unresolved):
            unresolved.append({'kind':kind,'target_ref':target_ref,'description':description,'source_evidence_ids':[pid],
                **({'target_person_ref':target_ref} if kind=='MISSING_LOOK' else {})})

    def pin_binding(scene,label,pid,asset_ids,resolution):
        # Reconcile only this exact source label/paragraph; preserve other
        # evidence on a multi-paragraph reviewed record.
        rows=scene.setdefault('catalog_review_bindings',[]);kept=[];matched=False
        desired={'source_name':label,'source_paragraph_ids':[pid],'asset_ids':asset_ids,'resolution':resolution}
        for row in rows:
            ids=row.get('source_paragraph_ids') or []
            if pid not in ids or _name_key(row.get('source_name') or '')!=_name_key(label):
                kept.append(row);continue
            if not matched and row.get('asset_ids')==asset_ids and row.get('resolution')==resolution:
                kept.append(row);matched=True
            else:
                rest=[x for x in ids if x!=pid]
                if rest:kept.append({**row,'source_paragraph_ids':rest})
        if not matched:kept.append(desired)
        scene['catalog_review_bindings']=kept

    for eid,entry in relationships['episodes'].items():
        targets=(scene_scope or {}).get(eid)
        nonpersonal_paragraphs=set()
        for scene in entry.get('scenes',()):
            rows=[blocks[eid][x] for x in scene.get('source_paragraph_ids',()) if x in blocks.get(eid,{})]
            trail.append((eid,scene,rows))
            if targets is not None and scene.get('scene_id') not in targets:
                continue
            present={row['person_ref']:row for row in scene.get('people',()) if row.get('presence_type')!='mentioned'}
            for pid in scene.get('source_paragraph_ids',()):
                unit=blocks.get(eid,{}).get(pid,{})
                label=unit.get('speaker')
                if unit.get('kind')!='dialogue' or not label or unit.get('uncertain'):continue
                voice_source=block_voice_source(unit)
                if voice_source==DEVICE_VOICE:
                    nonpersonal_paragraphs.add(pid)
                    continue
                if eid+':'+pid in collective:
                    nonpersonal_paragraphs.add(pid)
                    pin_binding(scene,label,pid,[],'collective_voice')
                    continue
                voice_only=voice_source==OFF_CAMERA_PERSON
                candidates=_scoped_speaker_options(index,label,eid,pid,on_camera=not voice_only)
                owners=candidates if len(candidates)==1 else [aid for aid in candidates if aid in present]
                if len(owners)>1:
                    owners=_turn_owner(index,blocks,primary,owners,eid,pid,label,
                        confirmed.get((eid,scene.get('scene_id'),pid,_name_key(label))))
                if len(owners)!=1:
                    mark_gap(entry,scene,eid,pid,'MISSING_CHARACTER',label,
                             f'{eid} {scene["scene_id"]} 的原稿说话人“{label}”缺少本场可唯一绑定的身份；请根据本场证据比对已有社会身份及画外声记录。')
                    continue
                owner=owners[0]
                if owner not in present:
                    options=looks.get(owner,[])
                    if not voice_only and len(options)>1:
                        options=_continuing_speaker_look(trail[:-1],trail[-1],owner,options,names)
                    if not voice_only and len(options)!=1:
                        mark_gap(entry,scene,eid,pid,'MISSING_LOOK',owner,
                                 f'{eid} {scene["scene_id"]} 的出镜说话人“{label}”已定位为 {owner}，请核对并选择本场适用造型。只有目录无适用造型才需要新增。')
                        continue
                    row={'person_ref':owner,'presence_type':'offscreen' if voice_only else 'visible',
                         'presence_rule':'offscreen' if voice_only else 'visible','look_refs':[] if voice_only else options,
                         'location_refs':[] if voice_only or len(scene.get('location_refs',()))!=1 else list(scene['location_refs'])}
                    scene.setdefault('people',[]).append(row);present[owner]=row
                pin_binding(scene,label,pid,[owner],
                    'voice_only' if voice_only or present[owner].get('presence_type')=='offscreen' else 'visual_person')
        if nonpersonal_paragraphs and entry.get('unresolved'):
            # An earlier relationship response may have created a personal gap for nonpersonal speech.
            # Keep mixed or unresolved evidence so that real cast omissions still surface.
            prefix=eid+':'
            entry['unresolved']=[hint for hint in entry['unresolved']
                if not (hint.get('kind')=='MISSING_CHARACTER' and hint.get('source_evidence_ids')
                        and all(isinstance(ref,str) and (ref in nonpersonal_paragraphs or
                                (ref.startswith(prefix) and ref[len(prefix):] in nonpersonal_paragraphs))
                                for ref in hint['source_evidence_ids']))]
