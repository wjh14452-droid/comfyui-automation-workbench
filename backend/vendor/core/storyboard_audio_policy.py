"""Caller-frozen audio contract; legacy source, responses and prompts stay exact."""
VERSION = 1
TOKEN = 'H3_ACTION_AMBIENCE_ONLY_V1'
STATE_KEY = '_audio_policy_version'

SOUND_RULE = (
    'Only source-grounded, synchronized physical action sounds and story-required '
    'natural location ambience. Do not add hypothetical sounds. No music or sung '
    'audio from any source, and no added transition sound effects.'
)
DETAIL_RULE = (
    'Audio is limited to normal spoken dialogue, synchronized physical action sounds '
    'and story-required natural location ambience. No music of any kind throughout '
    'the entire clip: no background score, singing, humming, melodic whistling, '
    'instrumental music, or music from a radio, television, phone, loudspeaker or '
    'any other source. No musical or added transition sound effects. A visible '
    'musical performance or playback device must not produce music or song audio. '
    'Keep exact spoken words audible at a natural conversational pace; never rush '
    'or stretch speech to fill the clip.'
)
REQUEST_RULE = (
    'CALLER-FROZEN ACTION AND AMBIENCE ONLY CONTRACT v1 replaces ALL older '
    'exceptions for source-required singing or in-scene music. '
    + DETAIL_RULE + '\n'
    'Apply this across Chinese descriptions, English directions, summaries, '
    'continuity and every audio field. end_state.h3_director.overall_soundscape '
    'must contain 1-4 concrete English sentences listing ONLY the actual physical '
    'action sounds and story-required location ambience for this segment, not '
    'dialogue words or an invented generic soundtrack. Birds, insects, rain, wind, '
    'water or traffic are permitted only when supported by this scene. Human '
    'breathing, sobs or laughter are physical action sounds when source-grounded. '
    'Use N/A if there are no such sounds. non_diegetic_music is always N/A. '
    'Preserve ordinary source dialogue verbatim, its speaker, timing and source '
    'coordinates. If sung words are represented as source dialogue, retain those '
    'exact words in timed dialogue with ordinary spoken/recited delivery and no '
    'melody; do not delete words, rewrite lyrics, invent dialogue or skip their '
    'source interval. Preserve necessary source-grounded visual actions of a '
    'performance/device without musical audio. This user-selected delivery policy '
    'is valid and must not be repaired back to singing. Do not add an extra aesthetic '
    'review or infer a semantic PASS. The audio version is caller metadata, '
    'never a model-selected rule.'
)


V2_VERSION = 2
V2_TOKEN = 'H3_SOURCE_REQUIRED_AUDIO_V2'
V2_SOUND_RULE = (
    'Use only sounds explicitly required by the original source, or necessary '
    'synchronized sounds of its actual actions and scene. Preserve source-required '
    'in-scene singing and music from a radio, television or other playback device. '
    'Do not add background score, emotional, suspense or transition music, '
    'transition effects, hypothetical sounds or a generic ambience track.'
)
V2_DETAIL_RULE = (
    'Preserve every source dialogue word verbatim, with its original speaker and '
    'source-required delivery. Preserve singing and music from a radio, television '
    'or other in-scene source only when the original script explicitly requires '
    'them; retain required sung words and singing rather than converting them to '
    'spoken recitation. No added background score, emotional or suspense music, '
    'transition music, whooshes, chimes or other added transition effects. '
    'Footsteps, a closing door, birds and all other action or scene sounds are '
    'allowed only when explicitly present in the original script or necessary '
    'for its actual action and scene; never assume them or add a generic sound '
    'or ambience track. Keep ordinary spoken dialogue at a natural conversational '
    'pace; never rush or stretch speech to fill the clip. non_diegetic_music '
    'is always N/A.'
)
V2_REQUEST_RULE = (
    'CALLER-FROZEN SOURCE-REQUIRED AUDIO CONTRACT v2 replaces the older '
    'action-and-ambience-only v1 prohibition on source-required singing or '
    'in-scene device music. '
    + V2_DETAIL_RULE + '\n'
    'Apply this across Chinese descriptions, English directions, summaries, '
    'continuity and every audio field. end_state.h3_director.overall_soundscape '
    'must contain 1-4 concrete English sentences listing only the actual '
    'source-required action/scene sounds and explicitly required in-scene '
    'singing or device music for this segment, without repeating dialogue words '
    'or inventing a soundtrack. Use N/A when none is required. Keep required '
    'singing or playback in the corresponding timed direction; preserve any '
    'source dialogue or sung words exactly in their timed dialogue entries, '
    'with their original speaker, timing and source coordinates. Preserve '
    'source-grounded visual actions of performances and devices. Do not add an '
    'extra aesthetic review or infer a semantic PASS. The audio version is '
    'caller metadata, never a model-selected rule.'
)
V2_REQUEST_REFERENCE = (
    'Apply the CALLER-FROZEN SOURCE-REQUIRED AUDIO CONTRACT v2 in the supplied '
    'immutable Skill to every generated, audited or repaired audio field; '
    'it takes precedence over older audio clauses.'
)


def _validate_version(value, message='Unsupported caller audio policy version'):
    if type(value) is not int or value not in (VERSION, V2_VERSION):
        raise ValueError(message)
    return value


def _skill_content(context):
    # Preserve the original legacy Skill priority for policy selection.
    skill = context.get('storyboard_skill') or context.get('skill') or ''
    if isinstance(skill, dict):
        skill = skill.get('content', '')
    return skill if isinstance(skill, str) else ''


def context_audio_policy_version(context):
    """Select only caller-frozen metadata or an immutable caller Skill token."""
    content = _skill_content(context)
    tokens = [version for version, token in ((VERSION, TOKEN), (V2_VERSION, V2_TOKEN))
              if token in content]
    supplied_tokens = set(tokens)
    for key in ('storyboard_skill', 'skill'):
        value = context.get(key)
        supplied = value.get('content', '') if isinstance(value, dict) else value
        if isinstance(supplied, str):
            supplied_tokens.update(version for version, token in
                ((VERSION, TOKEN), (V2_VERSION, V2_TOKEN)) if token in supplied)
    if len(supplied_tokens) > 1:
        raise ValueError('Conflicting caller audio policy tokens')
    if 'audio_policy_version' in context:
        value = _validate_version(context['audio_policy_version'])
        if supplied_tokens and value not in supplied_tokens:
            raise ValueError('Caller audio policy marker conflicts with its frozen Skill')
        return value
    return tokens[0] if tokens else None


def detail_rule(version):
    return DETAIL_RULE if _validate_version(version) == VERSION else V2_DETAIL_RULE


def sound_rule(version):
    return SOUND_RULE if _validate_version(version) == VERSION else V2_SOUND_RULE


def request_rule(version):
    return REQUEST_RULE if _validate_version(version) == VERSION else V2_REQUEST_RULE


def enabled(context):
    return context_audio_policy_version(context) is not None


def audio_policy_version(segment):
    state = segment.get('end_state')
    if not isinstance(state, dict) or STATE_KEY not in state:
        return None
    return _validate_version(state[STATE_KEY], 'Unsupported audio policy version')


def replace_legacy_audio_clauses(text, version=VERSION):
    """Replace known caller instruction clauses, never parse or edit source prose."""
    from v2_shot_prompt import H3_STORY_SOUND_RULE
    if _validate_version(version) == V2_VERSION:
        return (text.replace(REQUEST_RULE, V2_REQUEST_RULE)
            .replace(DETAIL_RULE, V2_DETAIL_RULE)
            .replace(SOUND_RULE, V2_SOUND_RULE)
            .replace(H3_STORY_SOUND_RULE, V2_DETAIL_RULE)
            .replace('No score, background music or transition effects; scene-required singing stays in\n'
                     'timed dialogue/direction. Do not list hypothetical sounds absent from this scene.',
                     V2_SOUND_RULE)
            .replace('默认无非剧情背景音乐；只安排剧本要求的对白及有动机的同步环境音、脚步、衣料和物件声。',
                     V2_DETAIL_RULE)
            .replace('全段禁止任何来源的音乐、演唱、哼唱和乐器声，包括剧情内设备播放的音乐。'
                     '保留正常对白，仅安排剧情支持的同步动作音效和现场环境音，不凭空添加声景。',
                     V2_DETAIL_RULE)
            .replace('声音：仅源必要对白/场内表演唱歌及剧情声响，物理合理同步动作与场地环境声（受场景支持的脚步/碰撞/鸟声）。'
                     '无背景配乐、情绪/悬念/过场音乐、whoosh/chime/额外转场音效；源场内唱歌不是背景配乐。自然普通会话速度、呼吸/'
                     '可信停顿/情绪，不为塞时长加速或拖慢；连续源顺序分段，不删/改/重对白。',
                     V2_DETAIL_RULE)
            .replace('H3更强禁任何BGM/情绪悬念过场乐/whoosh/chime/额外转场音；保源场内唱歌/剧情/物理合理同步环境声，禁为时长赶/拖/删改重演。',
                     V2_DETAIL_RULE))
    return (text.replace(H3_STORY_SOUND_RULE, DETAIL_RULE)
        .replace('No score, background music or transition effects; scene-required singing stays in\n'
                 'timed dialogue/direction. Do not list hypothetical sounds absent from this scene.',
                 SOUND_RULE)
        .replace('默认无非剧情背景音乐；只安排剧本要求的对白及有动机的同步环境音、脚步、衣料和物件声。',
                 '全段禁止任何来源的音乐、演唱、哼唱和乐器声，包括剧情内设备播放的音乐。'
                 '保留正常对白，仅安排剧情支持的同步动作音效和现场环境音，不凭空添加声景。')
        .replace('声音：仅源必要对白/场内表演唱歌及剧情声响，物理合理同步动作与场地环境声（受场景支持的脚步/碰撞/鸟声）。'
                 '无背景配乐、情绪/悬念/过场音乐、whoosh/chime/额外转场音效；源场内唱歌不是背景配乐。自然普通会话速度、呼吸/'
                 '可信停顿/情绪，不为塞时长加速或拖慢；连续源顺序分段，不删/改/重对白。',
                 DETAIL_RULE)
        .replace('H3更强禁任何BGM/情绪悬念过场乐/whoosh/chime/额外转场音；保源场内唱歌/剧情/物理合理同步环境声，禁为时长赶/拖/删改重演。',
                 DETAIL_RULE))


def prepare_system(system, context):
    version = context_audio_policy_version(context)
    return replace_legacy_audio_clauses(system, version) if version is not None else system


def replace_prompt_audio_clauses(text, version):
    """Replace caller prompt clauses while preserving exact tagged dialogue."""
    import re
    parts = re.split(r'(<d>.*?</d>)', text, flags=re.DOTALL)
    return ''.join(part if index % 2 else replace_legacy_audio_clauses(part, version)
                   for index, part in enumerate(parts))


def bind(segment, context):
    """Stamp only a derived segment, preserving the original provider response."""
    if not isinstance(segment, dict) or not isinstance(segment.get('end_state'), dict):
        return segment
    state = segment['end_state']
    version = context_audio_policy_version(context)
    if version is not None:
        return {**segment, 'end_state': {**state, STATE_KEY: version}}
    if STATE_KEY not in state:
        return segment
    state = dict(state)
    state.pop(STATE_KEY)
    return {**segment, 'end_state': state}


def upgrade_skill(content, version=VERSION):
    """For an explicitly NEW immutable Skill revision only."""
    if _validate_version(version) == V2_VERSION:
        content = replace_legacy_audio_clauses(content, version).replace(TOKEN, V2_TOKEN)
        if V2_TOKEN not in content:
            content += '\n\n' + V2_TOKEN
        if V2_REQUEST_RULE not in content:
            content += '\n' + V2_REQUEST_RULE + '\n'
        return content
    content = replace_legacy_audio_clauses(content)
    if TOKEN not in content:
        content += '\n\n' + TOKEN + '\n' + REQUEST_RULE + '\n'
    return content
