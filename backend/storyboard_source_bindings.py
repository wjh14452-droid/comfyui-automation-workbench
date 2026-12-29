"""Check the links between the issued visual and speech identifiers."""

import re


MARKER = 'ISSUED_SHOT_ACTORS_V1'

def enabled(request):
    return request.get('require_visible_evidence') is True or MARKER in request.get('system', '')


VISIBLE_EVIDENCE_RULE = (
    'Check the cast of every shot against its source and framing. Describe each selected identity in '
    'director_plan with the part, action, reaction or position actually in frame. Scene cast, dialogue '
    'mentions, off-camera voices and end states do not establish visibility. Recheck each shot after a split. '
    'When only a hand or forearm appears, keep the issued person reference for identity and clothing, '
    'and frame a close-up of only that hand or forearm. For an unnamed member of an issued group, specify '
    'one member and the visible body part without staging the rest of the group. '
)
INSTRUCTION = (
    '\n' + MARKER + ': Each shot has its own visible_characters list. First identify the people the camera actually shows, '
    'including silent actions, foreground passers-by and reactions. The scene cast is a candidate list, not the shot cast. '
    'In director_plan name each known on-camera actor by its exact issued BIND_ identifier, never only by a name or pronoun. '
    'For every bare BIND_ used in director_plan, select the same identifier in visible_characters of that shot. Omit unrelated off-camera people from director_plan altogether. When an off-camera person is necessary to describe a gaze target or a source-supported voice, use OFFSCREEN(BIND_id) with the exact issued binding, never a bare BIND_ followed by words such as “不入画” or “off camera”; do not add that person to visible_characters. In the following grammar example the names are placeholders, not valid identifiers: BIND_listener looks toward OFFSCREEN(BIND_speaker), whose dialogue continues off screen; visible_characters lists only BIND_listener and that dialogue uses off_screen. In actual output substitute only issued identifiers. If the speaker is actually visible, include the speaker in visible_characters and use source for ordinary spoken dialogue. Do not use the marker for a visible hand, foreground body, reflection or any other actually visible part. The marker identifies an off-camera relationship, never authorizes speech or a new action. Use unbound '
    'descriptions for eligible temporary background people only. A person who is mentioned, who is behind the camera, '
    'or whose sound continues over a reaction/empty shot is not a visible actor. Let the structured dialogue/turn_ref '
    'carry that identity and select off_screen for ordinary speech over a reaction/empty shot. Keep clothing actions '
    'and states from the source. For each shot, use its source paragraphs to select that person’s issued scene-specific look_refs. '
    'When wardrobe is a source-supported scene detail outside the asset catalog, keep the issued reference for the actor’s identity and direct the visible clothing from that scene detail. '
    'Report a scene-reference conflict when there is an incompatible identity, age or in-catalog outfit binding. Where a scene explicitly continues another, keep the prior LOOK '
    'until an actual change is established by the source. Resolve each BIND_ to its issued person_ref before deciding presence: '
    'two LOOK bindings for the same person do not create two people. Never put one binding on camera and another binding '
    'of that same person in OFFSCREEN in the same shot. A portrait or reflection must be described as its source-supported '
    'physical content, not invented as an additional live speaking person. Looking toward someone does not establish that the camera shows them: if the target is not shown, write OFFSCREEN with its issued binding; if the image includes their back, shoulder or silhouette, list that binding in visible_characters. Do not infer visibility from a gaze target alone or add a visible person merely to satisfy the list. The dialogue turn fixes the actual speaker and '
    'supported recipient; neither the foreground face nor a gaze target inherits another person\'s speech. '
    + VISIBLE_EVIDENCE_RULE +
    'Follow the current response schema once; repair requests use their specified repair envelope.'
)
BINDING = re.compile(r'(?<![A-Za-z0-9_])BIND_[A-Za-z0-9_]+')
OFFSCREEN = re.compile(r'OFFSCREEN\(([A-Za-z0-9_]+)\)')
EXPLICIT_OFFSCREEN = re.compile(r'(?<![A-Za-z0-9_])(BIND_[A-Za-z0-9_]+)(?=[）)]?(?:在画外|不入画|不在此镜画面|在[^，。；,;\n]{1,8}[，,]不入画))')
PREVIOUS_SHOT_CONTEXT = re.compile(r'(?<=刚从)(BIND_[A-Za-z0-9_]+)(?=身边(?:侧开|走开|离开|退开))')

_POSITIONED_BINDING = r'BIND_[A-Za-z0-9_]+在[^，。、；！？;,:：()（）\r\n]{1,12}'
_COLLECTIVE_OFFSCREEN = re.compile(
    r'(?:^|(?<=[，,；;。]))(?P<positions>'+_POSITIONED_BINDING
    +r'(?:、'+_POSITIONED_BINDING+r')+)[，,](?:均|都)(?:不入画|在(?:此|本)(?:近景|镜头|镜)画外)'
    r'(?=$|[，,；;。])'
)
_OFFSCREEN_GAZE_POSSESSOR = re.compile(
    r'(?:望向|看向|注视)(?:画面)?(?:左侧|右侧|前方|后方)?(BIND_[A-Za-z0-9_]+)(?=手中(?:的)?)'
)
_VISIBLE_ANONYMOUS_GROUP = re.compile(
    r'(^|[，；。:：])(\s*)匿名群体(?=(?:中(?:的)?|内(?:的)?)[^。；，！？]{1,22}'
    r'(?:在画面|位于画面|停下|俯身|放下|捂耳|抬头|瞪大|坐在))'
)


def binding_mentions(text):
    text = str(text or '')
    return set(BINDING.findall(OFFSCREEN.sub('', text))), set(OFFSCREEN.findall(text))

def normalize_explicit_offscreen(obj, request):
    """Normalize explicit off-camera references and immediate prior-shot context."""
    if not enabled(request):
        return []
    issued = {row.get('binding_ref') for row in request.get('payload', {}).get('visual_binding_directory', [])}
    changes = []
    previous_visible, previous_place = set(), None
    for si, item in enumerate(obj.get('segments', [])):
        for hi, shot in enumerate(item.get('segment', item).get('shots', [])):
            text = shot.get('director_plan')
            visible = {row.get('binding_ref') for row in shot.get('visible_characters', [])}
            place=shot.get('scene_ref')
            carried = previous_visible if place and place==previous_place else set()
            previous_visible, previous_place = visible, place
            if not isinstance(text, str):
                continue
            explicit = {m.start(1) for m in EXPLICIT_OFFSCREEN.finditer(text)}
            for clause in _COLLECTIVE_OFFSCREEN.finditer(text):
                if any(word in clause.group('positions') for word in ('画面','入画','出镜')):
                    continue
                explicit.update(clause.start('positions')+m.start()
                                for m in BINDING.finditer(clause.group('positions')))
            prior = {m.start(1) for m in PREVIOUS_SHOT_CONTEXT.finditer(text) if m.group(1) in carried}
            gaze = {m.start(1) for m in _OFFSCREEN_GAZE_POSSESSOR.finditer(text)}
            wrapped = set(OFFSCREEN.findall(text))
            mentions = {}
            for match in BINDING.finditer(text):
                mentions.setdefault(match.group(),set()).add(match.start())
            eligible = {ref for ref,positions in mentions.items()
                        if ref in issued and ref not in visible and ref not in wrapped and (
                            (len(positions)==1 and positions <= explicit|prior)
                            or (positions & explicit and positions <= explicit|gaze))}
            if eligible:
                shot['director_plan'] = BINDING.sub(
                    lambda m:'OFFSCREEN('+m.group()+')' if m.group() in eligible else m.group(),text)
                changes.extend({'segment_index':si,'shot_index':hi,'binding_ref':ref,
                                'reason':'explicit_offscreen_notation' if mentions[ref]&explicit else 'previous_shot_context'}
                               for ref in sorted(eligible))
    return changes


def normalize_visible_anonymous_group(obj, request):
    """Name a visibly staged group using the unique group binding already selected."""
    if not enabled(request):
        return []
    directory=request.get('payload',{}).get('visual_binding_directory',[])
    groups={row['binding_ref'] for row in directory
            if row.get('binding_ref') and '匿名群体' in str(row.get('name') or '')}
    changes=[]
    for si,item in enumerate(obj.get('segments',[])):
        for hi,shot in enumerate(item.get('segment',item).get('shots',[])):
            refs=groups & {row.get('binding_ref') for row in shot.get('visible_characters',[])}
            text=shot.get('director_plan')
            if len(refs)!=1 or not isinstance(text,str) or text.count('匿名群体')!=1:
                continue
            ref,=refs
            match=_VISIBLE_ANONYMOUS_GROUP.search(text)
            if ref in text or not match:
                continue
            clause=re.split(r'[。；，！？]',text[match.end():],maxsplit=1)[0]
            if any(word in clause for word in ('画外','不在','不出现','不入画','未入画','不出镜')):
                continue
            shot['director_plan']=_VISIBLE_ANONYMOUS_GROUP.sub(
                lambda match:match[1]+match[2]+ref,text,count=1)
            changes.append({'segment_index':si,'shot_index':hi,'binding_ref':ref})
    return changes


WARDROBE_INSTRUCTION = (
    '连续场次包括明示承接上一集、且剧情与动作直接延续的场次。确认稿确立同一人物未换装时，'
    '必须沿用上一场的LOOK，即使进入新房间或新一集；特定服装不能仅因跨集替换为阶段日常服。'
    '确需目录内独立造型且原稿所需编号缺失时，报告MISSING_LOOK并给原文依据。场次的其他确切衣着记录原文细节。'
    '明确承接线索是上一场来源，不替代本场原文；如果在本场后续明确换装，保持换装前和换装后的造型区别。'
)


def visible_evidence_issues(obj, *, previous=None, segment_indexes=None):
    """Require an on-camera direction for each selected person in every affected shot."""
    previous_shots = {
        row.get('segment_id') or index: row.get('segment', row).get('shots', [])
        for index, row in enumerate((previous or {}).get('segments', []))
    }
    errors = []
    for index, row in enumerate(obj.get('segments', [])):
        if segment_indexes is not None and index not in segment_indexes:
            continue
        shots = row.get('segment', row).get('shots', [])
        old = previous_shots.get(row.get('segment_id') or index)
        for shot_index, shot in enumerate(shots):
            if old is not None and len(old) == len(shots) and old[shot_index] == shot:
                continue
            visible = {v['binding_ref'] for v in shot.get('visible_characters', [])}
            on_camera, _ = binding_mentions(shot.get('director_plan', ''))
            missing = sorted(visible - on_camera)
            if missing:
                errors.append({'code':'VISIBLE_BINDING_WITHOUT_SHOT_EVIDENCE', 'segment_index':index,
                               'shot_index':shot_index, 'binding_refs':missing,
                               'detail': f'第{index+1}段第{shot_index+1}镜的出镜人物缺少本镜画面依据：'
                                         +'、'.join(missing)+'。核对原文和构图后补明实际可见部位或移除出镜绑定。'})
    return errors


def issues(obj, request):
    """Collect structural identity mismatches; never infer visibility from prose."""
    if not enabled(request):
        return []
    payload = request['payload']
    actors = {row['binding_ref']: row['person_ref'] for row in payload.get('visual_binding_directory', [])
              if row.get('binding_ref') and row.get('person_ref')}
    from .shot_identity import people
    issued_people = people(payload)
    turns = {row['turn_ref']: row for row in payload.get('required_dialogue', [])}
    result = []
    for si, item in enumerate(obj['segments']):
        for hi, shot in enumerate(item.get('segment', item).get('shots', [])):
            visible = {row['binding_ref'] for row in shot.get('visible_characters', [])}
            cited, offscreen = binding_mentions(shot.get('director_plan', ''))
            def add(code, detail, **extra):
                result.append({'code':code,'segment_index':si,'shot_index':hi,'detail':detail,**extra})
            prefix = f'第{si+1}段第{hi+1}镜'
            unknown = offscreen - set(actors) - issued_people
            if unknown:
                add('UNKNOWN_OFFSCREEN_BINDING', prefix+'画外人物身份未发行：'+'、'.join(sorted(unknown)))
            visible_people = {actors[ref] for ref in visible if ref in actors}
            offscreen_people = {actors.get(ref, ref) for ref in offscreen}
            if offscreen_people & visible_people:
                add('CONFLICTING_SHOT_PRESENCE', prefix+'同一人物同时标记出镜和画外：'+'、'.join(sorted(offscreen_people & visible_people)))
            if cited - visible:
                add('MISSING_VISIBLE_BINDING', prefix+'导演计划的出镜绑定未列入本镜：'+'、'.join(sorted(cited-visible))+'。',
                    binding_refs=sorted(cited-visible), visible_binding_refs=sorted(visible))
            visible_people = {actors[ref] for ref in visible if ref in actors}
            for line in shot.get('dialogue', []):
                turn = turns.get(line.get('turn_ref'), {})
                speaker = turn.get('speaker_ref')
                if (line.get('delivery') == 'source' and turn.get('voice_mode') == 'spoken'
                        and speaker in set(actors.values()) and not turn.get('ambiguous_visual') and speaker not in visible_people):
                    add('MISSING_SPEAKER_BINDING', prefix+f'对白出镜人物未绑定：{speaker}。反应镜头或空镜应保留同一对白并标记画外。',turn_ref=line.get('turn_ref'))
    if request.get('require_visible_evidence'):
        result.extend(visible_evidence_issues(obj, segment_indexes=request.get('visible_evidence_segments')))
    return result


def check(obj, request):
    errors = issues(obj, request)
    if errors:
        raise ValueError(errors[0]['detail'])


def evidence_assets(project, payload):
    people = {row.get('speaker_ref') for row in payload.get('required_dialogue', [])}
    people.update(row.get('speaker_ref') for row in payload.get('speaker_roster', []))
    people.discard(None)
    return {asset['asset_id']: asset for asset in project.get('assets', [])
            if asset.get('asset_id') and
            (asset.get('asset_type') == 'CHARACTER' and asset['asset_id'] in people
             or asset.get('asset_type') in ('LOOK', 'VOICE') and asset.get('parent_asset_id') in people)}


def evidence_matches(ref, speaker, catalog):
    asset = catalog.get(ref, {})
    return bool(speaker) and (
        asset.get('asset_type') == 'CHARACTER' and ref == speaker
        or asset.get('asset_type') in ('LOOK', 'VOICE') and asset.get('parent_asset_id') == speaker
    )


def normalize_voice_evidence(obj, request):
    """Drop unsupported optional vocal traits, preserving each word and its owner."""
    if not enabled(request):
        return
    payload = request['payload']
    turns = {t['turn_ref']: t for t in payload.get('required_dialogue', [])}
    catalog = request.get('voice_evidence_assets', {})
    voices = {}
    issued = {u.get('paragraph_id') for u in payload.get('source_units', []) if not u.get('analysis_only')}
    for item in obj['segments']:
        for shot in item.get('segment', item).get('shots', []):
            paragraphs = set(shot.get('source_paragraph_ids', [])) & issued
            for line in shot.get('dialogue', []):
                if 'voice_evidence_ref' not in line:
                    continue
                turn = turns.get(line.get('turn_ref'), {})
                speaker = line.get('speaker_choice') if turn.get('ambiguous_visual') else None
                ref = line['voice_evidence_ref']
                owner = speaker or turn.get('speaker_ref')
                if (owner and request.get('storyboard_ordered_speech') and not request.get('patch_contract')
                        and line.get('delivery') != 'visual_only' and not turn.get('ambiguous_visual')
                        and not turn.get('ambiguous_visual_mixed')):
                    voices.setdefault((line['turn_ref'], owner), []).append(line)
                if (ref and (ref in paragraphs or ref == turn.get('source_paragraph_id')
                             or evidence_matches(ref, speaker or turn.get('speaker_ref'), catalog))):
                    continue
                line.update(voice_evidence_ref='', voice_stage='unknown', voice_gender='unknown')
    # A cut changes visibility, never the source voice. Only portable evidence
    # for the original turn or that identity can be reused in another shot.
    for (ref, owner), parts in voices.items():
        if len(parts) < 2:
            continue
        source = turns[ref].get('source_paragraph_id')
        supported = [p for p in parts if p.get('voice_evidence_ref') and (
            p['voice_evidence_ref'] == source or evidence_matches(p['voice_evidence_ref'], owner, catalog))]
        if not supported:
            continue
        from .speaker_voice_gender import _owner_gender
        gender = _owner_gender(catalog.get(owner))
        def rank(p):
            evidence = p['voice_evidence_ref']
            return (bool(gender and p.get('voice_gender') == gender),
                    sum(p.get(k) not in (None,'unknown') for k in ('voice_stage','voice_gender')),
                    evidence == source, evidence == owner)
        best = max(supported, key=rank)
        traits = {k:best[k] for k in ('voice_evidence_ref','voice_gender','voice_stage') if k in best}
        if not all(k in traits for k in ('voice_gender','voice_stage')):
            continue
        if gender and any(p['voice_evidence_ref']==owner for p in supported):
            traits['voice_gender'] = gender
        for part in parts:
            part.update(traits)
