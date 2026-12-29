"""Compile shot identity notation from frozen cast and turns, never from prose."""
import json
import re
from .storyboard_source_bindings import VISIBLE_EVIDENCE_RULE
from .dialogue_binding import turn_owner
from .shot_role_contract import (ROLE_RULE, EXTRA_RULE, SERVICE_ROLE, linked_voice, speaking_role,
                                 group_subjects, counted_group, unissued_role, silent_extra)

POLICY = 'identity_from_shot_facts'
PERSON = re.compile(r'PERSON\(([A-Za-z0-9_]+)\)')
_REPEATED_PERSON = re.compile(r'(PERSON\([A-Za-z0-9_]+\))(?:\s*\1)+')
_VISIBLE_PAIR = re.compile(
    r'(?:两人|二人|两个人)(?P<body>肩部|肩膀|背影|后背)(?=留在画面|位于画面|出现在画面|入画|仍可见)')
# A detail shot can retain a visible part of the preceding pair. Clothing,
# hand-held objects and a reference to the couple alone do not show either body.
_FRAMED_PAIR = re.compile(
    r'(?P<frame>(?:^|[，。；、\n])(?:画面|构图|镜头)(?:上缘|边缘|下缘|上方|下方|内|中)?'
    r'(?:仍然|仍|还|只)?(?:保留|可见|带到|拍到)(?:了)?)'
    r'(?:两人|二人)?(?P<action>相拥|相依|并肩站立)的?(?P<body>身体|肩背|上身|背影)'
    r'(?=(?:的?一部分|局部)?[，。；、\n]|$)')
_SOURCE_PAIR_ACTION = re.compile(r'(?:两人|二人|两个人)(?:刚|正|同时|一起|并肩)*[^，。；\n]{0,8}(?:牵着手|牵手|并肩|对视)')
_COUNTED_ROLE = re.compile(r'^(?:(?:这|那|共)?[一二两三四五六七八九十百几\d]+\s*(?:名|位|个))(?P<role>[\u4e00-\u9fff]{2,12})$')
_COLLECTIVE_COUNTS = {'二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '2': 2, '3': 3, '4': 4, '5': 5}
_COUNT_PREFIX = r'(?P<count>[二两三四五2-5])\s*[名位个]'
_NUMBERED_ROLE = re.compile(r'^(?P<role>[\u4e00-\u9fff]{2,12})(?P<suffix>[甲乙丙丁戊A-E])$')
# A role modifying a place in the source is not a cast instruction.
_ROLE_PLACE_SUFFIX = re.compile(r'(?:专用)?(?:通道|休息室|更衣室|值班室|储物间|休息区|宿舍|办公室|席位|入口|出口|房间|房|宿舍楼)')
_CROWD_PREFIX = re.compile(r'^(?:在场|现场|围观|旁观|全村|全体|众)')
_CROWD_NOTE = re.compile(r'[（(](?:匿名群体|群像|群体|群演)[)）]$')
_SINGLE_CROWD_MEMBER = re.compile(r'(?:一|某|这|那)\s*(?:名|位|个)\s*$|(?:为首的|年长的?|年轻的?)\s*$')
_COLLECTIVE_REACTION = re.compile(r'全场|所有人|众人|大家|人群|围观者|宾客|观众|全村人')
_PROTECTED = re.compile(r'PERSON\([A-Za-z0-9_]+\)|OFFSCREEN\([A-Za-z0-9_]+\)|BIND_[A-Za-z0-9_]+|“[^”]*”|「[^」]*」|"[^"\n]*"')
_ALIAS_SEPARATORS = re.compile(r'[、；;|]+|(?<=[\u4e00-\u9fff])[，,](?=[\u4e00-\u9fff])')
_ANNOTATED_ACTOR = re.compile(_PROTECTED.pattern + r'|[（(](?P<actor>CHR_?[A-Za-z0-9_]+)[）)]')
_OFF_CAMERA_PREFIX = re.compile(r'(?:画外|镜头外|屏外)的?$')
_MENTION_BEFORE = re.compile(
    r'(?:拨通|拨打|打给|致电|联系|提到|提起|谈到|谈及|说起|问起)(?:了)?'
    r'[^，。；！？：、,.;!?:\n]{0,14}$|'
    r'\b(?:call(?:ed|s)?|contact(?:ed|s)?|phone(?:d|s)?|mention(?:ed|s)?|ask(?:ed|s)? about)\s+'
    r'(?:[a-z]+[ -]+){0,5}$', re.I)
_MENTION_AFTER = re.compile(
    r'^\s*(?:(?:的(?:电话|号码|联系方式))\s*)?(?:$|[，。；！？：,.;!?:])')
_CALL_TO = re.compile(r'给[^，。；！？：、,.;!?:\n]{0,14}$')
_CALL_AFTER = re.compile(r'^\s*(?:打|拨)(?:了|个|一通)?电话(?:$|[，。；！？：,.;!?:])')
_MESSAGE_DEVICE = re.compile(r'手机|短信|来信|文字消息|屏幕(?:上|里|内)的(?:文字|消息)|\b(?:phone|text message|sms)\b',re.I)
_MESSAGE_AFTER = re.compile(r'^(?:的|发来(?:的)?|传来(?:的)?|发来(?:了)?一条)?\s*(?:回复|短信|消息|文字|reply|message|text\b)',re.I)
_SCREEN_CONTEXT = re.compile(
    r'屏幕|屏显|界面|手机|微信|短信|通讯录|群聊|聊天记录|'
    r'\b(?:screen|phone|contact list|chat|address book|inbox)\b', re.I)
_SCREEN_LABEL = re.compile(
    r'(?:联系人(?:列表|姓名|名称)?|姓名|名字|昵称|署名|发送者|发件人|收件人|发言人|群成员|文字|字样)'
    r'\s*(?:显示|列出|写着|标着|是|为)?\s*[：:]?\s*$|(?:写着|印着|标着)\s*[：:]?\s*$|'
    r'\b(?:contact name|sender|recipient|text label|chat header)\s*(?:shows?|reads?|[:=])\s*$', re.I)
_CONTACT_ACTION = re.compile(
    r'(?:点开|点进|打开|点击|选中|找到|搜索|查看|完成|显示|列出|拉黑|屏蔽|删除)\s*$|'
    r'\b(?:opens?|shows?|selects?|taps?|blocks?|deletes?)\s*$', re.I)
_CONTACT_FIELD = re.compile(
    r'^\s*(?:的\s*)?(?:微信(?:条目|账号|联系人)?|条目|联系人|账号|聊天记录|'
    r'姓名|名字|昵称|署名)|^\s*的\s*(?:拉黑(?:删除)?|删除)|'
    r"^\s*(?:['’]s\s+)?(?:contact(?:\s+entry)?|name|chat(?:\s+entry)?)\b", re.I)
_CONTACT_REMOVE = re.compile(r'(?:拉黑|屏蔽|删除)\s*$|\b(?:blocks?|deletes?)\s*$', re.I)
_NAME_LIST_JOIN = re.compile(r'[\s“”「」"]*(?:、|和|与|及|\band\b)[\s“”「」"]*', re.I)
_NAME_END = re.compile(r'^\s*(?:$|[，。；！？：、,.;!?:])')
_MENTION_TOPIC = re.compile(
    r'(?:提到|提及|提起|谈到|谈及|说到|说起|问起|讲到|聊起)(?:了)?\s*'
    r'|\b(?:mentions?|talks? about|asks? about)\s*', re.I)
_IDENTITY_TOKEN = re.compile(r'(?:PERSON|OFFSCREEN)\(([A-Za-z0-9_]+)\)|BIND_[A-Za-z0-9_]+')
_NOT_IN_FRAME = re.compile(r'^(?:不在(?:本镜)?画面(?:中|内)?|不出镜|不入画|不入镜|未入画|未入镜|未出镜|没有入镜|stays off[- ]screen)')
_SPEECH_SUMMARY = re.compile(
    r'(?:说明|提醒|警告|解释|回应|告诉|回答|讲到|提到|说起|承诺|表示|指出|说|问|提及)|'
    r'\b(?:says?|explains?|reminds?|mentions?|replies?|asks?|tells?)\b',re.I)
CAST_ALIGNMENT_RULE = (
    ROLE_RULE + ' ' +
    'Use PERSON(person_ref) for the issued identities in director_plan. The shot reference list supplies the look only for someone actually in frame. '
    'Use the crowd identity for a collective reaction. Select a separate member only for an individual visible beat. '
    'When a common role title has multiple issued identities here, choose from this shot’s scene scope and its source action or locked line. '
    'Keep screen text, contact names and names mentioned in dialogue as literal text. '
    'An off-camera gaze target, prior-shot actor, or person only named in text does not enter the visible list. '
)
SOURCE_VISUAL_GROUP_RULE = (
    '\nsource_visual_groups_by_scene lists original action evidence for visible groups. '
    'Keep each group’s own role and action, using its issued group binding if available. '
    'Otherwise describe the temporary group as background people in plain prose. '
    'Do not reuse a different group image or give these background people a voice.'
)
INSTRUCTION = (
    '\nISSUED_SHOT_ACTORS_V1: visible_characters is the sole shot visibility and look selection. '
    'Choose the framing first. Select the scene-locked binding for each issued actor the viewer can actually see, including a silent person in the background, a visible back, hand or reflection. A person present at the location but outside this framing stays off camera. '
    'In director_plan identify action owners and targets with PERSON(person_ref), using issued identities, '
    'not look IDs, BIND IDs or manually authored OFFSCREEN markers. The caller maps each identity to '
    'this shot’s selected look when visible, otherwise to an off-camera identity without a clothing choice. '
    'Write PERSON(person_ref) by itself instead of a name followed by an ID in parentheses. '
    'For shared labels such as doctor, use the person_ref from the locked scene matched by the shot source paragraphs. '
    'When more than one person can match there, use the exact identity supported by the original action or speech. '
    'For an issued crowd, use one crowd identity for the visible collective reaction. Include separately issued members only when the framing distinctly shows their own actions or their locked speaking beat. Do not copy all people in a scene into each shot. '
    'For a repeated role, use this exact scene and shot to select the issued identity, including the source addressee when established. Do not add a second person based on a generic title. A shared role name does not assign a voice. '
    'An absent guard, doctor, assistant or other generic recipient addressed by a locked line is only an off-camera action target; leave the role as plain prose instead of selecting a member, image or voice. '
    'For an actual unspecified individual speaker in a group, use the scene-specific independent speaker already resolved by the source ledger; never select a random group member. '
    'Use the same issued crowd identity for an off-camera group target if it is needed for a gaze or action direction. '
    'Keep the existing voice reference for an unidentified speaker within the group. '
    'Stage each interaction in order: who acts on whom, where each starts and where they end. When the next action affects a different person, identify that person explicitly. If the actions and natural speech need more room, carry the next beat into the next shot or segment. Leave dialogue and delivery to their assigned fields. '
    'Use PERSON only for an actual participant in the shot, including a supported off-camera participant. '
    'Leave a source-supported person who is merely mentioned or dialed, with no appearance or speech in the shot, as plain language. '
    'Keep names shown as contact, chat or message text in literal wording, even if that person also appears elsewhere in the shot. '
    'An issued actor’s visible face, body part or reflection needs the actual person’s binding, including when shown on a device. '
    'Keep the locked dialogue and the in-world message; do not add a cast member, image or voice. '
    'Use an issued PERSON for an actual actor, including a uniquely selected on-camera actor with a shared label. '
    'A gaze target is not automatically visible. ' + ROLE_RULE + ' ' +
    'Preserve eligible unbound background people as source descriptions. '
    'For unambiguous spoken turns use delivery=source; the caller derives source/off_screen from this shot’s cast '
    'and the frozen speaker. Explicit internal/voice_over/off_screen source categories remain unchanged. '
    'Only source-marked ambiguous_os or ambiguous_visual turns require a model presentation decision. '
    'The turn owns speaker and voice identity; a visible listener never inherits its speech. '
    + VISIBLE_EVIDENCE_RULE +
    'Follow the current response schema once; repair requests use their specified repair envelope.'
)


def people(payload):
    result = {b.get('person_ref') for b in payload.get('visual_binding_directory', [])}
    result.update(p.get('person_ref') for p in payload.get('person_roster', []))
    result.update(t.get('speaker_ref') for t in payload.get('required_dialogue', []))
    return result - {None, ''}


def _crowd_refs(payload):
    from .missing_look import definition
    return {row['asset_id'] for row in payload.get('asset_roster', [])
            if row.get('asset_type') == 'CHARACTER' and definition(row).get('crowd_reference') is True}


def source_visual_groups(payload):
    from .storyboard_scene_scope import scenes

    actions = {row['paragraph_id']: row.get('text') or ''
               for row in payload.get('source_units', []) if row.get('kind') == 'action'}
    result = {}
    _, scopes, _ = _scene_alias_scopes(payload)
    labels = {r['person_ref']: set(roster_labels(r)) for r in payload.get('person_roster', ()) if r.get('person_ref')}
    crowds = _crowd_refs(payload)
    aliases = set().union(*labels.values())
    for scene in scenes(payload):
        groups = []
        scope = scopes.get(scene['scene_id'])
        for pid in scene.get('source_paragraph_ids', ()):
            for role, count in group_subjects(actions.get(pid, '')):
                if counted_group(role, count) or (role in aliases and unissued_role(role, labels, scope, crowds)):
                    groups.append({'source_paragraph_id':pid, 'role':role, 'count':count or '未指定'})
        if groups:
            result[scene['scene_id']] = groups
    return result


def roster_labels(row):
    """Read catalogue aliases in the same form for projection and save checks."""
    name = row.get('name')
    if isinstance(name, str) and name.strip():
        yield name.strip()
    aliases = row.get('names_and_aliases') or ()
    if isinstance(aliases, str):
        aliases = (aliases,)
    for value in aliases:
        if isinstance(value, str):
            yield from (label.strip() for label in _ALIAS_SEPARATORS.split(value) if label.strip())


def _annotated_people(text, owners, labels, scope, tagged):
    """Canonicalize label (CHR…) only when both agree with the issued scene."""
    output = []
    cursor = 0
    for match in _ANNOTATED_ACTOR.finditer(text):
        ref = match['actor']
        if not ref:
            marker=PERSON.fullmatch(match.group())
            prefix=text[cursor:match.start()]
            if marker:
                # A trailing parenthetical title and the inverse spelling
                # share the same exact identity and scene checks.
                note = re.match(r'\s*[（(]\s*([^()（）\n]+?)\s*[）)]', text[match.end():])
                if note and note[1] in owners:
                    name=note[1]
                    if marker[1] not in owners[name] or (scope is not None and marker[1] not in scope):
                        raise ValueError('导演描述人物名称与所写编号不一致：'+marker[1])
                    tagged.add((name,marker[1]))
                    output.append(prefix+match.group())
                    cursor=match.end()+note.end()
                    continue
                # Label (PERSON(id)) is a single identification. Check the
                # longest exact alias before stripping its outer parentheses.
                if (prefix.endswith(('（','(')) and
                        text[match.end():match.end()+1] in ('）',')')):
                    preceding=prefix[:-1].rstrip()
                    name=max((s for s in owners if preceding.endswith(s)),key=len,default='')
                    if name and marker[1] in owners[name] and (scope is None or marker[1] in scope):
                        tagged.add((name,marker[1]))
                        output.append(preceding[:-len(name)]+match.group())
                        cursor=match.end()+1
                        continue
                    if name and len(owners[name])>1:
                        raise ValueError('导演描述人物名称与所写编号不一致：'+marker[1])
                suffix=max((label for label in labels.get(marker[1],()) if prefix.endswith(label)),
                           key=len,default='')
                if suffix:
                    output.append(prefix[:-len(suffix)]+match.group())
                    cursor=match.end()
                    continue
            output.append(text[cursor:match.end()])
            cursor = match.end()
            continue
        if ref not in labels or (scope is not None and ref not in scope):
            raise ValueError('导演描述人物编号不在已发行场次名单：'+ref)
        preceding = text[cursor:match.start()].rstrip()
        matches = {label:set(refs) for label, refs in owners.items() if preceding.endswith(label)}
        qualified = re.search(r'[\u4e00-\u9fff]{2,16}$', preceding)
        if qualified:
            token = qualified[0]
            for index in range(len(token)-1):
                suffix = token[index:]
                matched = {person for person, names in labels.items() if any(label.endswith(suffix) for label in names)}
                if matched:
                    matches.setdefault(suffix,set()).update(matched)
                    break
        exact = max(matches, key=len, default='')
        if not exact or ref not in matches[exact]:
            raise ValueError('导演描述人物名称与所写编号不一致：'+ref)
        tagged.add((exact,ref))
        output.append(preceding[:-len(exact)]+'PERSON('+ref+')')
        cursor = match.end()
    return ''.join(output)+text[cursor:]


def authoring_text(text, payload):
    """Remove clothing selection from a retained plan/example, not from source."""
    from .storyboard_source_bindings import BINDING, OFFSCREEN
    directory = {b['binding_ref']: b.get('person_ref') for b in payload.get('visual_binding_directory', [])}
    def identity(ref):
        return directory.get(ref) or (ref if ref in people(payload) else None)
    def wrapped(m):
        person = identity(m.group(1))
        return 'PERSON('+person+')' if person else m.group(0)
    value = OFFSCREEN.sub(wrapped, str(text or ''))
    return BINDING.sub(lambda m: 'PERSON('+directory[m.group()]+')' if directory.get(m.group()) else m.group(), value)


def _mention_target(text, start, end):
    prefix, suffix = text[:start], text[end:]
    return bool((_MENTION_BEFORE.search(prefix) and _MENTION_AFTER.match(suffix))
                or (_CALL_TO.search(prefix) and _CALL_AFTER.match(suffix)))


_DISTANT_ADDRESS = re.compile(r'(?:冲着?|朝着?|向|对着?)\s*(?P<place>门外|窗外|屋外|走廊外|画外|镜头外|屏外)(?P<wait>待命|候命|等候|守候|守着|值守)?的?\s*$')
_COMMAND = re.compile(r'^\s*(?:发出[^，。；！？]{0,8}(?:怒吼|命令|呼喊)|低吼|怒吼|吼道|喊(?:话|道)|下令|发令|吩咐|命令|说(?:话|道))')


def _offscreen_order(text, start, end, sources, scope, occupied):
    """Keep the addressee named by both the original action and the shot off camera."""
    match=_DISTANT_ADDRESS.search(text[:start])
    if not match or not _COMMAND.match(text[end:]):return None
    name=text[start:end]
    if not any(match[0]+name in line and _COMMAND.match(line.split(match[0]+name,1)[1]) for line in sources):
        return None
    refs=set()
    for actor in PERSON.finditer(text):
        prefix=_DISTANT_ADDRESS.search(text[:actor.start()])
        if prefix and prefix.groupdict()==match.groupdict() and _COMMAND.match(text[actor.end():]):
            refs.add(actor[1])
    if len(refs)==1 and refs<=scope and refs.isdisjoint(occupied):
        return next(iter(refs))
    return None


def _gesture_target(text, start, end):
    if not re.search(r'(?:冲着?|朝着?|向|对着?)\s*$', text[:start]):
        return None
    match = re.match(r'\s*(?:做(?:了个|个)?(?P<face>鬼脸)|(?P<wave>挥)(?:了挥|了)?手|'
                     r'(?P<beckon>招)(?:了招|了)?手|(?P<salute>敬)(?:了个|个)?礼|'
                     r'(?P<nod>点)(?:了点|了)?头)', text[end:])
    return match.lastgroup if match else None


def _message_sender(text, start, end):
    return bool(_MESSAGE_DEVICE.search(text) and _MESSAGE_AFTER.match(text[end:]))


def _informational_names(text, aliases, names, bindings, source_actions, source_speech):
    """Protect only the name occurrence used as text or as a grounded mention."""
    if not (_SCREEN_CONTEXT.search(text) or _MENTION_TOPIC.search(text)):
        return text, set()
    tokens = re.compile(_IDENTITY_TOKEN.pattern + '|' + aliases.pattern)
    groups = []
    for match in tokens.finditer(text):
        if groups and _NAME_LIST_JOIN.fullmatch(text[groups[-1][-1].end():match.start()]):
            groups[-1].append(match)
        else:
            groups.append([match])
    preserved = []
    for group in groups:
        first, last = group[0].start(), group[-1].end()
        prefix = re.split(r'[。！？；.!?;\n]', text[:first])[-1].rstrip(' “「"\t')
        suffix = text[last:].lstrip(' ”」"\t')
        clause_end = re.split(r'[。！？；.!?;\n]', suffix, 1)[0]
        screen_label = _SCREEN_CONTEXT.search(prefix + ' ' + clause_end) and (
            (_SCREEN_LABEL.search(prefix) and _NAME_END.match(suffix))
            or (_CONTACT_ACTION.search(prefix) and _CONTACT_FIELD.match(suffix))
            or (_CONTACT_REMOVE.search(prefix) and _NAME_END.match(suffix)))
        topic = any(match.end() == len(prefix) for match in _MENTION_TOPIC.finditer(prefix))
        for match in group:
            token = match.group()
            reference = _IDENTITY_TOKEN.fullmatch(token)
            ref = (reference[1] or token) if reference else None
            label = names.get(bindings.get(ref, ref)) if ref else token
            if not label:
                continue
            mentioned = topic and (_NAME_END.match(suffix) or suffix.startswith('的')) and (
                any(label in line for line in source_speech)
                or any(_mention_target(action, hit.start(), hit.end()) for action in source_actions
                       for hit in re.finditer(re.escape(label), action)))
            sender = (_MESSAGE_DEVICE.search(prefix) and _MESSAGE_AFTER.match(suffix)
                      and not re.match(r'^回复(?:道|说)', suffix)
                      and any(_message_sender(action, hit.start(), hit.end()) for action in source_actions
                              for hit in re.finditer(re.escape(label), action)))
            if screen_label or mentioned or sender:
                preserved.append((match.start(), match.end(), label))
    if not preserved:
        return text, set()
    parts, starts = [], set()
    cursor = length = 0
    for start, end, label in preserved:
        parts.extend((text[cursor:start], label))
        length += start - cursor
        starts.add(length)
        length += len(label)
        cursor = end
    return ''.join(parts) + text[cursor:], starts


def _crowd_label(name):
    label = _CROWD_NOTE.sub('', name)
    return _CROWD_PREFIX.sub('', label).removesuffix('们').removesuffix('若干')


def _crowd_source(label, actions):
    exact = re.compile(re.escape(label)+r'(?![甲乙丙丁戊A-E])')
    return any(exact.search(action) or (label=='村民' and '全村人' in action) for action in actions)


_HAND_SUBJECT = re.compile(r'(?:[他她]|PERSON\([^)]+\)|BIND_[a-zA-Z0-9_]+)$')
_HAND_FORCE = re.compile(r'(?:猛然|忽然|突然|猛地|微微|暗暗)?(?:发力|用力|使力|一紧|收紧|一松|一顿|加力)')
_HAND_DIRECTION = re.compile(r'(?:移|压|垂|放|探|落|沉|滑|坠|拉|按)')


def _is_hand_motion(text, start, name):
    """Distinguish 他手下发力 and 左手下移 from the cast alias 他的手下."""
    if name != '手下' or not start:
        return False
    suffix = text[start+len(name):]
    if text[start-1] in '左右双伸抬':
        return bool(_HAND_DIRECTION.match(suffix) or _HAND_FORCE.match(suffix))
    return bool(_HAND_SUBJECT.search(text[:start]) and _HAND_FORCE.match(suffix))


def normalize_roster_names(text, payload, *, scene_scope=None, location_people=(), visible=(),
                           source_people=(), dialogue_people=(), source_actions=(), source_speech=(),
                           continuity_people=(), speaking_people=(), current_scene=None, offscreen_speakers=None):
    """Resolve only exact, uniquely issued aliases; no fuzzy/age/look guessing.

    Prose may retain an issued name despite the output instruction. Normalizing
    that alias is the same identity mapping as PERSON, never a cast selection.
    Quoted literal writing and source dialogue are outside this transformation.
    """
    owners = {}
    labels = {}
    member_parents = {}
    group_aliases = {}
    crowd_aliases = {}
    visible_crowds = {}
    numbered_roles = {}
    fixed_groups={row['character_id']:row for row in payload.get('fixed_group_visual_references',[]) if row.get('character_id')}
    groups=set(fixed_groups)
    crowds = _crowd_refs(payload)
    for row in payload.get('person_roster', []):
        ref = row.get('person_ref')
        if not ref:
            continue
        if row.get('member_key') and row.get('character_id'):
            member_parents[ref] = row['character_id']
        labels[ref] = set(roster_labels(row))
        for name in labels[ref]:
            if len(name) < 2:
                continue
            if name.casefold() in {'will','mark','rose','hope','faith','may','mom','dad','son','her','him','she','he','they'}:
                continue
            owners.setdefault(name, set()).add(ref)
            if scene_scope is not None and ref in scene_scope:
                numbered = _NUMBERED_ROLE.fullmatch(name)
                if numbered:
                    numbered_roles.setdefault(numbered['role'], {}).setdefault(numbered['suffix'], set()).add(ref)
            if scene_scope is not None and ref in scene_scope and ref in groups:
                counted=_COUNTED_ROLE.fullmatch(name)
                if counted:
                    group_aliases.setdefault(counted['role'],set()).add(ref)
            if scene_scope is not None and ref in scene_scope and ref in crowds:
                plural = re.fullmatch(r'([\u4e00-\u9fff]{2,10}?)(?:们|若干)', name)
                if plural:
                    crowd_aliases.setdefault(plural[1],set()).add(ref)
                    crowd_aliases.setdefault(plural[1]+'群体',set()).add(ref)
                short = _crowd_label(name)
                if (ref in visible and len(short) >= 2 and
                        (_crowd_source(short,source_actions) or ref in continuity_people)):
                    for phrase in (short, '匿名'+short+'群体', short+'群体', short+'们'):
                        visible_crowds.setdefault(phrase,set()).add(ref)
    for name,refs in (offscreen_speakers or {}).items():
        if len(name)<2:continue
        for ref in refs:
            if ref in labels and (scene_scope is None or ref in scene_scope):
                labels[ref].add(name)
                owners.setdefault(name,set()).add(ref)
    if not owners:
        return text
    showing_crowd = crowds.intersection(scene_scope or (),visible)
    if len(showing_crowd)==1 and any(_COLLECTIVE_REACTION.search(action) for action in source_actions):
        for label in ('人群','围观者','围观人群','众人','宾客','观众'):
            visible_crowds.setdefault(label,set()).update(showing_crowd)
    # A truncated nested PERSON wrapper still needs an issued matching
    # name and scene ID. Do not repair a missing ID or an unlabelled actor.
    text = re.sub(r'(?<=[\u4e00-\u9fff])（PERSON\((CHR_?[A-Za-z0-9_]+)）',r'（\1）',text)
    tagged=set()
    text = _annotated_people(text, owners, labels, scene_scope, tagged)
    # Ignore literal captions. An explicit role may identify later mentions
    # in this shot only; it cannot add someone to the cast or choose a voice.
    explicit_shot={m[1] for token in _PROTECTED.finditer(text)
                   if (m:=PERSON.fullmatch(token.group()))}
    participants=set(visible)|set(dialogue_people)
    crowd_covers_action = bool(crowds.intersection(scene_scope or (),visible,source_people))
    # Scene membership authorizes a reference to an off-camera crowd as
    # well. Rendering still uses only the structured shot cast for images.
    # A shortened job title can denote an already visible and speaking
    # scene actor. Keep every local competing title, even if not in frame.
    short_roles={}
    for person in scene_scope or ():
        for label in labels.get(person,()):
            core=re.split(r'[（(]',label,1)[0].strip()
            if re.fullmatch(r'[男女][\u4e00-\u9fff]{2,6}',core):
                short_roles.setdefault(core[1:],set()).add(person)
    added_roles=set()
    for name, refs in short_roles.items():
        if len(refs)!=1 or not refs.issubset(visible) or not refs.issubset(speaking_people):
            continue
        if refs & (groups|crowds) or owners.get(name,set()).intersection(scene_scope) or name in numbered_roles or name in group_aliases:
            continue
        if any(re.split(r'[（(]',s,1)[0].endswith(name) for other in set(scene_scope)-refs for s in labels.get(other,())):
            continue
        added_roles.add(name)
        owners.setdefault(name,set()).update(refs)
    for name, refs in crowd_aliases.items():
        group_aliases.setdefault(name, set()).update(refs)
    # Longest-first includes ambiguous aliases so a shorter name cannot match
    # inside an ambiguous full name and silently select another identity.
    patterns = [r'(?<![A-Za-z0-9_])'+re.escape(name)+r'(?![A-Za-z0-9_])' if re.search('[A-Za-z]', name)
                else re.escape(name) for name in sorted(owners.keys()|group_aliases.keys()|visible_crowds.keys(), key=lambda name:(-len(name),name))]
    collective = {}
    explicit_collective = {}
    offscreen_collective = set()
    for role, members in numbered_roles.items():
        series='ABCDE' if set(members)<=set('ABCDE') else '甲乙丙丁戊'
        suffixes=series[:len(members)]
        if role in group_aliases or owners.get(role, set()).intersection(scene_scope) or len(members) < 2 or set(members) != set(suffixes):
            continue
        if any(len(refs) != 1 for refs in members.values()):
            continue
        refs = [next(iter(members[suffix])) for suffix in suffixes]
        if len(set(refs)) != len(members):
            continue
        source_pattern = re.compile(_COUNT_PREFIX + r'[^。！？；，,\n]{0,12}?' + re.escape(role))
        counted_in_source = any(_COLLECTIVE_COUNTS[m['count']] == len(members)
                                for action in source_actions for m in source_pattern.finditer(action))
        all_visible = set(refs).issubset(visible)
        listed_together=any(all(role+s in action for s in suffixes) for action in source_actions)
        if (counted_in_source or listed_together) and all_visible:
            collective[role] = refs
        if all_visible and (counted_in_source or listed_together or set(refs).issubset(source_people)):
            explicit_collective[role] = dict(zip(suffixes, refs))
        if not set(refs).intersection(visible):
            offscreen_collective.add(role)
    if collective:
        patterns.insert(0, _COUNT_PREFIX + r'(?P<collective>' + '|'.join(map(re.escape, sorted(collective, key=len, reverse=True))) + r')(?![甲乙丙丁戊A-E])')
        roles = '|'.join(map(re.escape, sorted(collective, key=len, reverse=True)))
        patterns.insert(0, r'(?P<collective_visible>' + roles + r')(?=[，,]\s*[二两三四五2-5]人)')
    if numbered_roles:
        roles = '|'.join(map(re.escape, sorted(numbered_roles, key=len, reverse=True)))
        patterns.insert(0, r'(?P<role_list>' + roles + r')(?P<role_members>[甲乙丙丁戊A-E](?:[、和及与][甲乙丙丁戊A-E])+)(?![甲乙丙丁戊A-E])')
    regex = re.compile('|'.join(patterns))
    text, informational_starts = _informational_names(
        text, regex, {row.get('person_ref'): row.get('name') for row in payload.get('person_roster', [])},
        {row['binding_ref']: row.get('person_ref') for row in payload.get('visual_binding_directory', [])},
        source_actions, source_speech)
    # A room name is not an instruction to select a person. Accept a room
    # established by this scene even when this shot only has dialogue.
    scene_places={s.get('place','') for s in ((payload.get('formal_scene_relationships') or {}).get('episode') or {}).get('scenes',())
                  if s.get('scene_id')==current_scene and s.get('place')}
    # Resolve the *shot* again from the frozen source, also for old receipts
    # without source_visual_groups_by_scene. Never trust model-authored hints.
    extra_candidates = {name for a in source_actions for name,_ in group_subjects(a)}
    occupied = participants | set(speaking_people) | set(source_people) | explicit_shot
    def replace(value, offset):
        def resolve(m):
            name=m.group()
            if offset + m.start() in informational_starts:
                return name
            listed_role=m.groupdict().get('role_list')
            if listed_role:
                suffixes=re.findall(r'[甲乙丙丁戊]',m['role_members'])
                members=[numbered_roles[listed_role].get(suffix,set()) & set(visible) for suffix in suffixes]
                if len(suffixes)==len(set(suffixes)) and all(len(refs)==1 for refs in members):
                    return '和'.join('PERSON('+next(iter(refs))+')' for refs in members)
                return name
            role = m.groupdict().get('collective')
            if role:
                refs = collective[role]
                if _COLLECTIVE_COUNTS[m['count']] != len(refs):
                    raise ValueError('集体动作人数与本镜已锁定人物不一致：'+name)
                return '和'.join('PERSON('+ref+')' for ref in refs)
            start, end = offset + m.start(), offset + m.end()
            if name in owners:
                cue = linked_voice(text,start,end,owners[name],scene_scope,speaking_people)
                if cue is not None:
                    return cue
            if name in added_roles and (re.search(r'(?:画外|另一|其余|其他|几|多|两|[一二三四五六])\s*(?:[名位个]\s*)?$',text[:start])):
                return name
            if (scene_scope is not None and name in owners and not set(owners[name]).intersection(scene_scope)
                    and SERVICE_ROLE.fullmatch(name)):
                # An explicit request for help is not an entrance.
                if re.search(r'(?:叫|去叫|请|去请|去找|找来|联系|派人去请)(?:一[名个位])?$',text[:start]) and re.match(r'(?:过来|到场|来)?(?:[，。；！、\s]|$)',text[end:]):
                    return name
            title = name.removesuffix('们')
            extra = (title in extra_candidates and name in owners and scene_scope is not None
                     and not owners[name].intersection(scene_scope | occupied)
                     and title not in numbered_roles and title not in group_aliases
                     and unissued_role(title, labels, scene_scope | occupied, crowds))
            if extra and silent_extra(text, start, end, name):
                return name
            if _is_hand_motion(text,start,name):
                return name
            place=_ROLE_PLACE_SUFFIX.match(text[end:])
            if place:
                place_label=name+place[0]
                if any(place_label in action for action in (*source_actions,*scene_places)):
                    return name
                scene_paragraphs={pid for s in ((payload.get('formal_scene_relationships') or {}).get('episode') or {}).get('scenes',())
                                  if s.get('scene_id')==current_scene for pid in s.get('source_paragraph_ids',())}
                if any(u.get('paragraph_id') in scene_paragraphs and u.get('kind') in ('action','scene')
                       and place_label in u.get('text','') for u in payload.get('source_units',())):
                    return name
            remote=(offscreen_speakers or {}).get(name,set())
            if (len(remote)==1 and not remote.intersection(visible)
                    and re.match(r'(?:以|的|作为)?(?:画外音?|画外声|场外音|电话声)(?:音|声)?(?:回答|回应|应声|传来|说|喊|响起)',text[end:])):
                return 'PERSON('+next(iter(remote))+')'
            off_camera = _OFF_CAMERA_PREFIX.search(text[:start])
            visible_group=m.groupdict().get('collective_visible')
            if visible_group:
                stated=re.match(r'[，,]\s*(?P<count>[二两三四五2-5])人',text[end:])
                clause=re.split(r'[。！？；;.!?\n]',text[:start])[-1]
                members=collective[visible_group]
                if (stated and _COLLECTIVE_COUNTS[stated['count']]==len(members)
                        and re.search(r'画面保留|画面中|入画|画面可见|前景|背景中',clause)
                        and not re.search(r'画外|镜头外|没有入画',clause)):
                    return '和'.join('PERSON('+ref+')' for ref in members)
            if name in offscreen_collective:
                suffix = text[end:]
                excluded = suffix.startswith(('不在本镜画面','不在画面中','未入镜'))
                named_sound = next((cue for cue in ('脚步声','笑声','敲门声','衣料声') if suffix.startswith(cue)), None)
                speech_summary = bool(dialogue_people) and text[max(0, start-2):start] in ('解释','提到','谈到')
                if (excluded or (suffix.startswith('入画') and '不让' in text[max(0, start-12):start])
                        or speech_summary or (named_sound and any(named_sound in action for action in source_actions))):
                    return name
            members = explicit_collective.get(name)
            if members and all(name+suffix in text or 'PERSON('+ref+')' in text for suffix, ref in members.items()):
                prefix = text[:start]
                if not re.search(r'(?:一|某|1)\s*[名位个]$',prefix) and not text[end:].startswith(('之一','中的')):
                    return '和'.join('PERSON('+ref+')' for ref in members.values())
            refs=owners.get(name,set())
            # A title directly preceding a verified name is not a second
            # person. Match the full original phrase, not the title alone.
            if scene_scope is not None and len(refs)>1 and not refs.intersection(scene_scope):
                following=text[end:]
                explicit={other for other in set(scene_scope).intersection(set(source_people)|set(visible))
                          for full in labels.get(other,()) if len(full)>=2 and following.startswith(full)
                          and owners.get(full)=={other} and any(name+full in action for action in source_actions)}
                if len(explicit)==1:
                    return name
            # The frozen action may say "two guards", while the authored
            # blocking already names the one visible crowd as "two PERSON(...)". 
            # Never borrow a counted alias from another scene or pick a member.
            counted=_COUNTED_ROLE.fullmatch(name)
            if (counted and scene_scope is not None and not refs.intersection(scene_scope)
                    and not off_camera and any(name in line for line in source_actions)):
                role=counted['role']
                local=owners.get(role,set()).intersection(scene_scope)
                if len(local)==1:
                    who=next(iter(local))
                    quantifier=name[:-len(role)]
                    subject='PERSON('+who+')'
                    count=quantifier.strip().lstrip('这那共')[:-1].strip()
                    if (who in visible and who in crowds and who not in speaking_people
                            and (quantifier+subject in text or re.search(
                                re.escape(subject)+r'(?:中(?:的)?|里的)?'+re.escape(count)+r'[名位个]',text))):
                        return quantifier+subject
            local_group=group_aliases.get(name,set())
            crowd=visible_crowds.get(name, set())
            if (len(crowd)==1 and not (refs-crowd).intersection(scene_scope or ())
                    and not off_camera and not _SINGLE_CROWD_MEMBER.search(text[:start])
                    and not re.match(r'\s*(?:[甲乙丙丁戊]|之一|中的一|其中一|中一|的声音|在画外|不出镜)',text[end:])):
                return 'PERSON('+next(iter(crowd))+')'
            if crowd and not refs and not local_group:
                return name
            # A vocative in the actual frozen turn is an addressee, not an
            # actor or a voice. Do not resolve a shared occupation label to a
            # random member of a fixed group merely because the output prose
            # describes giving that recipient an instruction.
            before=text[:start];after=text[end:]
            addressed=bool(re.search(r'(?:对|向|给|朝)\s*(?:(?:画外|镜头外|屏外)的?)?\s*$',before)
                and re.match(r'\s*(?:下令|发令|命令|吩咐|喊话|说话|喊道|说道|通知|交代|打电话|讲话)',after))
            vocative=any(re.search(r'(?:^|[：:。！？!?])\s*'+re.escape(name)+r'\s*[，,：:！!]',line)
                         for line in source_speech)
            excluded_recipient=bool(re.match(r'(?:只|仅)?(?:作为|是)?(?:画外|镜头外|屏外)(?:的)?(?:受令|受话|接收命令|接听|通话)(?:对象|者|人)?',after)
                                    or _NOT_IN_FRAME.match(after))
            if (addressed or excluded_recipient) and vocative and not (refs|local_group).intersection(set(visible)|set(speaking_people)):
                return name
            if (_NOT_IN_FRAME.match(after) and not (refs|local_group).intersection(participants|set(speaking_people))
                    and any(re.search(r'(?:扔|递|交|转交)给[^。！？；，,]{0,10}'+re.escape(name),a)
                            for a in source_actions)):
                return name
            # A counted source action can name a whole already-selected fixed
            # group, even when all its members share the same occupation alias.
            # A group identity is not an individual speech identity.
            if scene_scope is not None:
                group_matches = []
                for parent in (refs | local_group) & groups & set(scene_scope) & set(visible):
                    cfg = fixed_groups[parent]
                    count = cfg.get('member_count')
                    members = {r for r,g in member_parents.items() if g == parent}
                    if type(count) is not int or count < 2 or len(members) != count:
                        continue
                    if not refs <= ({parent} | members) or (members | {parent}).intersection(speaking_people):
                        continue
                    counted = re.compile(_COUNT_PREFIX + r'\s*' + re.escape(name))
                    if not any(_COLLECTIVE_COUNTS[m['count']] == count for action in source_actions for m in counted.finditer(action)):
                        continue
                    if re.search(r'(?:一|某|1)\s*[名位个]\s*$',before) or re.match(r'\s*(?:之一|中的一|其中一|甲|乙|丙|丁|戊|开口|说话|说道|回答|回应|喊道|问道|报告)',after):
                        continue
                    # Don't reinterpret a different explicit count as this group.
                    prefix_count = re.search(_COUNT_PREFIX + r'\s*$',before)
                    if prefix_count and _COLLECTIVE_COUNTS[prefix_count['count']] != count:
                        continue
                    group_matches.append(parent)
                if len(group_matches) == 1:
                    return 'PERSON('+group_matches[0]+')'
            # Do not turn a singular shared role into the whole group.
            # A distinctly issued speaker or visible member is the only
            # permitted single-person interpretation.
            singular_role=bool(re.search(r'(?:一|某|1)\s*[名位个]\s*$',before)
                               or re.match(r'\s*(?:之一|中的一|其中一)',after))
            group_ids=(refs|local_group)&groups
            if singular_role and group_ids:
                exact=(refs-group_ids).intersection(speaking_people)
                if not exact:exact=(refs-group_ids).intersection(visible)
                if len(exact)!=1:
                    raise ValueError('固定群体中的单人动作或发声必须使用原稿确认的独立人物身份：'+name)
                refs=exact
                local_group=set()
            # A confirmed single source speaker is decisive only for this
            # actor's speech action, never for another same-named listener.
            speaker=speaking_role(before,after,refs,scene_scope,speaking_people)
            if speaker:
                refs={speaker}
            if (scene_scope is not None and refs and not refs.intersection(scene_scope)
                    and not off_camera and re.match(r'(?:的)?(?:双手|手部|手臂|前臂|肩背|背影)',after)
                    and any(name in action for action in source_actions)):
                framed={ref for ref in set(visible)&scene_scope
                        if any(label in (name+'队长',name+'领班',name+'首领') for label in labels.get(ref,()))}
                if len(framed)==1:
                    return 'PERSON('+next(iter(framed))+')'
            # An action can reference the recipient of a call without staging
            # that person. Require the same textual role in the frozen action
            # and keep the structured cast and dialogue as the authority.
            frozen_hits=[(action,hit.start(),hit.end()) for action in source_actions
                         for hit in re.finditer(re.escape(name),action)]
            if (scene_scope is not None and refs and not (refs|local_group).intersection(scene_scope)
                    and (remote_ref:=_offscreen_order(text,start,end,source_actions,scene_scope,
                                                      set(visible)|set(speaking_people)))):
                return 'PERSON('+remote_ref+')'
            if (scene_scope is not None and refs and (gesture := _gesture_target(text,start,end))
                    and not (refs | local_group).intersection(set(scene_scope) | set(visible) | set(speaking_people))
                    and any(_gesture_target(*hit) == gesture for hit in frozen_hits)):
                return name
            if scene_scope is not None and refs and not (refs|local_group).intersection(participants):
                if (_mention_target(text,start,end)
                        and any(_mention_target(*hit) for hit in frozen_hits)):
                    return name
                if (any(_message_sender(*hit) for hit in frozen_hits)
                        and (_MESSAGE_AFTER.match(text[end:]) or _NOT_IN_FRAME.match(text[end:]))):
                    return name
                prefix=re.split(r'[。！？；;.!?\n]',text[:start])[-1]
                if _SPEECH_SUMMARY.search(prefix) and any(name in line for line in source_speech):
                    return name
            # "对随行保镖下令" can name a group outside the frame even when
            # several individual guards share the short alias. Only accept
            # the full qualifier of one issued group, never a bare job title.
            if (scene_scope and len(refs) > 1 and set(visible).intersection(speaking_people)
                    and _COMMAND.match(text[end:])):
                directed = re.search(r'(?:朝向?|对着?|向)([\u4e00-\u9fff]{2,6})$', text[:start])
                if directed:
                    suffix = directed[1] + name
                    qualified = {ref for ref in refs.intersection(scene_scope)
                                 if any(re.sub(r'(?:群像|群体|群组)$','',title).endswith(suffix)
                                        for title in labels.get(ref,()))}
                    if (len(qualified) == 1 and qualified <= (crowds | groups)
                            and not qualified.intersection(set(visible) | set(speaking_people))):
                        return 'PERSON('+next(iter(qualified))+')'
            if scene_scope is not None and (len(refs)>1 or local_group or
                                            (name in numbered_roles and not refs.intersection(scene_scope))):
                issued = refs & scene_scope
                numbered_here=set().union(*numbered_roles.get(name,{}).values())
                if not issued and not local_group and len(numbered_here)==1 and numbered_here.issubset(visible):
                    # A bare title may refer to the sole issued, visible numbered
                    # role in this scene. A different actor stays unresolved.
                    if not re.search(r'(?:另一|其他|其余)\s*(?:[名位个]\s*)?$',text[:start]):
                        return 'PERSON('+next(iter(numbered_here))+')'
                    explicit=PERSON.findall(text)
                    sole=next(iter(numbered_here))
                    present_other=any(re.search(r'(?:另一|其他|其余|[两二三四五六])\s*(?:[名位个]\s*)?'+re.escape(name),a)
                                      for a in source_actions)
                    if sole in explicit and not present_other:
                        raise ValueError('本镜通称对应的另一人没有单独出镜依据，请沿用原稿及本场人物编号：'+name)
                scoped = issued | local_group
                parents={member_parents.get(ref) for ref in refs}
                if len(parents)==1 and None not in parents and parents<=scene_scope and not local_group:
                    # A shared member label is descriptive without a particular member.
                    return name
                if len(scoped)==1:
                    refs=scoped
                elif scoped:
                    anchored=scoped.intersection(visible,source_people)
                    on_location = scoped.intersection(location_people)
                    on_camera = scoped.intersection(visible)
                    identified=scoped & explicit_shot
                    outside=bool(off_camera or re.match(r'\s*(?:保持|仍然?|只|继续|始终|在)?(?:画外|镜头外|不入镜|不入画|未入镜|不出镜|的声音|声音)',after))
                    competing=(scoped & (set(visible)|set(speaking_people)|set(source_people)))-identified
                    another=re.search(r'(?:另一|其他|其余|两|二|三|几)\s*[名位个]?\s*$',text[:start])
                    gaze=bool(re.search(r'(?:看向?|看着|盯着|望向|望着|回应|理会)\s*$',text[:start]))
                    if (len(identified)==1 and (name,next(iter(identified))) in tagged
                            and not competing and not another and not (scoped & (groups|crowds))
                            and (outside or (identified.issubset(visible) and not gaze)
                                 or (gaze and identified.issubset(dialogue_people) and not identified.intersection(visible)))):
                        refs=identified
                    elif len(anchored)==1:
                        refs=anchored
                    elif len(on_location)==1 and not off_camera and (not on_camera or on_camera==on_location):
                        refs=on_location
                    elif (len(on_camera)==1 and not off_camera and (
                            (local_group and (not on_location or on_camera.issubset(on_location)))
                            or (not scoped.intersection(source_people)-on_camera and
                               (on_camera.issubset(continuity_people) or any(
                                   not _mention_target(*hit) and not _message_sender(*hit) for hit in frozen_hits))))):
                        # A selected visible actor can resolve a short label
                        # when the same action supplies it in this scene.
                        refs=on_camera
                    else:
                        # An explicit actor can be referred to again as the
                        # subject of the next clause in the same sentence.
                        before=text[:offset+m.start()]
                        clause_prefix=re.split(r'[；;，,。！？!?]',before)[-1].strip()
                        sentence=re.split(r'[。！？!?]',before)[-1]
                        repeated=scoped.intersection(visible,dialogue_people,PERSON.findall(sentence))
                        if not clause_prefix and len(repeated)==1:
                            refs=repeated
                        else:
                            refs=scoped
                elif not refs.intersection(visible,dialogue_people):
                    # A longer role used for one established actor in this
                    # scene can be shortened across the cut. This never adds
                    # that identity to a shot's visible cast.
                    qualified={ref for ref in scene_scope.intersection(set(continuity_people)|set(visible))
                               if any((label := re.split(r'[（(]',title,1)[0].strip())!=name
                                      and label.endswith(name) for title in labels.get(ref,()))}
                    if len(qualified)==1:
                        refs=qualified
                    elif ((off_camera or crowd_covers_action)
                          and any(name in action for action in source_actions)):
                        return name
            if extra:
                raise ValueError('本场未分配该称谓的身份：'+name+'。'+EXTRA_RULE)
            if len(refs) != 1:
                raise ValueError('人物别名对应多个身份，请使用PERSON人物编号：'+m.group())
            return 'PERSON('+next(iter(refs))+')'
        return regex.sub(resolve, value)
    out=[];cursor=0
    for match in _PROTECTED.finditer(text):
        out += [replace(text[cursor:match.start()],cursor),match.group()];cursor=match.end()
    out.append(replace(text[cursor:],cursor))
    return _REPEATED_PERSON.sub(r'\1', ''.join(out))


def prepare(request):
    payload = request['payload']
    payload['shot_identity_policy'] = POLICY
    group_actions=_scene_group_actions(payload)
    if group_actions:
        payload['scene_group_action_refs']=group_actions
    else:
        payload.pop('scene_group_action_refs',None)
    role_options=_scene_role_options(payload)
    if role_options:
        payload['scene_shared_role_options']=role_options
    else:
        payload.pop('scene_shared_role_options', None)
    visual_groups = source_visual_groups(payload)
    if visual_groups:
        payload['source_visual_groups_by_scene'] = visual_groups
    else:
        payload.pop('source_visual_groups_by_scene', None)
    system = request['system']
    if group_actions and 'scene_group_action_refs maps' not in system:
        system+='\nscene_group_action_refs maps a source action to the single fixed group in its scene. Use the group for the collective image, not as an individual speaker. A short role name does not introduce a new person.'
    # Replace the obsolete contract, including its examples, instead of adding
    # a second instruction that competes with it.
    system = re.sub(r'\n?ISSUED_SHOT_ACTORS_V1:[^\n]*', lambda _: INSTRUCTION, system)
    if INSTRUCTION.strip() not in system:
        system += INSTRUCTION
    if role_options and 'scene_shared_role_options lists' not in system:
        system += ('\nscene_shared_role_options lists the allowed identities for a repeated role in each scene. '
                   'Use the shot scope and its actual action or locked turn to choose a PERSON ID. '
                   'A role with one eligible identity in this scene cannot add a second one from another scene. '
                   'For an unfocused crowd select the group, and select a named member separately only for an individual visible beat.')
    if visual_groups and 'source_visual_groups_by_scene lists' not in system:
        system += SOURCE_VISUAL_GROUP_RULE
    system = system.replace(
        '已发行绑定的人物在director_plan中使用对应binding_ref写清动作执行者和对象，实际出镜者列入visible_characters，画外对象使用OFFSCREEN(对应binding_ref)，不能只用姓名代替编号；',
        '导演描述用PERSON(person_ref)标明动作执行者和对象；出镜造型只在visible_characters选择，画外标记由程序生成；')
    # The vendor's old presentation guide also references BIND in prose.
    system = system.replace(
        "In director_plan identify visible people with the selected binding_ref (shot-specific in directions); the caller maps it to that person's actual uploaded image or genuine text fallback.",
        'In director_plan identify people by PERSON(person_ref); the caller derives image or off-camera identity from the shot cast.')
    system = system.replace("In director_plan, use a binding_ref only when that exact binding is in THIS shot's visible_characters.", '')
    system = system.replace('using this shot’s issued binding refs', 'using issued PERSON(person_ref) identities')
    system = system.replace('including permitted off-screen identity markers', 'including the identities of off-camera gaze targets')
    system = system.replace('use off_screen for permitted ordinary speech when its speaker is outside the frame.',
        'the caller derives off_screen for permitted ordinary speech when its speaker is outside the frame.')
    begin, end = 'BEGIN_EXAMPLE_ONLY_JSON\n', '\nEND_EXAMPLE_ONLY_JSON'
    if begin in system and end in system:
        a = system.index(begin)+len(begin); b = system.index(end, a)
        example = json.loads(system[a:b])
        to_authoring(example, payload)
        system = system[:a]+json.dumps(example, ensure_ascii=False, separators=(',', ':'))+system[b:]
    request['system'] = system


def to_authoring(candidate, payload):
    for item in candidate.get('segments', []):
        for shot in item.get('segment', item).get('shots', []):
            if 'director_plan' in shot:
                shot['director_plan'] = authoring_text(shot['director_plan'], payload)


def _scene_alias_scopes(payload):
    scenes = (payload.get('formal_scene_relationships', {}).get('episode') or {}).get('scenes', [])
    offscreen = {row['scene_id']: {person['person_ref'] for person in row.get('people', [])
                                  if person.get('presence_type') == 'offscreen'}
                 for row in payload.get('nonvisual_scene_people', [])}
    by_paragraph, by_id, by_location = {}, {}, {}
    for scene in scenes:
        sid = scene['scene_id']
        by_id[sid] = {person['person_ref'] for person in scene.get('people', [])
                      if person.get('presence_type') not in ('mentioned', 'absent')} | offscreen.get(sid, set())
        for person in scene.get('people', []):
            if person.get('presence_type') in ('mentioned', 'absent'):
                continue
            for location in person.get('location_refs') or ():
                by_location.setdefault((sid, location), set()).add(person['person_ref'])
        for paragraph in scene.get('source_paragraph_ids', []):
            by_paragraph.setdefault(paragraph, set()).add(sid)
    return by_paragraph, by_id, by_location


def _scene_group_actions(payload):
    """Ground abbreviated group roles using the cast of this scene only."""
    fixed={row['character_id']:row.get('member_count') for row in payload.get('fixed_group_visual_references',())
           if row.get('character_id')}
    if not fixed:return {}
    roster={row['person_ref']:{re.split(r'[（(]',label,1)[0].strip() for label in roster_labels(row)}
            for row in payload.get('person_roster',()) if row.get('person_ref')}
    names={name for labels in roster.values() for name in labels if len(name)>=2}
    actions={u['paragraph_id']:u.get('text') or '' for u in payload.get('source_units',()) if u.get('kind')=='action'}
    result={}
    for scene in (payload.get('formal_scene_relationships',{}).get('episode') or {}).get('scenes',()):
        cast={p['person_ref'] for p in scene.get('people',()) if p.get('presence_type')=='visible'}
        if not cast.intersection(fixed):continue
        for pid in scene.get('source_paragraph_ids',()):
            text=actions.get(pid,'')
            if not text:continue
            matches=set()
            for label in names:
                if label not in text or _ROLE_PLACE_SUFFIX.match(text.split(label,1)[1]):continue
                if label=='手下' and all(_is_hand_motion(text,m.start(),label) for m in re.finditer(label,text)):continue
                candidates={aid for aid in cast if any(name.endswith(label) for name in roster.get(aid,()))}
                if len(candidates)!=1 or not candidates.issubset(fixed):continue
                aid=next(iter(candidates))
                if re.search(r'(?:一名|一位|其中一|另一|某个)[^，。！；]{0,8}'+re.escape(label)+r'|'+re.escape(label)+r'(?:之一|中的一|其中|甲|乙|丙|丁|开口|说道|回答)',text):continue
                counts=re.findall(_COUNT_PREFIX+r'\s*'+re.escape(label),text)
                if any(_COLLECTIVE_COUNTS[n]!=fixed[aid] for n in counts):continue
                matches.add(aid)
            if len(matches)==1:
                if pid in result and result[pid]!=next(iter(matches)):
                    result[pid]=None
                else:
                    result[pid]=next(iter(matches))
    return {pid:ref for pid,ref in result.items() if ref}


def _scene_role_options(payload):
    """Expose the same scene vocabulary used to resolve abbreviated numbered roles."""
    _, by_scene, _ = _scene_alias_scopes(payload)
    roles={}
    for person in payload.get('person_roster',[]):
        ref=person.get('person_ref')
        if not ref:
            continue
        for alias in roster_labels(person):
            core=re.split(r'[（(]',alias,1)[0].strip()
            numbered=_NUMBERED_ROLE.fullmatch(core)
            if numbered:
                core=numbered['role']
            if len(core)>=2:
                roles.setdefault(core,set()).add(ref)
    shared={role:refs for role,refs in roles.items() if len(refs)>1}
    return {scene:opts for scene, cast in by_scene.items()
            if (opts:={name:sorted(refs&cast) for name,refs in shared.items() if refs&cast})}


def _duplicate_crowd_members(payload, visible, source_actions, supported, speaking, plan):
    """A visible anonymous crowd already represents an undifferentiated reaction."""
    from .missing_look import definition
    from .storyboard_source_bindings import binding_mentions

    cited, excluded = binding_mentions(plan)
    if not visible or not source_actions or not cited:
        return set()
    crowd_people={asset['asset_id'] for asset in payload.get('asset_roster',[])
                  if asset.get('asset_type')=='CHARACTER' and definition(asset).get('crowd_reference') is True}
    if not any(person in crowd_people and binding in cited for person,binding in visible.items()):
        return set()
    rows={person['person_ref']:list(roster_labels(person)) for person in payload.get('person_roster',[])
          if person.get('person_ref') in visible}
    collective={_crowd_label(name) for person in set(visible)&crowd_people
                if visible[person] in cited for name in rows.get(person,())}
    return {binding for person,binding in visible.items()
            if person not in crowd_people|supported|speaking|excluded and binding not in cited|excluded
            and any((match := _NUMBERED_ROLE.fullmatch(name)) and match['role'] in collective
                    and _crowd_source(match['role'],source_actions) for name in rows.get(person,()))
            and not any(name in source for name in rows.get(person,()) for source in source_actions)}


def _unframed_cast(visible, labels, source_text, supported, dialogue_people, original_plan, rendered):
    """Remove only extra cast copied into a shot whose actual framing is already identified."""
    from .storyboard_source_bindings import binding_mentions

    on_camera, off_camera=binding_mentions(rendered)
    if not source_text or not on_camera.intersection(visible.values()):
        return set()
    cited=set(on_camera)|set(off_camera)
    anchors='\n'.join([original_plan,*source_text])
    return {binding for person,binding in visible.items()
            if binding not in cited and person not in cited|supported|dialogue_people
            and labels.get(person) and not any(name in anchors for name in labels[person])}


def _shot_identity_issue(issues, segment_index, shot_index, shot, error):
    detail = f'第{segment_index+1}段第{shot_index+1}镜{error}'
    if issues is None:
        raise ValueError(detail) from None
    issues.append({'code': 'SHOT_IDENTITY_CONFLICT', 'segment_index': segment_index, 'shot_index': shot_index,
                   'source_paragraph_ids': shot.get('source_paragraph_ids', []), 'detail': detail})


def _visible_codes(text,visible):
    """Accept a bare issued code in directions only. Never extend the cast."""
    if 'CHR_' not in text:
        return text
    tokens=re.compile(_PROTECTED.pattern+r'|(?<![A-Za-z0-9_(（])(?P<bare>CHR_[A-Za-z0-9_]+)(?![A-Za-z0-9_])')
    def normalize(m):
        ref=m.group('bare')
        if not ref or ref not in visible:
            return m[0]
        if (_SPEECH_SUMMARY.search(text[:m.start()]) or _NOT_IN_FRAME.match(text[m.end():])
                or _OFF_CAMERA_PREFIX.search(text[:m.start()])):
            return m[0]
        return 'PERSON('+ref+')'
    return tokens.sub(normalize,text)


def compile_plan(candidate, request, *, issues=None):
    payload = request.get('payload', {})
    if payload.get('shot_identity_policy') != POLICY:
        return []
    directory = {b['binding_ref']: b.get('person_ref') for b in payload.get('visual_binding_directory', [])}
    known = people(payload)
    labels={row['person_ref']:set(roster_labels(row)) for row in payload.get('person_roster',[])
            if row.get('person_ref')}
    turns = {t['turn_ref']: t for t in payload.get('required_dialogue', [])}
    by_paragraph, scene_scopes, scene_locations = _scene_alias_scopes(payload)
    from .missing_look import definition
    episode=payload.get('episode_id')
    actions = {unit['paragraph_id']: str(unit.get('text') or '') for unit in payload.get('source_units', [])
               if unit.get('kind') == 'action' and unit.get('paragraph_id')}
    speech_units={unit['paragraph_id']:str(unit.get('text') or '') for unit in payload.get('source_units', [])
                  if unit.get('kind')=='dialogue' and unit.get('paragraph_id')}
    previous_scene,previous_location=None,None
    previous_visible,seen_visible,previous_speech=set(),set(),[]
    previous_selected,previous_pair_evidence=set(),False
    source_people={}
    for asset in payload.get('asset_roster',[]):
        if asset.get('asset_type')!='CHARACTER':
            continue
        usage=definition(asset).get('usage_rules')
        usage=usage if isinstance(usage,dict) else {}
        for refs in (asset.get('evidence'),usage.get('evidence_paragraph_ids')):
            for ref in refs if isinstance(refs,list) else ():
                if isinstance(ref,str) and ref.startswith(str(episode)+':'):
                    source_people.setdefault(ref.split(':',1)[1],set()).add(asset['asset_id'])
    changes = []
    for si, item in enumerate(candidate.get('segments', [])):
        for hi, shot in enumerate(item.get('segment', item).get('shots', [])):
            visible = {}
            cast_error = None
            for row in shot.get('visible_characters', []):
                ref = row.get('binding_ref'); person = directory.get(ref)
                if not person:
                    cast_error = '未发行的出镜绑定：' + str(ref)
                    break
                if person in visible and visible[person] != ref:
                    cast_error = '同镜同一身份选择多个造型：' + person
                    break
                visible[person] = ref
            if cast_error:
                _shot_identity_issue(issues, si, hi, shot, cast_error)
                continue
            def render(m):
                person = m.group(1)
                if person not in known:
                    raise ValueError('未发行的人物身份：'+person)
                return visible.get(person) or 'OFFSCREEN('+person+')'
            before = shot.get('director_plan', '')
            scene_ids = {sid for paragraph in shot.get('source_paragraph_ids', [])
                         for sid in by_paragraph.get(paragraph, ())}
            scene_id = next(iter(scene_ids)) if len(scene_ids) == 1 else None
            scope = scene_scopes.get(scene_id)
            location_people = scene_locations.get((scene_id, shot.get('scene_ref')), ())
            if len(scene_ids)>1:
                from .storyboard_scene_scope import matched_scenes
                shared=matched_scenes(shot,payload)
                if len(shared)>1:
                    shared_ids=[s['scene_id'] for s in shared]
                    scope=set.intersection(*(scene_scopes[sid] for sid in shared_ids))
                    location_people=set.intersection(*(set(scene_locations.get((sid,shot.get('scene_ref')),())) for sid in shared_ids))
                    scene_id='+'.join(shared_ids)
            supported={ref for paragraph in shot.get('source_paragraph_ids',[])
                       for ref in source_people.get(paragraph,())}
            source_actions = [actions[paragraph] for paragraph in shot.get('source_paragraph_ids', []) if paragraph in actions]
            source_speech=[speech_units[paragraph] for paragraph in shot.get('source_paragraph_ids', []) if paragraph in speech_units]
            same_scene=scene_id is not None and scene_id==previous_scene
            continued=seen_visible if same_scene else set()
            dialogue_people=set();speaking_people=set();offscreen_speakers={}
            for line in shot.get('dialogue',[]):
                turn=turns.get(line.get('turn_ref'))
                if turn:
                    speaker=turn_owner(turn,line)
                    dialogue_people.add(speaker)
                    if line.get('delivery')!='visual_only':
                        speaking_people.add(speaker)
                        if speaker and turn.get('speaker') and turn.get('voice_mode') in ('off_screen','voice_over'):
                            offscreen_speakers.setdefault(turn['speaker'],set()).add(speaker)
                    spoken=turn.get('text')
                    part_start,part_end=line.get('part_start'),line.get('part_end')
                    if isinstance(spoken,str) and type(part_start) is int and type(part_end) is int and 0<=part_start<part_end<=len(spoken):
                        source_speech.append(spoken[part_start:part_end])
                    listener=turn.get('source_listener')
                    dialogue_people.add(listener.get('person_ref') if isinstance(listener,dict) else line.get('addressee_ref'))
            try:
                # Discard only a standalone applicability note for an
                # unissued ID followed by an explicit, verified cast list.
                def without_rejected_id(m):
                    listed=set(PERSON.findall(m['cast']))
                    if m['rejected'] not in known and listed==set(visible):
                        return m['start']+m['cast']
                    return m[0]
                direction=re.sub(r'(?P<start>^|[，。；,;])PERSON\((?P<rejected>[A-Za-z0-9_]+)\)不适用[；;]'
                                 r'(?P<cast>画面只见PERSON\([A-Za-z0-9_]+\)(?:[、与和]PERSON\([A-Za-z0-9_]+\))*)(?=[。；，,;]|$)',
                                 without_rejected_id,before)
                authored = normalize_roster_names(
                    _visible_codes(direction,visible), payload, scene_scope=scope, location_people=location_people, visible=visible, source_people=supported,
                    current_scene=scene_id,offscreen_speakers=offscreen_speakers,
                    dialogue_people=dialogue_people, source_actions=source_actions,
                    source_speech=[*source_speech,*(previous_speech if same_scene and previous_visible.intersection(visible) else ())],
                    continuity_people=continued,speaking_people=speaking_people)
                if (same_scene and previous_location == shot.get('scene_ref') and len(visible) == 2
                        and previous_visible == set(visible) and previous_visible <= set(location_people)
                        and not speaking_people and not PERSON.search(authored)
                        and ('两人' in authored or '二人' in authored) and _FRAMED_PAIR.search(authored)):
                    names = '与'.join('PERSON('+ref+')' for ref in visible)
                    authored = _FRAMED_PAIR.sub(
                        lambda m: m['frame']+names+m['action']+'的'+m['body'], authored, count=1)
                if same_scene and previous_location == shot.get('scene_ref') and _VISIBLE_PAIR.search(authored):
                    foreground = set(PERSON.findall(authored)) & set(visible)
                    prior_pair_scope = previous_visible
                    if previous_pair_evidence and previous_selected==set(visible) and foreground==speaking_people:
                        prior_pair_scope = previous_selected
                    pair = (set(visible) & prior_pair_scope) - foreground - speaking_people
                    if len(foreground) == 1 and len(pair) == 2 and len(visible) == 3:
                        names = '与'.join('PERSON('+ref+')' for ref in visible if ref in pair)
                        authored = _VISIBLE_PAIR.sub(lambda match: names+'的'+match['body'], authored, count=1)
                def separated(match):
                    # PERSON(...) is delimited; compiled BIND identifiers are not.
                    # Preserve token boundaries in mixed Chinese/English prose.
                    token=render(match)
                    if token.startswith('BIND_') and re.match(r'[A-Za-z0-9_]',authored[match.end():match.end()+1]):
                        return token+' '
                    return token
                after = PERSON.sub(separated, authored)
            except ValueError as exc:
                _shot_identity_issue(issues, si, hi, shot, exc)
                continue
            previous_selected = set(visible)
            previous_pair_evidence = any(_SOURCE_PAIR_ACTION.search(action) for action in source_actions)
            redundant=_duplicate_crowd_members(payload,visible,source_actions,supported,speaking_people,after)
            unframed=(_unframed_cast(visible,labels,[*source_actions,*source_speech],supported,dialogue_people,before,after)
                      if scope is not None else set())
            for reason, removed in (('collective_without_individuated_members',redundant),
                                    ('cast_without_on_camera_role',unframed-redundant)):
                if removed:
                    changes.append({'segment_index':si,'shot_index':hi,'field':'visible_characters',
                                    'reason':reason,'removed':sorted(removed)})
            redundant.update(unframed)
            if redundant:
                shot['visible_characters']=[row for row in shot['visible_characters']
                                            if row['binding_ref'] not in redundant]
                visible={person:binding for person,binding in visible.items() if binding not in redundant}
            previous_scene,previous_visible,previous_speech=scene_id,set(visible),source_speech
            previous_location = shot.get('scene_ref')
            seen_visible=continued|set(visible)
            if after != before:
                shot['director_plan'] = after
                changes.append({'segment_index':si, 'shot_index':hi, 'field':'director_plan', 'reason':'structured_identity_render'})
            for line in shot.get('dialogue', []):
                turn = turns.get(line.get('turn_ref'), {})
                # Ambiguous source semantics still belong to the model. Never
                # infer voice type from a name, look, or prose description.
                voice_mode = turn.get('voice_mode')
                if (voice_mode in ('off_screen','voice_over','internal')
                        and turn.get('allowed_delivery') == ['source'] and line.get('delivery') == voice_mode):
                    changes.append({'segment_index':si, 'shot_index':hi, 'turn_ref':line.get('turn_ref'),
                                    'field':'delivery', 'before':voice_mode, 'after':'source'})
                    line['delivery'] = 'source'
                elif (voice_mode == 'spoken' and not turn.get('ambiguous_os')
                        and not turn.get('ambiguous_visual')
                        and line.get('delivery') in ('source', 'off_screen')):
                    # The source turn of a chorus has a voice ID, not a portrait.
                    # Use the same issued membership as the expansion renderer.
                    group = (payload.get('collective_speakers') or {}).get(line.get('turn_ref'))
                    from .dialogue_binding import visible_unison
                    unison = (group and str(turn.get('speaker_ref')).startswith('SPK_')
                              and visible_unison(group, [directory.get(row['binding_ref']) for row in shot.get('visible_characters',())],
                                                 line.get('addressee_ref')))
                    delivery = 'source' if unison or turn.get('speaker_ref') in visible else 'off_screen'
                    if delivery not in turn.get('allowed_delivery', ['source']):
                        _shot_identity_issue(issues, si, hi, shot,
                                             '本镜出镜清单与原对白允许的声音方式冲突：' + str(line.get('turn_ref')))
                        continue
                    if line['delivery'] != delivery:
                        changes.append({'segment_index':si, 'shot_index':hi, 'turn_ref':line.get('turn_ref'),
                                        'field':'delivery', 'before':line['delivery'], 'after':delivery})
                        line['delivery'] = delivery
    return changes
