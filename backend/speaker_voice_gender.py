"""Project explicit character facts onto synthesized voices after final speaker resolution."""
import re

from .character_audio import STAGE_LABELS, definition, stage_of

_TYPED = {'男': 'male', '男性': 'male', '男孩': 'male', 'man': 'male', 'male': 'male', 'boy': 'male',
          '女': 'female', '女性': 'female', '女孩': 'female', 'woman': 'female', 'female': 'female', 'girl': 'female'}
_ROLES = {'male_lead': 'male', 'female_lead': 'female'}
_PREFIX = re.compile(r'^(?:(?:设计建议|性别|gender|sex|design notes?|suggested design)\s*[:：]\s*)+', re.I)
_ZH = re.compile(r'(?:(?:年轻|年迈|年长|成年|中年|青年|老年|少年|幼年|儿童|年幼|青少年|婴幼儿))*'
                 r'(男性|女性|男孩|女孩|男童|女童|男人|女人|男|女)')
_EN = re.compile(r'(?:(?:an?|the)\s+)?(?:(?:young|adult|elderly|middle[- ]aged|older|teenage)\s+)*'
                 r'(male|female|man|woman|boy|girl)(?:\s+(?:child|adult|character|teenager|infant))?', re.I)
_MARKERS = re.compile(r'男性|女性|男孩|女孩|男童|女童|男人|女人|\b(?:male|female|man|woman|boy|girl)\b', re.I)


def _gender(word):
    return 'female' if word.startswith('女') or word.lower() in ('female','woman','girl') else 'male'


def _declared_subject(value, name):
    """Read a subject declaration, never a mention of a relative, listener or costume."""
    if not isinstance(value, str):
        return None
    text = _PREFIX.sub('', value.strip())
    if re.search(r'女扮男装|男扮女装|反串|乔装成|假扮|\b(?:disguised as|posing as|impersonat(?:es|ing))\b', text, re.I):
        return None
    head = re.split(r'[，,、。.;；\n（(]', text, maxsplit=1)[0].strip()
    # Some locked descriptions start with e.g. 成年男性番邦军官.
    match = _ZH.fullmatch(head) or _EN.fullmatch(head)
    # Only anchored descriptions of an individual, not a uniform or relative.
    if not match:
        match = re.match(r"^(?:(?:an?|the)\s+)?(?:young |adult |elderly |middle[- ]aged |older |teenage )+"
                         r"(male|female)\s+(?:(?:private|family|personal|resident|attending|senior|junior)\s+)?"
                         r"(?:doctor|physician|nurse|medic|reporter|assistant|guard|spectator|attendant|lawyer|driver)"
                         r"(?=$|\s+(?:at|with|in|wearing|from|aged|of|who|on)\b)", head, re.I)
    if not match and name and head.endswith(name):
        match = _ZH.fullmatch(head[:-len(name)].strip())
    if not match:
        return None
    gender = _gender(match[1])
    if any(_gender(word) != gender for word in _MARKERS.findall(text)):
        return None
    return gender


def _owner_gender(asset):
    if not asset or asset.get('asset_type') != 'CHARACTER':
        return None
    details = definition(asset)
    if (details.get('crowd_reference') or details.get('fixed_group') or details.get('group_visual_policy')
            or details.get('entity_kind') in ('FIXED_GROUP','CROWD','GROUP')):
        return None
    for value in (details.get('gender'), asset.get('gender')):
        gender = _TYPED.get(str(value or '').strip().lower())
        if gender:
            return gender
    genders = {_declared_subject(details.get(key), asset.get('name')) for key in ('face_description','description')}
    genders.add(_declared_subject(asset.get('description'), asset.get('name')))
    genders.add(_ROLES.get(details.get('lead_role') or asset.get('lead_role')))
    genders.discard(None)
    return next(iter(genders)) if len(genders) == 1 else None


def _individual(asset):
    facts = definition(asset)
    return not (facts.get('crowd_reference') or facts.get('fixed_group') or facts.get('group_visual_policy')
                or facts.get('entity_kind') in ('FIXED_GROUP', 'CROWD', 'GROUP')
                or facts.get('members'))


def _declared_stage(text):
    # Only called on a single-person declaration, never on free narrative.
    head = re.split(r'[，,、。.;；\n（(]', _PREFIX.sub('', text.strip()), maxsplit=1)[0].lower()
    if re.search(r'老年|年迈|年长|elderly|older', head):
        return 'elder'
    if re.search(r'婴幼儿|infant',head):
        return 'infant'
    if re.search(r'幼年|儿童|男童|女童|child', head):
        return 'child'
    if re.search(r'青少年|少年|teenage', head):
        return 'teen'
    if re.search(r'成年|中年|青年|adult|middle[- ]aged', head):
        return 'adult'
    return None


def _declared_identity(asset):
    """Small, explicit identity facts in the person's own record. Never parse the scene or the listener."""
    if not asset or asset.get('asset_type') != 'CHARACTER' or not _individual(asset):
        return None, None
    data = definition(asset)
    tags = data.get('stable_visual_attributes') or ()
    tags = tags if isinstance(tags, (list, tuple)) else ()
    text = ' '.join(v for v in (data.get('description'), data.get('face_description'), *tags) if isinstance(v, str))
    if re.search(r'女扮男装|男扮女装|反串|乔装成|假扮|\b(?:disguised as|posing as|impersonat(?:es|ing))\b', text, re.I):
        return None, None
    genders, ages = set(), set()
    for value in tags:
        if not isinstance(value, str):
            continue
        # A compact age/sex attribute can include the occupation after the declaration.
        # Possessives, relationships, clothing, bystanders or descriptions with two subjects cannot.
        value = value.strip()
        match = re.fullmatch(r'(婴幼儿|儿童|幼年|青少年|少年|成年|中年|青年|老年|年长|年迈)?'
                             r'(男性|女性|男童|女童|男孩|女孩|男人|女人)(?:[\u4e00-\u9fff]{1,12}形象)?',value)
        if match and not re.search(r'的|与|和|及|服饰|服装|穿|旁|装扮|伴随|陪同|着装|打扮',value):
            if len(_MARKERS.findall(value)) == 1:
                genders.add(_gender(match[2]))
                if match[1]:
                    ages.add(_declared_stage(match[1]))
        elif english := _EN.fullmatch(value):
            genders.add(_gender(english[1]))
            ages.add(_declared_stage(value))
    ages.discard(None)
    base = _owner_gender(asset)
    if base:
        genders.add(base)
    return (next(iter(genders)) if len(genders)==1 else None,
            next(iter(ages)) if len(ages)==1 else None)


def _look_stage(asset):
    stage = stage_of(asset)
    if stage != 'unknown':
        return stage
    facts = definition(asset)
    return stage_of({'age':facts.get('visual_age'), 'age_group':facts.get('visual_stage')})


def look_identity_label(look, owner):
    """Display the requested identity beside the candidate. This never asserts what the pixels contain."""
    if (look.get('asset_type') != 'LOOK' or not owner or owner.get('asset_id') != look.get('parent_asset_id')
            or owner.get('asset_type') != 'CHARACTER' or not _individual(look) or not _individual(owner)):
        return ''
    gender, age = _declared_identity(owner)
    typed = _TYPED.get(str(definition(look).get('gender') or look.get('gender') or '').strip().lower())
    if typed and gender and typed != gender:
        return ''
    gender = gender or typed
    if not gender:
        return ''
    stage = _look_stage(look)
    facts = definition(look)
    if stage == 'unknown' and not (facts.get('visual_stage') or facts.get('visual_age') or facts.get('age_form_reference')):
        stage = stage_of(owner)
        if stage == 'unknown':
            stage = age
    band = {'infant':'婴幼儿','child':'儿童','teen':'青少年','adult':'成年','elder':'老年'}.get(stage,'')
    return band + ('男性' if gender=='male' else '女性')


def collect_cast(facts, board, payload, catalog):
    """Accumulate explicit evidence during the existing speakers pass, never by display name."""
    from .dialogue_binding import clean_part
    bindings = {b['binding_ref']: b for b in payload.get('visual_binding_directory',()) if b.get('binding_ref')}
    turns = {t['turn_ref']:t for t in payload.get('required_dialogue',()) if t.get('turn_ref')}
    for group in (board.get('technical') or {}).get('segments') or ():
        for shot in (group.get('segment') or group).get('shots') or ():
            for part in shot.get('dialogue') or ():
                turn = turns.get(part.get('turn_ref'))
                if (not turn or part.get('delivery')=='visual_only' or turn.get('ambiguous_visual')
                        or turn.get('ambiguous_os') or part.get('speaker_choice')):
                    continue
                speaker = turn.get('speaker_ref')
                asset = catalog.get(speaker) or {}
                if (not str(speaker).startswith('CHR_') or asset.get('asset_type')!='CHARACTER'
                        or not _individual(asset)):
                    continue
                line = clean_part(turn, part)
                gender, stage = line.get('voice_gender'), line.get('voice_stage')
                if stage not in STAGE_LABELS or stage=='unknown':
                    continue
                evidence = line.get('voice_evidence_ref')
                look = catalog.get(evidence) or {}
                if not evidence or not (evidence == speaker or evidence == turn.get('source_paragraph_id')
                        or (look.get('asset_type')=='LOOK' and look.get('parent_asset_id')==speaker
                            and _individual(look) and _look_stage(look) in ('unknown',stage))):
                    continue
                if gender in ('male','female'):
                    facts.setdefault((speaker,stage),set()).add(gender)
                if (line.get('delivery')=='source' and turn.get('voice_mode')=='spoken'):
                    visible = [bindings.get(v.get('binding_ref')) for v in shot.get('visible_characters') or ()]
                    looks = {b.get('look_ref') for b in visible if b and b.get('person_ref')==speaker}
                    if len(looks)==1:
                        key = next(iter(looks))
                        asset = catalog.get(key) or {}
                        if (key and asset.get('asset_type')=='LOOK' and asset.get('parent_asset_id')==speaker
                                and _individual(asset) and _look_stage(asset) in ('unknown',stage)):
                            facts.setdefault((speaker,'look',key),set()).add(stage)


def _look_facts(project, catalog, person, evidence):
    """Fill blanks only from the speaker's own individual designs. Conflicting ages stay open."""
    owner = catalog.get(person) or {}
    if owner.get('asset_type') != 'CHARACTER' or not _individual(owner) or str(person).startswith('MEM_'):
        return None, None
    options = []
    for key, asset in catalog.items():
        if (asset.get('asset_type') != 'LOOK' or asset.get('parent_asset_id') != person
                or not _individual(asset)):
            continue
        facts = definition(asset)
        gender = _TYPED.get(str(facts.get('gender') or asset.get('gender') or '').strip().lower())
        age = _look_stage(asset)
        prompt = (project.get('asset_prompts') or {}).get(key) or {}
        prompt = prompt.get('text') if isinstance(prompt, dict) else None
        texts = (facts.get('face_description'), facts.get('description'), asset.get('description'), prompt)
        declarations = [(g, _declared_stage(text)) for text in texts
                        if (g := _declared_subject(text, owner.get('name')))]
        guesses = {g for g, _ in declarations}
        if not gender and len(guesses) == 1:
            gender = next(iter(guesses))
        stages = {a for g, a in declarations if g == gender and a}
        if age == 'unknown' and len(stages) == 1:
            age = next(iter(stages))
        options.append((key, gender, age))
    # A cited LOOK can establish the age of a flashback. Never consult the listener's LOOK.
    genders = {g for _, g, _ in options if g}
    ages = {a for _, _, a in options if a != 'unknown'}
    age = next((a for k, _, a in options if k == evidence and a != 'unknown'), None)
    if not age and len(ages)==1 and not any(k==evidence and a=='unknown' for k,_,a in options):
        age = next(iter(ages))
    return (next(iter(genders)) if len(genders)==1 else None, age)


def episode_cast(rows):
    """Fallback only for a single attested gender in the same voice/age identity."""
    facts = {}
    for row in rows:
        lines = row.get('_dialogue') or ()
        for ix,voice in enumerate(row.get('_voice_details') or ()):
            ref = voice.get('speaker_ref')
            if ix < len(lines):
                line = lines[ix]
                if (line.get('delivery')=='visual_only' or line.get('_resolved_speaker_ref') not in (None,ref)
                        or line.get('speaker_ref')!=ref or line.get('turn_ref')!=voice.get('turn_ref')):
                    continue
            gender = voice.get('gender')
            if (isinstance(ref,str) and ref.startswith('CHR_') and gender in ('female','male')
                    and voice.get('stage_id') in STAGE_LABELS and voice.get('stage_id')!='unknown'):
                key = ref + ':' + str(voice.get('stage_id'))
                facts.setdefault(key,set()).add(gender)
    return {k:next(iter(v)) for k,v in facts.items() if len(v)==1}


def for_submission(project, catalog, lines, voice_rows, audio_refs, *, episode_casting=None, series_casting=None, look_refs=None):
    """Keep saved rows/fingerprints and all references intact. Resolve only a new request's voice labels."""
    if len(lines) != len(voice_rows):
        raise ValueError('对白与声音目录数量不一致。')
    recorded = {(a['speaker_ref'], a.get('stage_id')) for a in audio_refs}
    owners = {}
    directions = project.get('video_reference_directions') or {}
    casting = directions.get('voices') if isinstance(directions, dict) else None
    casting = casting if isinstance(casting, dict) else {}
    result = []
    for line, voice in zip(lines, voice_rows):
        if voice.get('speaker_ref') != line.get('speaker_ref') or voice.get('turn_ref') != line.get('turn_ref'):
            raise ValueError('声音目录与锁定对白所属人物不一致。')
        speaker = line.get('_resolved_speaker_ref') or line.get('speaker_ref')
        if (line.get('delivery') == 'visual_only' or (speaker, None) in recorded
                or (speaker, voice.get('stage_id')) in recorded):
            result.append(voice)
            continue
        # Keep recorded profiles and original track IDs intact, including age-specific audio.
        owner = catalog.get(speaker) or {}
        cast = casting.get(speaker)
        if not isinstance(cast, dict) or not speaker:
            cast = {}
        same = speaker == line.get('speaker_ref')
        gender = _owner_gender(owner)
        if not gender and same:
            gender = voice.get('gender')
        age = voice.get('stage_id') if same else None
        if gender not in ('male', 'female'):
            gender = _TYPED.get(str(cast.get('gender')), 'unknown')
        if not age or age == 'unknown':
            age = stage_of(owner)
        if age == 'unknown' and cast.get('stage_id') in STAGE_LABELS:
            age = cast['stage_id']
        scoped = bool(same and owner.get('asset_type')=='CHARACTER' and _individual(owner)
                      and not line.get('ambiguous_visual') and not line.get('ambiguous_os')
                      and not line.get('speaker_choice') and cast.get('ensemble')!='mixed')
        current_look = (look_refs or {}).get(speaker) if scoped else None
        visual = catalog.get(current_look) or {}
        if (visual.get('parent_asset_id')!=speaker or visual.get('asset_type')!='LOOK' or not _individual(visual)
                or line.get('voice_mode')!='spoken' or line.get('delivery')!='source'):
            current_look = None
        if gender == 'unknown' or age == 'unknown':
            key = (speaker, current_look or (voice.get('evidence_ref') if same else None))
            if key not in owners:
                owners[key] = _look_facts(project, catalog, *key)
            look_gender, look_age = owners[key]
            if gender == 'unknown' and look_gender:
                gender = look_gender
            if age == 'unknown' and look_age:
                age = look_age
        if scoped and age == 'unknown' and current_look and series_casting:
            ages = series_casting.get((speaker,'look',current_look), ())
            if len(ages)==1:
                age = next(iter(ages))
        if scoped and (age=='unknown' or gender=='unknown'):
            gender_tag, age_tag = _declared_identity(owner)
            if gender=='unknown' and gender_tag:
                gender=gender_tag
            if age=='unknown' and age_tag and not any(
                    a.get('parent_asset_id')==speaker and a.get('asset_type')=='LOOK' for a in catalog.values()):
                age=age_tag
        if scoped and age in STAGE_LABELS and age!='unknown' and gender=='unknown':
            evidence = set((series_casting or {}).get((speaker,age), ()))
            local = (episode_casting or {}).get(str(speaker)+':'+age)
            if local:
                evidence.add(local)
            if len(evidence)==1:
                gender = next(iter(evidence))
        details = {**voice, 'gender': gender}
        if age != voice.get('stage_id', 'unknown'):
            details['synthesis_stage'] = age
        if cast.get('ensemble') == 'mixed':
            details['ensemble'] = 'mixed'
        result.append(details)
    return result
