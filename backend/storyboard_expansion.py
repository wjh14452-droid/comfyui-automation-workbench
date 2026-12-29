"""Locked storyboard plans and per-segment prompt expansion; no semantic review."""
import copy
from hashlib import sha256
import json
import re
from . import native, visual_style, shot_text_literals
from .response_json import decode_response
from .snapshot_copy import copy_data

from .shot_sound_rules import AMBIENCE_SCHEMA, EXPANSION as SOUND_EXPANSION

PLAN_CONTRACT = 'R52_LOCKED_STORYBOARD_PLAN_V1'
EXPANSION_CONTRACT = 'R52_VIDEO_PROMPT_EXPANSION_V1'
RESPONSE_CONTRACT = 'R52_VIDEO_PROMPT_RESPONSE_V2'
TRANSLATED_RESPONSE_CONTRACT = 'R52_VIDEO_PROMPT_RESPONSE_V3'
LEGACY_RESPONSE_CONTRACT = 'R52_VIDEO_PROMPT_RESPONSE_V1'
INPUT_CONTRACT = 'R52_VIDEO_SHARED_CONTEXT_V1'
SHARED_FIELDS = ('bindings','dialogue','appearance_candidates','locked_appearance_descriptions')
REQUEST_ONLY_FIELDS = {
    'staging_checks',
    'local_attire_shots','local_attire_periods',
    'shot_identity_scope', 'shot_text_directory', '_shot_text_mask_directory', 'text_shot_candidates',
    'cross_text_candidates', 'cross_text_context', '_cross_text_local', '_cross_text_dependencies',
    '_locked_cross_text_choices', '_locked_text_shot_choices', 'repair_shot_keys',
    'required_visual_actions', 'english_action_input_sha256', 'english_metadata_candidates',
}

# Only screen out explicit control conflicts in optional elaboration. The
# source-owned directing plan, dialogue, and reference selections are untouched.
_OPTIONAL_TRANSITION = re.compile(
    r"\b(?:cut(?:s|ting)?|jump[- ]cut|switch(?:es|ing)?|transition(?:s|ing)?|dissolve|fade)"
    r"\s+(?:(?:away|back)\s+)?(?:to|into)\b"
    r"|\b(?:switch|change|move|shift|relocate)\s+(?:the\s+)?(?:scene|setting|location|action|shot)\b"
    r"|\b(?:new|different|another)\s+(?:room|location|setting|scene|shot)\b"
    r"|切(?:换|镜|到|至)|跳切|另一个(?:房间|场景|地点)|改(?:到|为)(?:白天|黑夜|夜晚|凌晨)",
    re.I)
_OPTIONAL_TIME = re.compile(
    r"\b(?:at|by|after|before)\s+(?:daybreak|dawn|sunrise|noon|sunset|dusk|nightfall|midnight|night)\b"
    r"|\b(?:daytime|daylight|nighttime|midnight|sunlight|moonlight)\b"
    r"|\b(?:in|during)\s+the\s+(?:morning|afternoon|evening|night)\b"
    r"|\b(?:day|night)\s+(?:scene|lighting|interior|exterior)\b"
    r"|\bfrom\s+(?:day|dawn|morning|noon|evening|dusk|night)\s+to\s+"
    r"(?:day|dawn|morning|noon|evening|dusk|night)\b"
    r"|\b(?:change|switch|shift|jump)\s+to\s+(?:night|day|morning|evening|dusk|dawn)\b"
    r"|白天|日间|深夜|夜晚|夜间|黑夜|正午|黎明|凌晨|月光|日光", re.I)
_OPTIONAL_OVERLAY = re.compile(
    r"\b(?:overlaid|overlay|burned[- ]in|on[- ]screen|editorial|corner)\s+"
    r"(?:text|captions?|subtitles?|name cards?|titles?|logos?|watermarks?)\b"
    r"|\b(?:add|insert|overlay|superimpose|include|display|render|show|use|put)\s+"
    r"(?:(?:a|the|some|small|large|visible|English|Chinese|translated|new)\s+)*"
    r"(?:subtitles?|watermarks?)\b"
    r"|\b(?:subtitles?|watermark|name card|caption)\s+(?:appears?|pops? up|fades? in|in the (?:top|upper|bottom|lower)[- ](?:left|right))\b"
    r"|\b(?:add|insert|overlay|superimpose)\s+(?:an?\s+|the\s+)?(?:caption|title card|name card)\b"
    r"|角落(?:文字|字幕|水印)|角标|叠(?:加|放)字幕|加(?:上|入)?(?:字幕|水印)|弹出字幕",
    re.I)
_OPTIONAL_MUSIC = re.compile(
    r"\b(?:add|insert|play|overlay|include|introduce|use|start)\s+"
    r"(?:(?:an?|the|some|soft|quiet|background|dramatic|orchestral|instrumental|ambient|original)\s+)*"
    r"(?:music|songs?|singing|vocal humming|soundtrack|musical score|orchestral score|bgm)\b"
    r"|\b(?:music|songs?|soundtrack|score|choir|bgm)\s+"
    r"(?:(?:softly|quietly|gently|briefly)\s+)*(?:plays?|sing[sz]?|starts?|swells?|rises?|comes on|fades? in|fills? the)\b"
    r"|\b(?:background music|musical score|orchestral score|choir singing|vocal humming)\b"
    r"|\b(?:music|songs?|soundtrack|singing)\s+(?:in the background|on (?:the|a) (?:radio|phone|speaker))\b"
    r"|\b(?:sings?|singing)\s+(?:a\s+(?:song|tune|melody)|softly|gently|quietly)\b"
    r"|\b(?:hums?|humming)\s+a\s+(?:song|tune|melody)\b|\b(?:he|she|they|the singer)\s+hums?\b"
    r"|加入(?:背景音乐|配乐|歌声)|播放(?:音乐|歌曲|配乐)|响起(?:音乐|歌曲|歌声|配乐)|开始(?:唱歌|哼唱)",
    re.I)
_OPTIONAL_CONTROL_TAG = re.compile(r"<\s*/?\s*(?:scenetrans|cutoff|picture\s+\d+|subject\s+\d+)\s*>", re.I)
_SUMMARY_FALLBACK = '[reference generation] Follow the locked directing plan.'
_BINDING_TOKEN = re.compile(r'(?<![A-Za-z0-9_])BIND_[A-Za-z0-9_]+')
_DUPLICATE_OFFSCREEN = re.compile(
    r"(?P<gaze>\b(?:gaze|eyes|looks?|glances?)\b[^,.!?;\r\n]{0,70}?\b(?:towards?|at)\s+)"
    r"(BIND_[A-Za-z0-9_]+),\s+who\s+(?:remains|is)\s+OFFSCREEN\(([A-Za-z0-9_]+)\)", re.I)


_TIME_PREFIXES={'day':'Day, ', 'night':'Night, '}
_ENGLISH_TIME_OPENER=re.compile(
    r'^\s*(?:at\s+(?:night|midnight|daybreak|dawn)|'
    r'(?:in|during)\s+(?:(?:the\s+|broad\s+)?(?:daylight|daytime|morning|afternoon|night))'
    r'|(?:daytime|nighttime))\b', re.I)


def _time_prefix_pattern(timing):
    return r'^\s*'+_TIME_PREFIXES[timing]+r'\S'


def _time_of_direction(text):
    from .scene_reference_integrity import shot_time
    timing=shot_time(text)
    if timing:return timing
    opening=_ENGLISH_TIME_OPENER.match(text or '')
    if opening:
        phrase=opening[0].casefold()
        return 'night' if 'night' in phrase else 'day'
    return None


def shot_identity_scope(shot):
    from .storyboard_source_bindings import binding_mentions
    _, offscreen = binding_mentions(shot.get('director_plan'))
    visible = {item['binding_ref'] for item in shot.get('visible_characters', []) if item.get('binding_ref')}
    scope={'visible_bindings': sorted(visible), 'offscreen_markers': ['OFFSCREEN('+ref+')' for ref in sorted(offscreen)]}
    timing=_time_of_direction(shot.get('director_plan'))
    if timing:scope['locked_time_of_day']=timing
    return scope


def _normalize_explicit_duplicate(value, shot, identities):
    """Remove only a redundant alias explicitly equated to a locked offscreen marker."""
    scope = shot_identity_scope(shot)
    visible = set(scope['visible_bindings'])
    visible_people = {identities.get(ref, ref) for ref in visible}
    markers = set(scope['offscreen_markers'])
    removed = []

    def replace(match):
        gaze, binding, person = match.groups()
        marker = 'OFFSCREEN('+person+')'
        identity = identities.get(binding)
        if (binding in visible or not identity or identity in visible_people
                or identity != identities.get(person, person) or marker not in markers):
            return match.group(0)
        removed.append(binding)
        return gaze+marker

    normalized = _DUPLICATE_OFFSCREEN.sub(replace, value)
    if not removed or validate_translation(normalized, shot):
        return value, []
    return normalized, sorted(set(removed))



# A bare wardrobe binding in an English direction normally places its image on
# camera. Handle each occurrence independently so a later visible use survives.
_OUTSIDE = r'(?:off[- ]?(?:screen|camera)|out(?:side)?\s+(?:of\s+)?(?:the\s+)?(?:frame|shot)|no longer in (?:the )?frame)'
_OFFSCREEN_DESCRIPTION = re.compile(r'^\s+(?:(?:is|stays?|remains?)\s+(?:entirely\s+)?'+_OUTSIDE+r'\b|(?:is\s+)?(?:mentioned|referred to)\s+(?:only|in dialogue)\b)', re.I)
_OFFSCREEN_AUDIO = re.compile(r"^['’]s\s+(?:voice|words|utterance|speech|line)\b[^.,;!?]{0,65}?\b(?:from\s+)?off[- ]?(?:screen|camera)\b",re.I)
_HEARD_OFFSCREEN = re.compile(
    r"^\s+(?:is|are|can be)\s+(?:only\s+)?heard\s+"
    r"(?:(?:gasping|crying out|laughing|shouting|speaking|cheering|murmuring|whispering)\s+)?"
    r"(?:(?:from|in)\s+(?:the\s+)?)?off[- ]?(?:screen|camera)\b", re.I)
_MENTION = re.compile(r'\b(?:mentions?|mentioning|refers? to|referring to|think(?:s|ing)? (?:of|about)|talk(?:s|ing)? about)\s+$',re.I)
_RELATION = re.compile(r'\b(?:look(?:s|ing)?|glanc(?:es?|ing)|gaz(?:es?|ing)|gaze|eyes|lean|stares?)\s+(?:directly\s+)?(?:towards?|at|on)\s+$|\b(?:to the |slightly to (?:the )?)?(?:right|left) of\s+$',re.I)
_RELATION_END = re.compile(r'^(?:\s+(?:off to the (?:upper |lower )?(?:left|right)|and holds? (?:that|the) gaze))?\s*(?:[.,;!?]|$)',re.I)
# A gaze or a state reference does not itself add a subject to a locked shot.
# A partial on-camera appearance and a physical entrance must still be validated.
_PASSIVE_GAZE = re.compile(
    r'\b(?:(?:look(?:s|ing)?|glanc(?:es?|ing)|gaz(?:es?|ing)|star(?:es?|ing)|fac(?:es?|ing))'
    r'(?:\s+(?:calmly|directly|down|up|across|back|briefly|slightly|steadily|intently)){0,3}'
    r'(?:\s+(?:towards?|at))?|(?:gaze|eyes|attention|expression|glare)(?:\s+fixed)?\s+(?:towards?|on|at))\s+$', re.I)
_PASSIVE_TAIL = re.compile(
    r'^(?:\s+(?:off[- ]?(?:screen|camera)|(?:on|at|to) (?:the |frame )?(?:left|right)))?'
    r'(?:\s+(?:and (?:responds?|answers?|continues?|holds?)|without turning|with a (?:calm|steady|cold))\b|\s*[,;.!?]|\s*$)',re.I)
_BODY_HELD_OUTSIDE = re.compile(
    r'\b(?:hand|fingers?|grip)\b[^.!?;]{0,38}\b(?:outside (?:the )?frame|out of (?:the )?frame)'
    r'[^.!?;]{0,40}\b(?:holding|gripping|supporting|clasping)\s+$',re.I)
_VISUAL_CHANGE = re.compile(
    r'\b(?:visible|in (?:the )?frame|in view|on[- ]?screen|enters?|appears?|steps?|approaches?|'
    r'walks?|runs?|crosses|reaches|moves|nods?|grabs?|turns?|whose|who)\b',re.I)


def _passive_reference(before, after, shot, markers):
    clause = re.split(r'[.!?;]',after,1)[0]
    if _VISUAL_CHANGE.search(clause):
        return False
    if _PASSIVE_GAZE.search(before) and _PASSIVE_TAIL.match(after):
        return bool(markers or len(shot.get('visible_characters',()))==1 or
                    re.match(r'^\s+off[- ]?(screen|camera)\b',after,re.I))
    source=shot.get('director_plan','')
    if (len(shot.get('visible_characters',()))==1 and re.search(r'只拍一人|只拍他|只拍她|仅.+入镜',source)
            and re.search(r'接触.{0,5}(?:不变|保持|未变)',source)
            and re.search(r'\bcontact with\s+$',before,re.I)
            and re.match(r'^\s+(?:remains?|stays?) unchanged\b',after,re.I)):
        return True
    if markers and _BODY_HELD_OUTSIDE.search(before) and re.match(r"^['’]s (?:hand|wrist|arm)\b",after,re.I):
        return True
    return False


_VISIBLE_CONTINUATION = re.compile(r'^\s*,?\s*(?:who|whose|with (?:his|her|their)|(?:and|but) (?:is |then |steps?|enters?|appears?))\b',re.I)

def _reference_role(value, match, shot):
    before, after = value[:match.start()], value[match.end():]
    if before.endswith('OFFSCREEN('):
        return None
    # Partial visibility (e.g. a hand in frame) and a subsequent entrance
    # cannot be normalized as an entirely off-camera identity.
    clause = re.split(r'[.!?;]', after, maxsplit=1)[0]
    if re.search(r'\b(?:except|apart from|enters?|re-?enters?|comes? into view|visible (?:hand|shoulder|back|reflection)|(?:hand|shoulder|back|reflection) (?:is |remains? )?visible)\b',clause,re.I):
        return None
    if _HEARD_OFFSCREEN.match(after) and not re.search(
            r'\b(?:in (?:the )?frame|seen|visible|on[- ]?screen|appears?|steps?|moves?|walks?|runs?|shown|framed)\b',clause,re.I):
        return 'heard'
    if _OFFSCREEN_DESCRIPTION.match(after) or _OFFSCREEN_AUDIO.match(after):
        return 'offscreen'
    if _VISIBLE_CONTINUATION.match(after):
        return None
    if _MENTION.search(before) and _RELATION_END.match(after):
        return 'mentioned'
    if ('画外' in (shot.get('director_plan') or '') and
            _RELATION.search(before) and _RELATION_END.match(after)):
        return 'target'
    return None


def _normalize_nonvisual(value, shot, identities):
    from .storyboard_source_bindings import binding_mentions
    scope = shot_identity_scope(shot)
    visible = set(scope['visible_bindings'])
    visible_people = {identities.get(ref, ref) for ref in visible}
    _, offscreen = binding_mentions(shot.get('director_plan'))
    changes = []
    def replace(match):
        ref = match.group()
        role = _reference_role(value, match, shot)
        person = identities.get(ref)
        if not person or ref in visible or person in visible_people or value[:match.start()].endswith('OFFSCREEN('):
            return ref
        markers = [key for key in offscreen if identities.get(key,key) == person]
        if not role and not _passive_reference(value[:match.start()], value[match.end():], shot, markers):
            return ref
        # A group heard from outside the frame may be replaced only by its
        # unique, already issued sound source. Never infer a new speaker.
        if len(markers) > 1 or (role == 'heard' and not markers):
            return ref
        changes.append(ref)
        if markers:
            return 'OFFSCREEN('+markers[0]+')'
        return 'the person mentioned' if role == 'mentioned' else 'the off-camera person'
    # A borrowed layer may be visible without its owner. Collapse only a
    # possessive modifier on an already-worn item in the locked composition.
    # A giver reaching in, an ownership cue, a handoff or an unknown ID is
    # not a modifier we can resolve locally.
    plan=shot.get('director_plan') or ''
    if ('shoulder' in value.lower() and visible and
            re.search(r'(?:肩上|肩头|肩披|披着?|披上)(?:的|那件)?(?:大衣|外套|披风|斗篷|披肩|夹克|毛毯)',plan)
            and not re.search(r'的(?:大衣|外套|披风|斗篷|披肩|夹克|毛毯)|交给|递给|接过|亲手|刚刚披|正披|替.{0,12}披',plan)):
        def owner(match):
            ref,noun=match.groups()
            who=identities.get(ref)
            if (not who or ref in visible or who in visible_people or ref in plan
                    or any(identities.get(key,key)==who for key in offscreen)):
                return match.group()
            chinese={'overcoat':('大衣','外套'),'coat':('大衣','外套'),'jacket':('夹克','外套'),
                     'cloak':('斗篷','披风'),'cape':('斗篷','披风'),'shawl':('披肩',),'blanket':('毛毯',)}
            if not any(item in plan for item in chinese[noun.lower()]):return match.group()
            clause=re.split(r'[.!?;]',value[:match.start()])[-1]
            if not (set(_BINDING_TOKEN.findall(clause)) & visible):return match.group()
            changes.append(ref)
            return 'the '+noun
        value=re.sub(r"(?<=with )(BIND_[A-Za-z0-9_]+)['’]s (overcoat|coat|jacket|cloak|cape|shawl|blanket)"
                     r"(?= (?:still )?(?:draped )?(?:over|around|on) (?:his|her|their) shoulders?\s*[,.;!?])",owner,value)
    # A completed departure, explicitly locked as offscreen, describes the
    # absence of these people. "leave" / "are leaving" must remain visible.
    if offscreen:
        def departed(match):
            refs=match.group(1).split(' and ')
            replacements=[]
            for ref in refs:
                person=identities.get(ref)
                markers=[key for key in offscreen if identities.get(key,key)==person]
                if not person or person in visible_people or len(markers)!=1:
                    return match.group()
                replacements.append('OFFSCREEN('+markers[0]+')')
            if len(set(replacements))!=len(refs):return match.group()
            changes.extend(refs)
            return ' and '.join(replacements)
        value=re.sub(r'(?<![\w(])(BIND_[A-Za-z0-9_]+(?: and BIND_[A-Za-z0-9_]+)?)'
                     r'(?= (?:has|have) (?:already )?(?:left|exited) (?:the )?(?:frame|shot|view)\s*(?:[.;!?]|$))',
                     departed,value)
    # A locked anonymous background pair can continue an existing action
    # without importing two extra foreground portraits from a wider view.
    if re.search(r'背景(?:中|里)?(?:的)?(?:两人|二人|两个人).{0,14}(?:争吵|争执|吵架)',shot.get('director_plan','')):
        def pair(match):
            a,b=match.groups()
            persons={identities.get(a), identities.get(b)}
            if (None in persons or len(persons)!=2 or persons & visible_people or
                    any(identities.get(k,k) in persons for k in offscreen)):
                return match.group()
            changes.extend((a,b))
            return 'the two people'
        value=re.sub(r'\b(BIND_[a-zA-Z0-9_]+) and (BIND_[a-zA-Z0-9_]+)(?= (?:continue|keep) arguing [^.;!?]{0,65}\bbackground\b)',pair,value)
    normalized = _BINDING_TOKEN.sub(replace, value)
    return normalized, sorted(set(changes))


def _translated_scope(value, shot):
    from .storyboard_source_bindings import binding_mentions
    refs, markers = binding_mentions(value)
    # A required actor who is only named in dialogue or expressly outside the
    # frame has no visible occurrence. Keep unissued refs for error reporting.
    required = set(shot_identity_scope(shot)['visible_bindings'])
    for ref in required & refs:
        uses = [m for m in _BINDING_TOKEN.finditer(value) if m.group()==ref and not value[:m.start()].endswith('OFFSCREEN(')]
        if uses and all(_reference_role(value,m,shot) in ('mentioned','offscreen','heard') for m in uses):
            refs.remove(ref)
    return refs, markers


def coverage_status(coverage):
    requested = set(coverage.get('requested_segment_ids') or ())
    applied = set(coverage.get('applied_segment_ids') or ())
    complete = bool(requested and requested == applied and not coverage.get('missing_segment_ids')
                    and not coverage.get('stale_segment_ids') and not coverage.get('stream_incomplete'))
    return complete


def public_stage(job):
    stage = job.get('stage')
    if job.get('kind') == 'video_prompts' and job.get('status') == 'SUCCEEDED' and stage in ('completed','expansion_partial','expansion_complete_with_notes'):
        coverage = job.get('expansion_coverage') or {}
        if coverage_status(coverage):
            return 'expansion_complete_with_notes' if coverage.get('issues') or coverage.get('warnings') else 'completed'
    return stage


def separate_notes(coverage):
    warnings = list(coverage.get('warnings', []))
    blockers = []
    for issue in coverage.get('issues', []):
        if issue.get('code') in ('CONFLICTING_OPTIONAL_PROSE','UNKNOWN_OPTIONAL_BINDING'):
            warnings.append(issue)
        else:
            blockers.append(issue)
    coverage.update(issues=blockers, warnings=warnings, complete=coverage_status(coverage))


def add_repair_feedback(request, previous, project=None):
    rows = {item['segment_id']: item for item in request['payload']['segments']}
    feedback = []
    for issue in (previous.get('expansion_coverage') or {}).get('issues', []):
        code = issue.get('code')
        sid = issue.get('segment_id')
        if sid not in rows or code not in (
                'TRANSLATION_BINDING_SCOPE', 'TRANSLATION_OFFSCREEN_SCOPE',
                'TRANSLATION_RESERVED_TAG', 'TRANSLATION_MISSING', 'UNAUTHORIZED_DIALOGUE_MARKUP',
                'TRANSLATION_TIME_OF_DAY', 'TRANSLATION_TIME_PREFIX', 'TRANSLATION_SOURCE_BINDING_SCOPE',
                'INVALID_SEGMENT_FIELDS', 'INVALID_SHOTS', 'DUPLICATE_SEGMENT_ID',
                'NON_ENGLISH_VISUAL_ACTION','UNISSUED_SHOT_TEXT','SPOKEN_SHOT_TEXT'):
            continue
        detail = {'segment_id': sid, 'code': code}
        for key in ('shot_index', 'missing_bindings', 'unknown_bindings', 'missing_offscreen', 'unexpected_offscreen',
                    'expected_time_of_day', 'actual_time_of_day', 'detail', 'unknown_text_tokens'):
            if key in issue:
                detail[key] = copy.deepcopy(issue[key])
        feedback.append(detail)
    if project is not None and request.get('shot_authority_contract')==shot_text_literals.CONTRACT:
        contexts=request_contexts(request,project)
        old_rows=_receipt_rows(previous,contexts,requested_rows=rows)
        identities=_expansion_identities(request)
        retained={}; notes={}; current_feedback={}
        prior_cross_choices=_prior_cross_choices(previous)
        for sid,row in old_rows.items():
            entry=rows[sid]
            sources=entry['plan']['shots']
            old_shots=_ordered_shots(row.get('shots'),len(sources),TRANSLATED_RESPONSE_CONTRACT)
            if not old_shots:continue
            choice_spec=entry.get('text_shot_candidates') or {}
            try:
                fixed_directory=shot_text_literals.select_directory(entry.get('shot_text_directory',{}),choice_spec,row.get('text_shot_choices',{}))
            except ValueError:
                continue
            cross_spec=entry.get('_cross_text_dependencies') or entry.get('cross_text_candidates') or {}
            cross_selected={key:value for key,value in prior_cross_choices.items() if key in cross_spec}
            try:
                fixed_directory,_=shot_text_literals.select_cross_directory(fixed_directory,entry.get('_cross_text_local') or {},cross_spec,cross_selected,sid)
            except (ValueError,KeyError,TypeError):continue
            valid={};bad=[]; current_feedback[sid]=[]
            for idx, (old,source) in enumerate(zip(old_shots,sources),1):
                key=str(idx)
                direction,errors,details,_=_owned_shot(old['video_direction'],source,
                    fixed_directory.get(key,[]),
                    require_time_prefix=bool(request.get('expansion_time_prefix')),identities=identities)
                if errors:
                    bad.append(key)
                    for code in errors:
                        issue={'segment_id':sid,'shot_index':idx,'code':code}
                        if code=='TRANSLATION_BINDING_SCOPE':
                            issue.update({k:details[k] for k in ('missing_bindings','unknown_bindings')})
                        if code=='TRANSLATION_OFFSCREEN_SCOPE':
                            issue['unexpected_offscreen']=details['unexpected_offscreen']
                        if code=='UNISSUED_SHOT_TEXT':issue['unknown_text_tokens']=details['unknown_text_tokens']
                        if code=='NON_ENGLISH_VISUAL_ACTION':
                            issue['detail']='Use English for all action; keep physical lettering only via issued placeholders.'
                        if code=='SPOKEN_SHOT_TEXT':issue['detail']='Show the lettering silently on its carrier; do not have anyone read it aloud.'
                        if code in ('TRANSLATION_TIME_OF_DAY','TRANSLATION_TIME_PREFIX'):
                            issue['expected_time_of_day']=_time_of_direction(source.get('director_plan'))
                        current_feedback[sid].append(issue)
                else:valid[key]=direction
            if bad and valid:
                retained[sid]=valid
                notes[sid]={k:row[k] for k in ('summary','overall_soundscape') if isinstance(row.get(k),str)}
                if choice_spec:
                    entry['_locked_text_shot_choices']=copy.deepcopy(row['text_shot_choices'])
                    notes[sid]['text_shot_choices']=copy.deepcopy(row['text_shot_choices'])
                if cross_spec:
                    entry['_locked_cross_text_choices']=copy.deepcopy(cross_selected)
                    notes[sid]['cross_text_choices']=copy.deepcopy(cross_selected)
                entry['repair_shot_keys']=bad
        feedback=[i for i in feedback if i['segment_id'] not in current_feedback]
        feedback.extend(i for issues in current_feedback.values() for i in issues)
        if retained:
            request['_retained_expansion_shots']=retained
            request['_retained_expansion_notes']=notes
            request['response_format']['json_schema']['schema']=_expansion_schema(
                request['payload']['episode_id'],request['payload']['segments'])
            # Output fields are issued at transport time, after paging and
            # retained-shot selection. The saved plan remains immutable.

    if feedback:
        request['payload']['previous_expansion_issues'] = feedback
        request['system'] += (
            ' For this repair, resolve every previous_expansion_issues entry for the indicated segment and shot. '
            'Use its current shot_identity_scope as authority for cast and locked_time_of_day. Correct only those requested segments, '
            'preserve their locked actions and untouched shots, and return only the shot keys required by the current schema. '
            'A diagnostic identifier is evidence of an error; output only identifiers allowed by the current scope.')


def _expansion_identities(request):
    return {row['binding_ref']:row['person_ref']
            for row in request.get('payload',{}).get('shared_context_entries',[])
            if row.get('binding_ref') and row.get('person_ref')}


def _with_verified_rows(received, request, corrections=None):
    """Deduplicate only identical, ordinal-keyed shot records; never guess a list position."""
    held=request.get('_accepted_expansion_rows') or {}
    if request.get('shot_authority_contract')==shot_text_literals.CONTRACT:
        issued={row['segment_id'] for row in request.get('payload',{}).get('segments',())}
        seen={}; distinct=[]
        for row in received:
            sid=row.get('segment_id') if isinstance(row,dict) else None
            if isinstance(sid,str) and sid in issued and sid not in held and isinstance(row.get('shots'),dict):
                if sid not in seen:
                    seen[sid]=row
                elif (row==seen[sid] and
                        json.dumps(row,sort_keys=True)==json.dumps(seen[sid],sort_keys=True)):
                    if corrections is not None:
                        corrections.append({'code':'IDENTICAL_SEGMENT_ECHO','segment_id':sid})
                    continue
            distinct.append(row)
        received=distinct
    if not held:return received
    if any(isinstance(r,dict) and isinstance(r.get('segment_id'),str) and r['segment_id'] in held for r in received):
        raise ValueError('返修覆盖了未发放的已核验片段，未写入。')
    return [*received,*held.values()]


def scoped_expansion_retry(project, source):
    """Narrow the provider request, never the original exact coverage check."""
    old=source.get('request') or {}
    if (source.get('kind')!='video_prompts' or source.get('status')!='FAILED'
            or source.get('stage')!='response_format' or not source.get('raw')
            or old.get('shot_authority_contract')!=shot_text_literals.CONTRACT
            or old.get('response_contract')!=TRANSLATED_RESPONSE_CONTRACT
            or not inputs_current(project,source)):
        return None
    eid=source['episode_id'];ids=source['segment_ids']
    fresh=request(project,eid,ids)
    by_id={r['segment_id']:r for r in fresh['payload']['segments']}
    original=_receipt_rows(source,request_contexts(fresh,project),requested_rows=by_id)
    if not original:return None
    checked=revalidate_expansion_receipt(project,source,ids)
    if not checked or set(checked['segments'])==set(ids):return None
    # Cross-segment lettering is one choice, not two independent batches.
    related={k for sid,item in by_id.items() if sid not in checked['segments']
             for k in (item.get('_cross_text_dependencies') or item.get('cross_text_candidates') or {})}
    held={sid:original[sid] for sid in checked['segments'] if sid in original and
          not related.intersection(by_id[sid].get('_cross_text_dependencies') or by_id[sid].get('cross_text_candidates') or {})}
    add_repair_feedback(fresh,source,project)
    if held:
        fresh['_accepted_expansion_rows']=held
    issued=[item for sid,item in by_id.items() if sid not in held]
    if not issued:return None
    fresh['payload']['previous_expansion_issues']=[i for i in fresh['payload'].get('previous_expansion_issues',[])
                                                     if i['segment_id'] not in held]
    fresh['response_format']['json_schema']['schema']=_expansion_schema(eid,issued)
    fresh['system']+=(' Return only the issued segments and shot keys. Their original numbers are fixed. '
        'Do not repeat the action of a neighboring shot. Translate each supplied director_plan in sequence, '
        'including the start and end phase of every movement. Preserve attempted actions as attempts; show physical contact only where the locked shot specifies it. '
        'Keep a listener visibly in frame if the plan assigns a visible reaction. Never substitute a different actor.')
    return fresh


def _receipt_rows(previous, contexts, *, requested_rows):
    # Never graft stale results or recast a prior request onto a changed plan.
    old=previous.get('request') or {}
    if old.get('response_contract') != TRANSLATED_RESPONSE_CONTRACT:return {}
    try:
        obj, _ = decode_response(previous.get('raw') or '')
    except (ValueError, TypeError):
        return {}
    if not isinstance(obj,dict) or set(obj)!={'episode_id','segments'} or obj['episode_id']!=previous.get('episode_id') or not isinstance(obj['segments'],list):
        return {}
    stamps=previous.get('expansion_input_sha256') or {}
    issued={row['segment_id']:row for row in old.get('payload',{}).get('segments',[]) if isinstance(row,dict) and isinstance(row.get('segment_id'),str)}
    held=old.get('_retained_expansion_shots') or {}
    groups={}
    for row in _with_verified_rows(obj['segments'],old):
        if not isinstance(row,dict) or not isinstance(row.get('segment_id'),str):continue
        sid=row['segment_id']
        groups.setdefault(sid,[]).append(row)
    out={}
    for sid,group in groups.items():
        if len(group)!=1 or sid not in contexts or sid not in issued:continue
        context=contexts[sid]
        if stamps.get(sid) not in _context_fingerprints(context, lazy=True):continue
        if issued[sid].get('english_metadata_candidates', {}) != requested_rows[sid].get('english_metadata_candidates', {}):continue
        if (issued[sid].get('_cross_text_dependencies',{}) != requested_rows[sid].get('_cross_text_dependencies',{}) or issued[sid].get('_cross_text_local',{}) != requested_rows[sid].get('_cross_text_local',{})):continue
        if (issued[sid].get('shot_text_directory',{}) != requested_rows[sid].get('shot_text_directory',{}) or
                issued[sid].get('_shot_text_mask_directory',issued[sid].get('shot_text_directory',{})) != requested_rows[sid].get('_shot_text_mask_directory',requested_rows[sid].get('shot_text_directory',{})) or
                issued[sid].get('text_shot_candidates',{}) != requested_rows[sid].get('text_shot_candidates',{})):continue
        prev_action=issued[sid].get('english_action_input_sha256')
        if prev_action and prev_action!=requested_rows[sid].get('english_action_input_sha256'):continue
        needed=issued[sid].get('repair_shot_keys')
        row=group[0]
        if needed:
            sent=row.get('shots')
            if not isinstance(sent,dict) or set(sent)!=set(needed) or set(held.get(sid,{}))&set(sent):
                continue
            if set(row)!={'segment_id','shots'} | ({'english_metadata'} if issued[sid].get('english_metadata_candidates') else set()):continue
            notes=(old.get('_retained_expansion_notes') or {}).get(sid,{})
            row={**row,'shots':{**held.get(sid,{}),**sent},**notes}
        out[sid]=row
    return out


def _prior_cross_choices(previous):
    """Recover choices only when all appearances in one receipt agree."""
    try: obj,_=decode_response(previous.get('raw') or '')
    except (ValueError,TypeError):return {}
    if (not isinstance(obj,dict) or obj.get('episode_id')!=previous.get('episode_id')
            or not isinstance(obj.get('segments'),list)):return {}
    entries={item['segment_id']:item for item in (previous.get('request') or {}).get('payload',{}).get('segments',[])}
    values={}
    for row in obj['segments']:
        if isinstance(row,dict) and isinstance(row.get('segment_id'),str):
            issued=entries.get(row['segment_id'],{}).get('cross_text_candidates') or {}
            if not isinstance(row.get('cross_text_choices'),dict):continue
            for key,value in row['cross_text_choices'].items():
                if isinstance(value,str) and value in issued.get(key,()):values.setdefault(key,set()).add(value)
    for entry in entries.values():
        for key,value in (entry.get('_locked_cross_text_choices') or {}).items():
            if isinstance(value,str):values.setdefault(key,set()).add(value)
    return {key:next(iter(v)) for key,v in values.items() if len(v)==1}


def revalidate_expansion_receipt(project, previous, missing):
    eid=previous.get('episode_id')
    ids=[sid for sid in missing if sid in (previous.get('expansion_input_sha256') or {})]
    if not ids or not plan_current(project,eid):return None
    fresh=request(project,eid,ids)
    contexts=request_contexts(fresh,project)
    rows={row['segment_id']:row for row in fresh['payload']['segments']}
    found=_receipt_rows(previous,contexts,requested_rows=rows)
    if not found:return None
    prior=_prior_cross_choices(previous)
    for sid,row in found.items():
        issued=rows[sid].get('cross_text_candidates') or {}
        selected={key:prior[key] for key in issued if key in prior and prior[key] in issued[key]}
        found[sid]={key:value for key,value in row.items() if key!='cross_text_choices'}
        if selected:found[sid]['cross_text_choices']=selected
    return parse({'episode_id':eid,'segments':list(found.values())},eid,ids,project,
                 response_contract=TRANSLATED_RESPONSE_CONTRACT,request=fresh)


def _scope_visual_context(item, payload, shots):
    """Continuity is context about this cast, never permission to add an actor."""
    if not shots or any(not isinstance(shot.get('visible_characters'),list) for shot in shots):
        return
    visible={r.get('binding_ref') for shot in shots for r in shot['visible_characters']}
    shared=payload.get('shared_context_entries',())
    indexes=item.get('bindings_refs',())
    if any(type(i) is not int or not 0<=i<len(shared) for i in indexes):
        return
    bindings=item.get('bindings') or [shared[i] for i in indexes]
    owners={b.get('binding_ref'):b.get('person_ref') for b in bindings}
    if not all(owners.get(ref) for ref in visible):
        return
    included={owners[ref] for ref in visible}
    for state in (item.get('previous_end_state'),item['plan'].get('end_state')):
        if isinstance(state,dict) and isinstance(state.get('person_states'),list):
            state['person_states']=[row for row in state['person_states'] if row.get('person_ref') in included]
    if not item.get('repair_shot_keys'):
        return
    # A single-shot correction does not need the other shots' visual candidates.
    # Indices point into a shared directory. Leave voice and dialogue indices intact.
    for field in ('bindings','appearance_candidates','locked_appearance_descriptions'):
        key=field+'_refs'
        if key in item:
            item[key]=[i for i in item[key] if shared[i].get('binding_ref') in visible]
        if field in item:
            item[field]=[b for b in item[field] if b.get('binding_ref') in visible]
    if 'asset_ids' in item:
        other={b.get('look_ref') for b in bindings if b.get('binding_ref') not in visible}
        other.difference_update(b.get('look_ref') for b in bindings if b.get('binding_ref') in visible)
        item['asset_ids']=[aid for aid in item['asset_ids'] if aid not in other]


_LEGACY_ENVELOPE = 'Return one JSON object with episode_id and segments. Each segment contains segment_id, shots, summary and overall_soundscape.'
_LEGACY_SCOPED = 'For scoped segments return segment_id, shots and any issued english_metadata; keep the existing summary and ambience. This exception replaces the standard output shape and any instruction to return all original positions.'
_SUMMARY = 'Write summary as one short English sentence starting [reference generation].'

def _delivery_instructions(request,segments):
    """Write a single response shape for all rows after filtering retained shots."""
    from .keyed_prompts import KEY as BY_ID
    from .text_delivery_pages import KEY as PAGE
    system=request['system']
    # Pre-migration requests carried their original root inside the stored brief.
    if _LEGACY_ENVELOPE in system:
        system=system.replace(_LEGACY_ENVELOPE,'').replace(_LEGACY_SCOPED,'').replace(_SUMMARY,'')
        system=system.replace('Each segment has a shot_identity_scope array in the same order as plan.shots.',
                              'Match shot_identity_scope to plan.shots by position or original shot number.')
    page=request.get(PAGE)
    rows=[s for s in segments if not page or s['segment_id'] in page['keys']]
    if not request.get(BY_ID):
        system+=(' Return one JSON object with episode_id and segments. Return exactly '+str(len(rows))+
                 ' segment rows in input order, each issued segment_id once. Stop after the last row.')
    if any(not row.get('repair_shot_keys') for row in rows):
        system+=' For full segments return the issued shots, summary and overall_soundscape. '+_SUMMARY
    if any(row.get('repair_shot_keys') for row in rows):
        system+=(' For repair_shot_keys, plan.shots and shot_identity_scope are keyed by original shot number. '
                 'Write only the issued shots and explicitly requested metadata. Omit summary and overall_soundscape '
                 'for these repairs. The caller keeps all accepted shots, summary and ambience.')
    return system


def outgoing(request):
    # Keep the full immutable snapshot for receipt validation. Copy only the
    # transport payload and send the exact failed shots when repair is scoped.
    payload=request.get('payload',{})
    if payload.get('task')!='video_prompts' or request.get('shot_authority_contract')!=shot_text_literals.CONTRACT:
        return request
    from . import cinematic_direction as cinema
    segments=[]
    frozen=request.get('_accepted_expansion_rows') or {}
    for full in payload.get('segments',[]):
        if full['segment_id'] in frozen:continue
        item=copy_data(full)
        keys=item.get('repair_shot_keys')
        source=item['plan']['shots']
        indexes=keys or [str(i) for i in range(1,len(source)+1)]
        _scope_visual_context(item,payload,[source[int(i)-1] for i in indexes])
        for field in ('navy_wardrobe_shots','local_attire_shots','local_attire_periods','wardrobe_state_by_shot'):
            if field in item:
                item[field]={k:v for k,v in item[field].items() if k in indexes}
                if not item[field]:item.pop(field)
        text_directory=item.get('shot_text_directory',{})
        cross_local=item.pop('_cross_text_local',None) or {}
        dependencies=item.pop('_cross_text_dependencies',None) or {}
        if item.get('_locked_cross_text_choices'):
            text_directory,_=shot_text_literals.select_cross_directory(text_directory,cross_local,dependencies,item.pop('_locked_cross_text_choices'),item['segment_id'])
            item.pop('cross_text_candidates',None)
            item.pop('cross_text_context',None)
        if item.get('_locked_text_shot_choices'):
            text_directory=shot_text_literals.select_directory(text_directory,item.get('text_shot_candidates') or {},item.pop('_locked_text_shot_choices'))
            item.pop('text_shot_candidates',None)
        originals=item.pop('_shot_text_mask_directory',{})
        known={row['text'] for directory in (originals,full.get('shot_text_directory',{}))
               for rows in directory.values() for row in rows if row.get('text')}
        unresolved=set(item.get('text_shot_candidates') or ())
        if not full.get('_locked_cross_text_choices'):
            unresolved.update(row['id'] for row in cross_local.values())
        masks={}
        for i in indexes:
            replacements=dict.fromkeys(known,'in-world lettering assigned elsewhere')
            for row in text_directory.get(i,()):
                replacements[row['text']]=('in-world lettering' if row['id'] in unresolved
                                           else '{{'+row['id']+'}}')
            if replacements:
                pattern=re.compile('|'.join(re.escape(text) for text in sorted(replacements,key=lambda text:(-len(text),text))))
                masks[i]=(pattern,replacements)
        def mask(value, key):
            if not isinstance(value,str) or key not in masks:return value
            pattern,replacements=masks[key]
            return pattern.sub(lambda match:replacements[match.group()],value)
        for i in indexes:
            shot=source[int(i)-1]
            shot['director_plan']=mask(shot.get('director_plan') or '',i)
        for field,actions in item.get('required_visual_actions',{}).items():
            if isinstance(actions,dict):
                # The detailed source actions are indexed by the locked shot ordinal.
                for key in list(actions):
                    if keys and key not in keys:
                        del actions[key]
                        continue
                    if isinstance(actions[key],list):
                        actions[key]=[mask(value,key) for value in actions[key]]
        item['shot_text_directory']={i:[{k:v for k,v in row.items() if k!='text'} for row in text_directory[i]]
                                     for i in indexes if i in text_directory}
        if keys:
            item['plan']['shots']={i:source[int(i)-1] for i in keys}
            scopes=item['shot_identity_scope']
            item['shot_identity_scope']={i:scopes[int(i)-1] for i in keys}
        if cinema.enabled(request):
            cinema.attach(item, source, indexes, payload.get('shared_context_entries', ()))
        segments.append(item)
    wire={k:v for k,v in request.items() if k not in ('_accepted_expansion_rows','_retained_expansion_shots','_retained_expansion_notes')}
    if 'system' in wire:
        wire['system']=_delivery_instructions(request,segments)
    return {**wire,'payload':{**payload,'segments':segments}}


def _clean_unknown_bindings(row, segment, issues):
    """Drop untrusted optional prose as a whole when it names an alien binding."""
    shots = segment.get('shots', [])
    scopes = [{v.get('binding_ref') for v in shot.get('visible_characters', []) if v.get('binding_ref')} for shot in shots]
    all_refs = set().union(*scopes) if scopes else set()
    targets = [(field, row, all_refs) for field in ('summary','retention_analysis','overall_soundscape') if field in row]
    targets += [('video_direction', shot, scopes[shot['shot_index']-1]) for shot in row.get('shots', [])
                if 1 <= shot.get('shot_index', 0) <= len(scopes)]
    for field, owner, allowed in targets:
        unknown = sorted(set(_BINDING_TOKEN.findall(owner[field])) - allowed)
        if unknown:
            issues.append({'code':'UNKNOWN_OPTIONAL_BINDING','segment_id':row.get('segment_id'),
                           'field':field,'unknown_bindings':unknown,
                           **({'shot_index':owner['shot_index']} if field == 'video_direction' else {})})
            owner[field] = _SUMMARY_FALLBACK if field == 'summary' else 'N/A'


def has_direction(value):
    """N/A is valid for ambient sound, never as the entire visual direction."""
    if not isinstance(value, str):
        return False
    value = value.strip()
    return bool(value and value.casefold() not in ('na', 'not applicable')
                and not re.fullmatch(r'N\s*/\s*A', value, re.I))


def validate_translation(value, shot, *, require_time_prefix=False, inherited_scope=False):
    """Check V3 shot structure and issued visual bindings, not translation meaning."""
    if not isinstance(value, str):return ['TRANSLATION_MISSING']
    value=value.strip()
    errors=[]
    source_time=_time_of_direction(shot.get('director_plan'))
    translated_time=_time_of_direction(value)
    if source_time and translated_time and source_time!=translated_time:
        errors.append('TRANSLATION_TIME_OF_DAY')
    elif source_time and require_time_prefix and not re.match(_time_prefix_pattern(source_time),value):
        errors.append('TRANSLATION_TIME_PREFIX')
    if (not has_direction(value) or re.search(r'(?<![A-Za-z])N\s*/\s*A(?![A-Za-z])',value,re.I)
            or not re.search(r'[A-Za-z]{2,}',_BINDING_TOKEN.sub('',value))):
        errors.append('TRANSLATION_MISSING')
    if (re.search(r'<\s*/?\s*d(?=[\s/>])[^<>\r\n]*>',value,re.I) or _OPTIONAL_CONTROL_TAG.search(value)
            or re.search(r'<\s*/?\s*(?:Audio|Video)\s+\d+\s*>',value,re.I)):
        errors.append('TRANSLATION_RESERVED_TAG')
    allowed={v.get('binding_ref') for v in shot.get('visible_characters', []) if v.get('binding_ref')}
    from .storyboard_source_bindings import binding_mentions
    source_visible, source_offscreen = binding_mentions(shot.get('director_plan'))
    found, found_offscreen = _translated_scope(value, shot)
    if source_visible - allowed or source_offscreen & allowed:
        errors.append('TRANSLATION_SOURCE_BINDING_SCOPE')
    # The final reference list is inherited from the plan. Passive actors
    # do not need to be recited in the English direction a second time.
    invalid_visible = bool((found-allowed) or (source_visible-found)) if inherited_scope else found!=allowed
    invalid_offscreen = bool(found_offscreen-source_offscreen) if inherited_scope else found_offscreen!=source_offscreen
    if invalid_visible:errors.append('TRANSLATION_BINDING_SCOPE')
    if invalid_offscreen:errors.append('TRANSLATION_OFFSCREEN_SCOPE')
    return errors


def _optional_conflict(value, field):
    if _OPTIONAL_CONTROL_TAG.search(value):
        return 'reserved_control_tag'
    if _OPTIONAL_OVERLAY.search(value):
        return 'overlay'
    if _OPTIONAL_MUSIC.search(value):
        return 'music'
    if _OPTIONAL_TRANSITION.search(value):
        return 'transition'
    if field != 'overall_soundscape' and _OPTIONAL_TIME.search(value):
        return 'time_of_day'
    return None


def _summary_matches_locked_time(value, segment_shots):
    """Only allow an unambiguous same day/night already present in every shot."""
    day = re.compile(r'\b(?:day|daytime|daylight|sunlight)\b|白天|日间|日光', re.I)
    night = re.compile(r'\b(?:nighttime|moonlight|midnight|night)\b|深夜|夜晚|夜间|黑夜|月光', re.I)
    def evidence(text):
        return ({'day'} if day.search(text or '') else set()) | ({'night'} if night.search(text or '') else set())
    summary_time = evidence(value)
    if len(summary_time) != 1 or not segment_shots:
        return False
    # Absence, mixed times or an explicit transition remains conservatively filtered.
    if _OPTIONAL_TRANSITION.search(value) or re.search(r'(?i)\b(?:to|into|becomes?)\s+(?:day(?:time|light)?|dawn|morning|noon|sunset|dusk|night(?:time|fall)?)\b|(?:转为|变成|切换到)(?:白天|黑夜|黎明|凌晨|夜晚)', value):
        return False
    return all(evidence(s.get('director_plan','')) == summary_time for s in segment_shots)


def _clean_optional_prose(row, fields, issues):
    optional_fields = [(field, row) for field in fields]
    optional_fields.extend(('video_direction', shot) for shot in row['shots'])
    for field, owner in optional_fields:
        conflict = _optional_conflict(owner[field], field)
        if conflict is None:
            continue
        issues.append({'code':'CONFLICTING_OPTIONAL_PROSE', 'segment_id':row['segment_id'],
                       'field':field, 'reason':conflict,
                       **({'shot_index':owner['shot_index']} if field == 'video_direction' else {})})
        owner[field] = _SUMMARY_FALLBACK if field == 'summary' else 'N/A'


def _object(fields):
    return {'type':'object', 'properties':fields, 'required':list(fields), 'additionalProperties':False}


def _expansion_schema(episode_id, segments):
    # Fixed properties enforce both count and ordinal with the provider's
    # existing strict-schema subset. Share a branch across equal time schedules.
    by_shot_times = {}
    for segment in segments:
        indices=set(segment.get('repair_shot_keys') or ())
        times=tuple((index,_time_of_direction(shot.get('director_plan')))
                    for index,shot in enumerate(segment['plan']['shots'],1)
                    if not indices or str(index) in indices)
        by_shot_times.setdefault((times,bool(indices),tuple((segment.get('english_metadata_candidates') or {}).keys()),
                                  tuple((k,tuple(v)) for k,v in (segment.get('text_shot_candidates') or {}).items()) if not segment.get('_locked_text_shot_choices') else (),
                                  tuple((k,tuple(v)) for k,v in (segment.get('cross_text_candidates') or {}).items()) if not segment.get('_locked_cross_text_choices') else ()), []).append(segment['segment_id'])
    variants = []
    for (times,scoped,metadata_keys,text_choices,cross_choices), ids in by_shot_times.items():
        variants.append(_object({
            'segment_id':{'type':'string', 'enum':ids},
            **({'english_metadata':_object({k:{'type':'string'} for k in metadata_keys})} if metadata_keys else {}),
            **({'text_shot_choices':_object({k:{'type':'string','enum':list(v)} for k,v in text_choices})} if text_choices else {}),
            **({'cross_text_choices':_object({k:{'type':'string','enum':list(v)} for k,v in cross_choices})} if cross_choices else {}),
            'shots':_object({
                str(index):{'type':'string', 'description':'Complete faithful English translation of this locked shot execution; never N/A.',
                    **({'pattern':_time_prefix_pattern(timing)} if timing else {})}
                for index,timing in times
            }),
            **({} if scoped else {
                'summary':{'type':'string', 'description':'One concise English sentence beginning [reference generation].'},
                'overall_soundscape':{'type':'string', 'description':AMBIENCE_SCHEMA},
            }),
        }))
    return _object({
        'episode_id':{'type':'string', 'enum':[episode_id]},
        'segments':{'type':'array', 'items':variants[0] if len(variants) == 1 else {'anyOf':variants}},
    })


def segment_rows(board):
    rows = board.get('technical', {}).get('segments', [])
    return [(row.get('segment_id') or f'SEG{i+1:04d}', row.get('segment', row)) for i, row in enumerate(rows)]

def plan_current(project, episode_id):
    board = project.get('storyboards', {}).get(episode_id) or {}
    return board.get('contract') == PLAN_CONTRACT and visual_style.storyboard_current(project, episode_id, board)

def receipt_snapshot(project, episode_id):
    """Receipt-local facts. The full immutable project lives in the admission revision.

    parse() consumes this episode's plan. A service retry also needs neighbouring
    shots and its frozen scene boundaries. Request data already contains the
    exact source text, bindings, style and asset rows sent for the requested IDs.
    """
    board = project["storyboards"][episode_id]
    scenes = project.get("relationships", {}).get("episodes", {}).get(episode_id, {})
    return copy_data({
        "id": project["id"], "version": project["version"],
        "admission_revision": project["version"] - 1,
        "episodes": [e for e in project["episodes"] if e["id"] == episode_id],
        "storyboards": {episode_id: {k:v for k,v in board.items() if k != "prompt_expansion"}},
        "relationships": {"episodes": {episode_id: scenes}},
    })


def validation_payload(project, episode_id, shared=None):
    """Read only locked speech and visual bindings. Never send this as an API request."""
    return native.storyboard_request(project, episode_id, shared=shared, payload_only=True, with_source=True)['payload']


class _SegmentBatch:
    """Lookup tables for one operation and one immutable episode input."""
    def __init__(self, payload, rows):
        self.payload = payload
        self.rows = rows
        self.positions = {}
        for index, (sid, _) in enumerate(rows):
            self.positions.setdefault(sid, index)  # The legacy lookup uses the first issued row.
        self.recipient_policy = _uses_addressees(rows)
        self.tables = {}

    def select(self, field, rows, key, wanted):
        if not wanted:
            return []
        if field not in self.tables:
            table = {}
            for position, row in enumerate(rows):
                table.setdefault(row.get(key), []).append((position, row))
            self.tables[field] = table
        table = self.tables[field]
        selected = [item for ref in wanted for item in table.get(ref, ())]
        # Input order and duplicate rows are part of historical fingerprints.
        selected.sort(key=lambda item: item[0])
        return [row for _, row in selected]


def _uses_addressees(rows):
    return any('addressee_ref' in line for _, segment in rows for shot in segment.get('shots', [])
               for line in shot.get('dialogue', []))


def _batch_payload(payload, rows, count):
    # Below eight requested segments, a direct scan costs less than indexing all directories.
    return _SegmentBatch(payload, rows) if count >= 8 and rows else payload


def segment_context(project, episode_id, segment_id, payload=None):
    board = project['storyboards'][episode_id]
    batch = payload if isinstance(payload, _SegmentBatch) else None
    rows = batch.rows if batch else segment_rows(board)
    index = batch.positions.get(segment_id) if batch else next((i for i, (sid, _) in enumerate(rows) if sid == segment_id), None)
    if index is None: raise ValueError('未知分镜段 '+str(segment_id))
    segment = rows[index][1]
    recipient_policy = batch.recipient_policy if batch else _uses_addressees(rows)
    if batch:
        payload = batch.payload
    if payload is None: payload = validation_payload(project, episode_id)
    refs = {v.get('binding_ref') for shot in segment.get('shots', []) for v in shot.get('visible_characters', [])}
    turns = {d.get('turn_ref') for shot in segment.get('shots', []) for d in shot.get('dialogue', [])}
    def select(field, records, key, wanted):
        if batch:
            return batch.select(field, records, key, wanted)
        return [row for row in records if row.get(key) in wanted]

    bindings = select('bindings', payload.get('visual_binding_directory', []), 'binding_ref', refs)
    asset_ids = {b.get('look_ref') for b in bindings} | {b.get('person_ref') for b in bindings}
    for shot in segment.get('shots', []):
        asset_ids.add(shot.get('scene_ref')); asset_ids.update(shot.get('prop_refs', []))
        from .storyboard_source_bindings import binding_mentions
        _, offscreen = binding_mentions(shot.get('director_plan'))
        # Identity context only, never pull every outfit into a voice/cutaway.
        # Legacy BIND markers keep their saved context/fingerprint unchanged.
        asset_ids.update(ref for ref in offscreen if not ref.startswith('BIND_'))
    context = {**({'video_aspect':'9:16'} if project.get('video_aspect')=='9:16' else {}), **({'dialogue_recipient_policy':'V1'} if recipient_policy else {}), 'segment_id':segment_id, 'plan':copy_data(segment),
        'previous_end_state':copy_data(rows[index-1][1].get('end_state', {})) if index else None,
        'bindings':copy_data(bindings), 'assets':[copy_data(row) for row in select('assets', project.get('assets', []), 'asset_id', asset_ids)],
        # Split options guide initial generation only, not the locked content.
        # Excluding them keeps previously saved expansion fingerprints stable.
        'dialogue':[{k:copy_data(v) for k,v in t.items() if k not in ('safe_split_offsets','audible_seconds_floor')} for t in select('dialogue', payload.get('required_dialogue', []), 'turn_ref', turns)],
        'appearance_candidates':[copy_data(row) for row in select('appearance', board.get('technical', {}).get('appearance_candidates', []), 'binding_ref', refs)],
        'locked_appearance_descriptions':[copy_data(row) for row in select('descriptions', payload.get('locked_appearance_descriptions', []), 'binding_ref', refs)],
        'project_style':visual_style.snapshot(project)}
    from .uniform_visual_rules import navy_shots
    workwear = navy_shots(project, segment['shots'], bindings,
                         {a['asset_id']:a for a in context['assets']},
                         board.get('source_actions_by_shot',{}).get(str(index+1),{}),episode_id=episode_id)
    if workwear:
        context['navy_wardrobe_shots'] = workwear
    # Source-derived wardrobe state changes the visible prompt. Sign it here,
    # so that issue, restoration, publication and subsequent reads agree.
    from . import shot_wardrobe_state as layers
    if batch is not None:
        if not hasattr(batch,'layer_states'):
            batch.layer_states=layers.timeline(project,episode_id,payload)
        states=batch.layer_states
    else:
        states=layers.timeline(project,episode_id,payload)
    notes=layers.hints(states,segment,bindings)
    if notes:context['wardrobe_state_by_shot']=notes
    return context

def saved_segment_context(board, context):
    # A legacy video and its saved expansion share the same pre-layer input.
    # Rebuild that exact input from today's locked shot, not a cached stamp.
    # Never strip state from new receipts, including a formerly empty state.
    if not context.get('wardrobe_state_by_shot'):return context
    row=(board.get('prompt_expansion') or {}).get(context['segment_id']) or {}
    if row.get('layer_input_version') or not row.get('input_sha256'):return context
    previous={k:v for k,v in context.items() if k!='wardrobe_state_by_shot'}
    if row['input_sha256'] in _context_fingerprints(previous,lazy=True):return previous
    return context


def segment_fingerprint(project, episode_id, segment_id, payload=None):
    context = segment_context(project, episode_id, segment_id, payload)
    context = saved_segment_context(project['storyboards'][episode_id], context)
    normalized = context_fingerprint(context)
    saved = project['storyboards'][episode_id].get('prompt_expansion', {}).get(segment_id, {}).get('input_sha256')
    # Preserve an exact historical signature only when the current locked
    # content also matches. Request-only planning hints never expire a plan.
    if saved and saved != normalized and saved in _context_fingerprints(context, lazy=True):
        return saved
    if saved and saved != normalized and context.get('dialogue'):
        from .dialogue_binding import legacy_photo_context
        scenes = (project.get('relationships') or {}).get('episodes', {}).get(episode_id, {}).get('scenes', ())
        historical = legacy_photo_context(context, scenes,
            project['storyboards'][episode_id]['prompt_expansion'][segment_id].get('result'))
        if historical and saved in _context_fingerprints(historical, lazy=True):
            return saved
    return normalized

def context_fingerprint(context, *, include_pause_hints=False, include_speech_hints=False):
    omitted={'audible_seconds_floor'}
    if not include_pause_hints:omitted.add('pause_candidate_offsets')
    if context.get('dialogue'):
        dialogue=[{key:value for key,value in row.items() if key not in omitted}
                  for row in context['dialogue']]
        if include_speech_hints:
            # v236 briefly signed first-pass speech estimates. Reconstruct
            # exactly that input from current source, not a stored hash or
            # untrusted old estimate, so genuine content edits remain stale.
            from .storyboard_repair import attach_initial_pacing
            attach_initial_pacing({'payload':{'required_dialogue':dialogue},'system':''})
        context={**context,'dialogue':dialogue}
    locked=context.get('dialogue_recipient_policy')=='V1' or any('addressee_ref' in line for shot in context['plan'].get('shots',[]) for line in shot.get('dialogue',[]))
    return native.digest({'contract':EXPANSION_CONTRACT+'_DIALOGUE_RECIPIENT_V1' if locked else EXPANSION_CONTRACT, 'context':context})


def _fingerprint_variants(context):
    """Known advisory-only encodings of the same complete locked content."""
    encodings = [context]
    if 'navy_wardrobe_shots' in context:
        # Older expansions saved without the explicit renderer wardrobe hints.
        # Preserve their locked story instructions while using current workwear
        # projection for new requests and their returned receipts.
        encodings.append({k:v for k,v in context.items() if k!='navy_wardrobe_shots'})
    for item in encodings:
        yield context_fingerprint(item)
        if item.get('dialogue'):
            yield context_fingerprint(item,include_speech_hints=True)
            if any('pause_candidate_offsets' in turn for turn in item['dialogue']):
                yield context_fingerprint(item,include_pause_hints=True)
                yield context_fingerprint(item,include_pause_hints=True,include_speech_hints=True)


def _context_fingerprints(context, *, lazy=False):
    # Media persists every compatible signature. Single receipt checks can
    # stop at the first match, usually the current encoding.
    variants = _fingerprint_variants(context)
    return variants if lazy else set(variants)

def saved_directions_current(row, segment_id, segment):
    """An input hash proves provenance, not that a prompt was actually saved."""
    result = row.get('result') if isinstance(row, dict) else None
    if not isinstance(result, dict) or result.get('segment_id', segment_id) != segment_id:
        return False
    fields = ('summary', 'overall_soundscape')
    contract = result.get('response_contract', LEGACY_RESPONSE_CONTRACT)
    if contract == LEGACY_RESPONSE_CONTRACT:
        fields += ('retention_analysis',)
    if any(not isinstance(result.get(k), str) or not result[k].strip() for k in fields):
        return False
    shots = segment.get('shots') if isinstance(segment, dict) else None
    # All contracts are normalized to explicit ordinals before storage.
    directions = _ordered_shots(result.get('shots'), len(shots), LEGACY_RESPONSE_CONTRACT) if shots else None
    if not directions:return False
    if result.get('shot_authority_contract') == shot_text_literals.CONTRACT:
        from .video_prompt_language import non_english_letter
        if any(non_english_letter(shot['video_direction']) for shot in directions):return False
    return True


def expansion_matches(project, episode_id, segment_id, payload=None, *, segment=None):
    if not plan_current(project,episode_id): return False
    board = project['storyboards'][episode_id]
    row = (board.get('prompt_expansion') or {}).get(segment_id)
    if not row: return False
    if segment is None:
        if isinstance(payload,_SegmentBatch):
            index=payload.positions.get(segment_id)
            segment=payload.rows[index][1] if index is not None else None
        else:
            segment = next((item for sid, item in segment_rows(board) if sid == segment_id), None)
    if not saved_directions_current(row, segment_id, segment): return False
    try: return row.get('input_sha256') == segment_fingerprint(project,episode_id,segment_id,payload)
    except (KeyError,ValueError,TypeError): return False

def missing_segments(project, episode_id, payload=None, shared=None):
    if not plan_current(project,episode_id): return []
    board=project['storyboards'][episode_id]
    rows=segment_rows(board)
    # A never-expanded episode cannot have a matching saved expansion. Avoid
    # rebuilding every episode's full source/asset context just to discover it.
    if not board.get('prompt_expansion'):return [sid for sid,_ in rows]
    if payload is None:payload=validation_payload(project, episode_id, shared)
    lookup=_batch_payload(payload,rows,len(board['prompt_expansion']))
    return [sid for sid,item in rows if not expansion_matches(project,episode_id,sid,lookup,segment=item)]

def scheduled_missing_segments(project, engine):
    """Memoize coverage only; submission still validates live project data."""
    # A worker creates fresh AutoWorkflow instances while keeping its engine.
    # The project write scope serializes callers and refreshes the project from disk.
    cache = getattr(engine, '_video_prompt_coverage_cache', None)
    if cache is None:
        cache = engine._video_prompt_coverage_cache = {}
    project_id = project['id']
    previous_key, previous_rows = cache.pop(project_id, (None, {}))
    episodes = project.get('episodes', [])
    boards = project.get('storyboards', {})
    project_key = None
    shared = None
    checked = {}
    remaining = []
    for index, episode in enumerate(episodes):
        episode_id = episode['id']
        if not plan_current(project, episode_id):
            continue
        board = boards[episode_id]
        expanded = board.get('prompt_expansion')
        if not expanded:
            segments = [sid for sid, _ in segment_rows(board)]
        else:
            if project_key is None:
                project_key = native.storyboard_projection_key(project)
            technical = board.get('technical', {})
            coverage_key = native.digest({
                'episode': native.storyboard_episode_key(project, episode_id),
                'source_actions': board.get('source_actions_by_shot'),
                'segments': technical.get('segments', []),
                'appearance_candidates': technical.get('appearance_candidates', []),
                # Old photo bindings can only be reused if the saved direction text still permits it.
                'saved_fingerprints': {sid: (row.get('input_sha256'), row.get('result')) if row else None
                                       for sid, row in expanded.items()},
            })
            cached = previous_rows.get(episode_id) if previous_key == project_key else None
            if cached is not None and cached[0] == coverage_key:
                segments = list(cached[1])
            else:
                if shared is None:
                    shared = native.storyboard_batch(project)
                segments = missing_segments(project, episode_id, shared=shared)
            checked[episode_id] = (coverage_key, tuple(segments))
        if segments:
            remaining.append((index, episode_id, segments))
    cache[project_id] = (project_key, checked)
    if len(cache) > 4:
        del cache[next(iter(cache))]
    return remaining


def inputs_current(project, job):
    """Check the exact per-segment facts once for a retry or a content review."""
    eid = job.get("episode_id")
    ids = job.get("segment_ids")
    fingerprints = job.get("expansion_input_sha256") or {}
    if not ids or not plan_current(project, eid) or any(not fingerprints.get(sid) for sid in ids):
        return False
    payload = validation_payload(project, eid)
    lookup=_batch_payload(payload,segment_rows(project['storyboards'][eid]),len(ids))
    return all(segment_fingerprint(project, eid, sid, lookup) == fingerprints[sid] for sid in ids)


def job_applied(project, job):
    ids=job.get('segment_ids') or []
    if not ids or not plan_current(project,job.get('episode_id')): return False
    payload=validation_payload(project,job['episode_id'])
    rows=segment_rows(project['storyboards'][job['episode_id']])
    lookup=_batch_payload(payload,rows,len(ids))
    return all(expansion_matches(project,job['episode_id'],sid,lookup) for sid in ids)

CONTINUITY_EXECUTION = (
    'Use a supplied previous_end_state only for the opening in the same source scene. At a scene change or without that context, use the current locked shot alone. '
    'For a group shown in a shot, include separately referenced members of that group in the stated total. A solo shot stays solo. '
    'Translate the physical condition for its exact visible binding. Use one consistent English description for the same condition, retaining the planned anatomical site and side. Keep a general description general. '
    'A healthy LOOK does not erase a locked injury; do not transfer it to a listener or import an old wound unless the new locked scene establishes it. Keep these details visual. '
    'Keep the same LOOK and translate the locked worn, removed or held state of a layer for the right person. After removal, say the coat remains off where relevant; do not repeat the removal. '
    'Use only the necessary item noun. At a new scene follow its script and locked LOOK; do not invent a dressing action. '
    'Frame-selection metadata is for the workbench only; describe the planned camera and action in the video output.')


def current_continuity_instructions(system):
    system = system.replace(' Match a specified supplied frame anchor, or carry forward the prior state if no frame is supplied.', '')
    system = system.replace('The previous end state is continuity context, not an instruction to replay an earlier event.', 'Do not replay an earlier event.')
    system = re.sub(r' (?:Use previous_end_state only when previous_end_state_same_scene is true;.*?omitting the cue from video output\.|Translate the physical condition locked in each shot for its exact visible binding,.*?only those relevant to that shot\.)',
                    '', system)
    return system if CONTINUITY_EXECUTION in system else system + ' ' + CONTINUITY_EXECUTION


def scope_previous_states(items, project, episode_id):
    from .video_tail_continuity import continuous_scene
    rows=segment_rows(project.get('storyboards', {}).get(episode_id, {}))
    previous={sid:rows[i-1][1] for i,(sid, _) in enumerate(rows) if i}
    scenes=project.get('relationships', {}).get('episodes', {}).get(episode_id, {}).get('scenes', [])
    for item in items:
        if item.get('previous_end_state'):
            same=continuous_scene(previous.get(item['segment_id'], {}), item['plan'], scenes)
            item['previous_end_state_same_scene']=same
            if not same:
                del item['previous_end_state']


def _cross_text_state(project, episode_id, rows, payload, lookup=None):
    # Only shared writing can depend on another segment's saved expansion.
    index = shot_text_literals.cross_index(rows, payload, {})
    relevant = {shot.rsplit('#', 1)[0] for fact in index.values() for shot in fact['contexts']}
    history = (project.get('storyboards', {}).get(episode_id, {}).get('prompt_expansion') or {})
    saved = {}
    for sid, _ in rows:
        if sid in relevant and sid in history and expansion_matches(project, episode_id, sid, lookup if lookup is not None else payload):
            saved[sid] = history[sid]
            shot_text_literals.remember_text_ownership(index, sid, history[sid].get('result') or {})
    return index, saved


def request(project, episode_id, ids, *, native_request=None):
    if native_request is None:
        native_request=native.storyboard_request(project,episode_id,for_expansion=True)
    payload=native_request['payload']
    board=(project.get('storyboards') or {}).get(episode_id,{})
    board_rows=segment_rows(board)
    ids=list(ids)
    lookup=_batch_payload(payload,board_rows,len(ids))
    contexts=[segment_context(project,episode_id,sid,lookup) for sid in ids]
    from .video_english_metadata import project_references
    try: projected_metadata=project_references(project, episode_id, native_request, contexts)
    except (KeyError, ValueError, TypeError, IndexError): projected_metadata={}
    directory={}; shared=[]; shared_ids={}
    segments=[]
    from .video_constraints import screen_actions
    from .video_voice_profiles import source_staging
    from .assets import catalog
    wardrobe_catalog = catalog(project)
    cross_index,valid_saved=_cross_text_state(project,episode_id,board_rows,payload,lookup)
    cross_by_id={value['id']:value for value in cross_index.values()}
    assigned_text=set()
    row_index={sid:i+1 for i,(sid,_) in enumerate(board_rows)}
    if not row_index:row_index={sid:i+1 for i,sid in enumerate(ids)}
    previous_text=None
    ordered_episodes=[e['id'] for e in project.get('episodes',()) if e.get('id')]
    if any(row_index.get(c['segment_id'])==1 for c in contexts) and episode_id in ordered_episodes:
        n=ordered_episodes.index(episode_id)
        if n>0:
            prev=ordered_episodes[n-1]
            if plan_current(project,prev):
                prev_rows=segment_rows(project['storyboards'][prev])
                prev_shots=prev_rows[-1][1].get('shots',[]) if prev_rows else []
                if prev_shots:
                    # Only scrolling text on the same screen needs the prior source.
                    def prior_source():
                        return native.storyboard_request(project, prev, payload_only=True, with_source=True)['payload']
                    previous_text=(prev,prev_shots[-1],prior_source)
    from .video_english_metadata import candidates as metadata_candidates
    from .uniform_visual_rules import duty_shots
    for context in contexts:
        # segment_context has already isolated each segment from the project.
        # Only the outgoing top-level keys are rearranged below.
        item=context.copy()
        metadata=metadata_candidates(context, projected_metadata.get(context['segment_id']))
        if metadata:item['english_metadata_candidates']=metadata
        raw_actions=copy.deepcopy(board.get('source_actions_by_shot',{}).get(str(row_index[context['segment_id']]),{}))
        raw_screen=screen_actions(payload,context['plan'])
        # Transport only. Do not change the fingerprint of approved storyboards.
        periods={}
        _,world=duty_shots(project,context['plan']['shots'],context['bindings'],wardrobe_catalog,raw_actions,
                           episode_id=episode_id,period_labels=periods)
        if world:item['local_attire_shots']=world
        if periods:item['local_attire_periods']=periods
        # The source is still Chinese in the frozen ledger. Send the exact
        # assigned beats to the text translator, not to the video model.
        # Pure editorial continuation notes are not on-screen actions.
        item['required_visual_actions']={'source_actions':{
            k:[a for a in values if source_staging(a).strip()] for k,values in raw_actions.items()},
            'screen_actions':copy.deepcopy(raw_screen)}
        item['english_action_input_sha256']=native.digest({'source_actions':raw_actions,'screen_actions':raw_screen})
        item['asset_ids']=[asset['asset_id'] for asset in item.pop('assets')]
        item.pop('project_style')
        for field in SHARED_FIELDS:
            refs=[]
            for value in item.pop(field):
                canonical=json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
                key=sha256(canonical.encode()).digest()
                if key in shared_ids and shared[shared_ids[key]]['canonical'] != canonical:
                    raise ValueError('共享上下文哈希冲突')
                if key not in shared_ids:
                    shared_ids[key]=len(shared)
                    shared.append({'canonical':canonical,'value':value})
                refs.append(shared_ids[key])
            item[field+'_refs']=refs
        for asset in context['assets']:
            aid=asset['asset_id']
            if aid in directory and directory[aid] != asset: raise ValueError('共享资产定义不一致：'+aid)
            directory[aid]=asset
        item['shot_identity_scope'] = [shot_identity_scope(shot) for shot in item['plan']['shots']]
        item['shot_text_directory'],item['text_shot_candidates']=shot_text_literals.directory(project,episode_id,item['plan'],payload,
                    first_segment=row_index[context['segment_id']]==1,previous_payload=previous_text,with_choices=True)
        item['_shot_text_mask_directory']=copy.deepcopy(item['shot_text_directory'])
        item['shot_text_directory'],item['text_shot_candidates'],item['cross_text_candidates'],item['_cross_text_local']=shot_text_literals.scope_cross_segment(
            item['shot_text_directory'],item['text_shot_candidates'],cross_index,context['segment_id'],valid_saved)
        # Ask once per shared fact. Every dependent segment retains the full list.
        choices=item['cross_text_candidates']
        item['cross_text_candidates']={k:v for k,v in choices.items() if k not in assigned_text}
        assigned_text.update(choices)
        item['cross_text_context']={key:{'carrier':cross_by_id[key]['carrier'],
             'shots':{opt:cross_by_id[key]['contexts'][opt] for opt in options}}
             for key,options in item['cross_text_candidates'].items()}
        item['_cross_text_dependencies']=copy.deepcopy(choices)
        segments.append(item)
    scope_previous_states(segments,project,episode_id)
    from .video_constraints import MUSIC, OVERLAYS
    from .uniform_visual_rules import (
        PROP_MARKS_EN, asset_has_markable_prop, has_locked_prop_writing, has_uniform_role, PLAIN_SERVICE,
    )
    system=('Use the shared asset_directory and project_style for the requested locked segments. For each segment and each exact shot, express its locked director_plan faithfully in clear English as the shot value. Preserve every source-supported action, actor, recipient, result, position, gaze, composition, place, time of day, camera movement, sound and continuity. For a character with a selected reference image, clothing appearance comes from that image: do not repeat outfit names, clothing colours, materials, patterns or garment styles in shots or summaries. A character without an image may use a concise necessary clothing description. Preserve source-required actions such as taking, handing over, putting on or removing an item, without adding an appearance description; retain an item noun when necessary to identify the action. Do not change the original dialogue, including words about clothing: the caller assembles exact dialogue separately. Minor expression detail may be added only when consistent with that shot; never borrow another segment’s actor, action, prop or camera move, invent events, change the shot count or split or join shots. Keep shot timing. Write the visible performance and shot-local physical sounds in English. The caller supplies locked speech and reference voice tracks. Use only this shot’s visible_bindings for on-camera people. Show a carried or borrowed item on the actual holder or wearer. Ownership alone never adds an image reference, even in possessive form. Retain a required unseen owner or someone already out of frame only through the issued OFFSCREEN marker. Preserve an exit in progress as visible motion. Keep the planned positions and actions. Never guess Subject or Picture labels or emit person names. Use only the issued OFFSCREEN marker if its gaze or interaction is described; the caller carries the locked offscreen scope. For a voice from outside the frame, describe the visible reaction in the shot. The speaker keeps the line assigned in the dialogue ledger. Refer to assigned physical lettering using only the issued {{TEXT_n}} from that shot’s shot_text_directory; the caller places the exact letters on the physical carrier. Never copy or translate source lettering into the English directions and never speak it. Each shot must have a complete English execution, never N/A. The caller supplies the following constraints locally; do not repeat them: ' + MUSIC + ' ' + OVERLAYS + ' The shots object uses the exact one-based keys in the schema. Do not emit timing fields, Subject/Picture tags, or speech.')
    from .video_format import aspect
    system+=' Compose for the project video frame '+aspect(project)+'. Preserve the locked storyboard.'
    prop_assets = {aid for context in contexts for shot in context['plan'].get('shots', ())
                   for aid in shot.get('prop_refs') or ()}
    text_cast = (entry for context in contexts for field in ('appearance_candidates', 'locked_appearance_descriptions')
                 for entry in context[field])
    visual_rules = []
    if any(item.get('wardrobe_state_by_shot') for item in segments):
        system+=(' wardrobe_state_by_shot records current visible state only. The caller retains it on the named binding. '
                 'off means the removed outer layer stays off, on means the transferred layer stays over the shoulders, '
                 'mask and gloves remain worn. Do not replay the change or restore removed layers from a reference.')
    if any(item.get('navy_wardrobe_shots') for item in segments):
        system += (' For each shot in navy_wardrobe_shots, the caller adds the fixed dark navy workwear '
                   'to the listed visible bindings. An empty list refers only to existing on-camera staff in that shot. '
                   'For those bindings in those shots, use pictures for identity. Keep visible people and clothing '
                   'actions; the caller alone supplies the workwear details.')
    if any(item.get('local_attire_shots') for item in segments):
        system += (' local_attire_shots applies only to its numbered shot and listed visible bindings. '
                   'An empty list refers only to staff already shown. Follow the location, local era, fictional world and employer. '
                   'When supplied, local_attire_periods gives the source year or decade for that shot only. '
                   'Use the actual occupational function, never infer an American setting from English. '
                   'Preserve the pictured base outfit with the current source-established layer changes. Never infer a new outfit from an action or a job. Distinguish private escorts from site staff; preserve each individual actual employer. '
                   'For an unpictured role use concise setting-appropriate visual details.')
    if any(item.get('local_attire_shots') for item in segments) or any(
            has_uniform_role(entry.get('text_description')) for entry in text_cast):
        visual_rules.append(PLAIN_SERVICE)
    if (any(asset_has_markable_prop(directory.get(aid)) for aid in prop_assets)
            or any(has_locked_prop_writing(item['shot_text_directory']) for item in segments)):
        visual_rules.append(PROP_MARKS_EN)
    if visual_rules:
        system+=' '+' '.join(visual_rules)+' Do not repeat these fixed visual rules in returned prose; local assembly supplies them.'
    from .edit_transitions import RULE
    from .directing_rules import ACTION_BEAT, CAMERA_MOVE_DETAILS, SPATIAL_EXECUTION
    system += ' ' + RULE + ' ' + SPATIAL_EXECUTION
    from .director_coaching import EXPANSION, DIRECTION_POLICY
    system+=' '+ACTION_BEAT+' '+EXPANSION+' Execution precedence: the locked dialogue assigned to this shot owns every spoken word and speaker. When the shot has no audible line or locked voice carrying over it, describe its visible actions and reactions only, even if an older director_plan says someone continues speaking. This also applies to summary and soundscape: do not describe an unscheduled line as heard. Translate actions faithfully without copying spoken quotations or voice instructions. Preserve the non-singing story actions and source-supported physical sounds. Reference images preserve identity, clothing and spatial design; their lighting never overrides the locked scene time. Preserve an explicit source scene/time transition rather than extending continuity across that boundary.'
    system+=' The locked dialogue addressee_ref records the supported recipient, or null if unresolved; preserve that interaction and the director plan without inventing a recipient, speech or a new visual appearance. The caller renders the exact words and recipient identity separately.'
    system+=' Names spoken inside a line are part of that speaker’s words. They never select additional subjects, faces, listeners, or voices. All clauses of the same locked turn stay with that speaker, including over a reaction shot.'
    from .chibi_identity import is_chibi,VIDEO_STYLE
    if any(is_chibi(a) for a in project.get('assets',[])):system+=' '+VIDEO_STYLE
    system+=' For each requested segment, fill all the shot keys issued for its segment_id by the schema. Use the issued original shot numbers without renumbering; the same shot ordinal in another segment is a different shot. Never borrow another segment’s actors, actions, props or camera moves. Never combine, split, omit or add a shot. Before returning each shot, compare it directly with that shot’s own locked director_plan: preserve its actions and performer, and remove any action, dialogue meaning or sound taken from another segment. The previous end state is continuity context, not an instruction to replay an earlier event. Do not paraphrase dialogue as new spoken instructions: the caller alone supplies the exact locked speech, speaker and listener. Never output this comparison.'
    system+=' Each shot entry represents one continuous shot. Describe only the camera movement and viewpoint already locked for that shot. An edit is expressed by the boundary between issued shots. If an older plan describes an extra cut to a group reaction inside a shot, keep the group reaction in that shot within its existing composition, preserving the actors, reaction, and order. Keep planned camera movement continuous. Preserve distinct planned shots and their order.'
    system+=' Preserve the locked speaker, action performer and recipient through reaction shots and empty-scene cuts. In a multi-person shot, translate each locked action with its exact shot-specific binding_ref, performer, recipient and result; avoid ambiguous pronouns. Add no story actions. Members sharing a group image remain distinct people with independent voices. Do not infer or change any person’s location.'
    from .outfit_selection_rules import LOCKED_EXPANSION
    system+=LOCKED_EXPANSION
    system+=(' For planned camera movement, carry over '+CAMERA_MOVE_DETAILS+
             ' and any stated speed or amplitude in natural English. Keep fixed framing or an in-frame focus shift as planned. '
             'Preserve the shoulder, continuity through a handoff, and any match at a locked cut. Carry a key detail into its assigned outcome or reaction '
             'where the plan places it. Do not infer a new angle, movement, cut or reaction from the shot-size label, or turn a location reference into footage.')
    system+=' Respect the locked time of day; it is included locally in the original directing plan. For a continuous scene, retain the same day or night across consecutive segments, using previous_end_state as continuity context and the locked plan as authority. Scene reference images establish space, architecture and furnishings; their lighting does not override the locked time, including a daytime reference for a night scene. Change time only where the source-supported locked plan establishes a time jump, flashback, dream or a different scene with its own time; never force the same time on a later return to the same location. A shot-size change, reverse shot, empty cutaway, fade or black frame alone does not establish a new day or night. Translate any explicitly planned transition, day/night and location into that same shot execution without adding new ones. Leave any subtitle, editorial overlay, music or singing instructions out of all output fields. If there is physical buzzing, identify the source of that sound instead of describing it as vocal humming.'
    system+=' shared_context_entries is a zero-based array of complete source objects. For each segment, resolve bindings_refs, dialogue_refs, appearance_candidates_refs and locked_appearance_descriptions_refs by indexing that array in listed order; the resolved objects are respectively that segment’s bindings, dialogue, appearance_candidates and locked_appearance_descriptions. Use reference metadata for identification. Distinguish pictured people by binding, action and position, including in comparisons. Leave garment appearance to each person’s own image. Do not output lookup indices.'
    system+=' For each issued english_metadata_candidates entry, return english_metadata with exactly the same IDs and a faithful English translation of its complete description. Preserve all design details; do not invent, omit, or summarize them. This is reference metadata only, not action or dialogue.'
    system=current_continuity_instructions(system)
    system+=' Match shot_identity_scope to plan.shots by the same position, or the same original number for a scoped repair. For each shot compare its draft against that row: Use BIND only for people in this shot’s visible_bindings. Include every BIND mentioned in this shot’s locked director_plan, including a silent listener or a visible shoulder. Never carry a BIND from another shot into this one. Keep a silent person’s position when it explains an interaction. Use the issued identities for the action’s performer and recipient, including when the recipient changes. Other passive people need no roll call. If needed, use only the issued OFFSCREEN markers for off-camera targets. Refer to an off-camera identity only by its supplied OFFSCREEN marker, even if its LOOK is visible in the next shot. For example, write “The listener looks toward OFFSCREEN(person_ref) by the window,” with the exact issued marker and no extra name, BIND alias or image for the gaze target. A mentioned person, a voice, or a gaze target outside the frame needs no visual binding. If there is no issued OFFSCREEN marker for that person, use a role such as the off-camera listener. Keep visible hands, shoulders and reflections bound to the actual visible actor. Describe the speaker’s emotion and physical reaction; the caller owns the mouth movement for actual speech. Never paraphrase, translate or repeat what the line says in visual directions or the summary. Keep plot-required visible writing and actions. Use the binding scope for the current shot before consulting scene context or previous_end_state.'
    system+=' Preserve the locked framing of separately visible body parts for each shot. When the board shows only a hand or forearm, use the assigned person image for identity and sleeve continuity, and explicitly keep their face and body outside the crop. For a group image, use only the specified visible part of the one staged member. When only the viewer is framed in a reverse or close shot, describe where they look. If the gaze target has no issued marker, use a direction like toward frame right, without naming an image. An off-camera hand or unchanged contact outside the crop needs no extra image. Never promote a person from the scene roster, a dialogue reference or a continuity state into the shot.'
    from .video_constraints import MOUTH_EXPANSION
    system+=' '+MOUTH_EXPANSION+' '+SOUND_EXPANSION
    system+=' Every required_visual_actions beat belongs to its exact shot. Translate the director plan and those beats into one execution, including in-world screen actions. Identical events in both inputs happen once. If an action continues through a cut, show only the phase assigned here. Do not repeat raw Chinese staging, editorial notes, performer labels or action as speech. Refer to physical writing only by the issued {{TEXT_n}} identifier. The caller inserts literal source-required text on its original carrier. Write the requested fields in English. Use end_state to preserve the planned final pose and action result; it never replaces performing the action in the shot.'
    system+=' If shot_identity_scope gives locked_time_of_day, start that shot string with exactly "Day, " or "Night, " as specified by the schema, then describe its action. Include no time change unless it is locked in the plan.'
    system+=' For each cross_text_candidates ID choose exactly one listed segment#shot in cross_text_choices. Each ID is issued to one segment only; that answer applies to every segment sharing the fact. The caller alone displays that original text on its carrier in the chosen shot. Do not copy it or its token in shot text.'
    system+=' For each text_shot_candidates ID, choose exactly one listed shot in text_shot_choices. Do not copy the text or its TEXT token in any shot; the caller automatically places the original lettering on its physical carrier in the selected shot only.'
    schema=_expansion_schema(episode_id, segments)
    from . import cinematic_direction as cinema
    edition={}
    if cinema.enabled(project):
        edition[cinema.KEY]=cinema.VERSION
        system+=cinema.EXECUTION
    return {**edition,'direction_policy':DIRECTION_POLICY, 'input_contract':INPUT_CONTRACT, 'response_contract':TRANSLATED_RESPONSE_CONTRACT, 'shot_authority_contract':shot_text_literals.CONTRACT, 'english_action_source_contract':1, 'expansion_time_prefix':True, 'system':system, 'payload':{'task':'video_prompts','episode_id':episode_id,'asset_directory':list(directory.values()),'shared_context_entries':[entry['value'] for entry in shared],'project_style':visual_style.snapshot(project),'segments':segments}, 'response_format':{'type':'json_schema','json_schema':{'name':'locked_video_prompt_expansion_v3_fixed_shots','strict':True,'schema':schema}}}


def request_contexts(request, project=None):
    """Reconstruct the exact per-segment fingerprint input from the compact wire."""
    payload=request['payload']; directory={a['asset_id']:a for a in payload['asset_directory']}; out={}
    previous={}
    if project is not None and any(s.get('previous_end_state_same_scene') is False and 'previous_end_state' not in s for s in payload['segments']):
        rows=segment_rows(project['storyboards'][payload['episode_id']])
        previous={sid:rows[i-1][1].get('end_state', {}) for i,(sid,_) in enumerate(rows) if i}
    for item in payload['segments']:
        context=copy_data({k:v for k,v in item.items() if k not in REQUEST_ONLY_FIELDS})
        if context.pop('previous_end_state_same_scene', None) is False and 'previous_end_state' not in context and context['segment_id'] in previous:
            # Preserve existing local fingerprints without sending cross-scene state to the model.
            context['previous_end_state']=copy_data(previous[context['segment_id']])
        if request.get('input_contract') == INPUT_CONTRACT:
            entries=payload['shared_context_entries']
            for field in SHARED_FIELDS:
                refs=context.pop(field+'_refs')
                if not isinstance(refs,list) or any(type(i) is not int or i<0 or i>=len(entries) for i in refs):
                    raise ValueError('共享上下文引用无效')
                context[field]=[copy_data(entries[i]) for i in refs]
        elif request.get('input_contract') is not None:
            raise ValueError('未知视频展开输入契约')
        context['assets']=[copy_data(directory[aid]) for aid in context.pop('asset_ids')]
        context['project_style']=copy_data(payload['project_style'])
        out[context['segment_id']]=context
    return out

def _ordered_shots(shots, count, response_contract):
    if response_contract in (RESPONSE_CONTRACT, TRANSLATED_RESPONSE_CONTRACT) and isinstance(shots, dict):
        keys = [str(index) for index in range(1, count+1)]
        if set(shots) != set(keys):
            return None
        shots = [{'shot_index':int(key), 'video_direction':shots[key]} for key in keys]
    if not isinstance(shots, list) or len(shots) != count:
        return None
    if any(not isinstance(shot, dict) or set(shot) != {'shot_index', 'video_direction'}
           or type(shot['shot_index']) is not int or not has_direction(shot['video_direction'])
           for shot in shots):
        return None
    # V1 saved a list whose explicit ordinals were used even when out of
    # order. Current/fallback list responses must follow the new prompt order.
    if response_contract == LEGACY_RESPONSE_CONTRACT:
        shots = sorted(shots, key=lambda shot: shot['shot_index'])
    return shots if all(shot['shot_index'] == index for index, shot in enumerate(shots, 1)) else None


def non_english_visual_text(value,source=None):
    # Allow only quoted, source-proven physical lettering, not Chinese
    # directions or editorial text. The rest must be English.
    if not isinstance(value,str):return True
    from .video_prompt_language import non_english_letter
    source_text=str(source or '')
    def literal(match):
        v=match.group(0);body=v[1:-1]
        prefix=value[max(0,match.start()-100):match.start()]
        if body and body in source_text and re.search(r'\b(?:text|screen|display|panel|sign|label|reads?|written|shows?|lettering)\b',prefix,re.I):
            return ''
        return v
    return bool(non_english_letter(re.sub(r'[“"][^”"\r\n]+[”"]',literal,value)))


def _owned_shot(value, shot, entries, *, require_time_prefix, identities):
    from .video_prompt_language import non_english_letter
    direction,aliases=_normalize_explicit_duplicate(value.strip(),shot,identities)
    direction,mentioned=_normalize_nonvisual(direction,shot,identities)
    normalized,unknown,malformed,_,quoted=shot_text_literals.normalize(direction,entries)
    errors=validate_translation(normalized,shot,require_time_prefix=require_time_prefix,inherited_scope=True)
    if unknown or malformed:errors.append('UNISSUED_SHOT_TEXT')
    if shot_text_literals.spoken_literal(normalized):errors.append('SPOKEN_SHOT_TEXT')
    if non_english_letter(normalized):errors.append('NON_ENGLISH_VISUAL_ACTION')
    sources,offscreen=binding_mentions_for_owned(shot)
    seen,seen_off=_translated_scope(normalized,shot)
    visible=set(shot_identity_scope(shot)['visible_bindings'])
    detail={'missing_bindings':sorted((sources&visible)-seen),'unknown_bindings':sorted(seen-visible),
            'missing_offscreen':[],'unexpected_offscreen':sorted(seen_off-offscreen),
            'unknown_text_tokens':unknown}
    notes=[(code,items) for code,items in (('DUPLICATE_OFFSCREEN_ALIAS',aliases),
                 ('NONVISUAL_REFERENCE',mentioned),('EXACT_VISUAL_LITERAL',quoted)) if items]
    return normalized,errors,detail,notes


def binding_mentions_for_owned(shot):
    from .storyboard_source_bindings import binding_mentions
    return binding_mentions(shot.get('director_plan'))


def parse(obj, episode_id, ids, snapshot, *, response_contract=LEGACY_RESPONSE_CONTRACT, request=None):
    if response_contract is None: response_contract=LEGACY_RESPONSE_CONTRACT
    if response_contract not in (LEGACY_RESPONSE_CONTRACT, RESPONSE_CONTRACT, TRANSLATED_RESPONSE_CONTRACT): raise ValueError('未知视频展开响应契约')
    if obj.get('episode_id') != episode_id or not isinstance(obj.get('segments'),list): raise ValueError('展开集数或segments不匹配')
    if set(obj) != {'episode_id','segments'}: raise ValueError('展开根字段不匹配')
    from .video_six_fields import DIALOGUE_TAG
    requested=set(ids); groups={}; accepted={}; issues=[]; corrections=[]
    plans=dict(segment_rows(snapshot['storyboards'][episode_id]))
    owned=(request or {}).get('shot_authority_contract')==shot_text_literals.CONTRACT
    retained=(request or {}).get('_retained_expansion_shots') or {}
    issued_rows={item['segment_id']:item for item in (request or {}).get('payload',{}).get('segments',[])}
    identities=_expansion_identities(request or {})
    fields = ('summary','overall_soundscape') if response_contract in (RESPONSE_CONTRACT, TRANSLATED_RESPONSE_CONTRACT) else ('summary','retention_analysis','overall_soundscape')
    action_context={r['segment_id']:r for r in (request or {}).get('payload',{}).get('segments',[])
                    if (request or {}).get('english_action_source_contract')==1 and r.get('english_action_input_sha256')}
    for row in _with_verified_rows(obj['segments'],request or {},corrections):
        if not isinstance(row,dict):
            issues.append({'code':'INVALID_ROW'}); continue
        sid=row.get('segment_id')
        if not isinstance(sid,str) or sid not in requested:
            issues.append({'code':'UNREQUESTED_SEGMENT_ID','segment_id':sid}); continue
        groups.setdefault(sid,[]).append(row)
    observed_cross={}; supplied_cross={}; invalid_cross_rows=set()
    for sid,group in groups.items():
        if len(group)!=1:continue
        entry=issued_rows.get(sid,{})
        row=group[0]
        locked=entry.get('_locked_cross_text_choices') or {}
        supplied=row.get('cross_text_choices')
        if isinstance(supplied,dict):
            for key,value in supplied.items():supplied_cross.setdefault(key,set()).add(str(value))
        if 'cross_text_choices' in row and (not isinstance(supplied,dict)
                or not entry.get('cross_text_candidates') or set(supplied)!=set(entry['cross_text_candidates'])):
            invalid_cross_rows.add(sid)
        selected=locked or (supplied if sid not in invalid_cross_rows else None) or {}
        for key,value in selected.items():
            observed_cross.setdefault(key,set()).add(str(value))
            supplied_cross.setdefault(key,set()).add(str(value))
    conflicts={key for key,values in supplied_cross.items() if len(values)>1}
    for sid, group in groups.items():
        if len(group)!=1:
            issues.append({'code':'DUPLICATE_SEGMENT_ID','segment_id':sid}); continue
        if sid in invalid_cross_rows:
            issues.append({'code':'INVALID_CROSS_TEXT_CHOICE','segment_id':sid});continue
        row=group[0]
        wanted=issued_rows.get(sid,{}).get('repair_shot_keys')
        if owned and wanted:
            returned=row.get('shots')
            if set(row)!={'segment_id','shots'} | ({'english_metadata'} if issued_rows.get(sid,{}).get('english_metadata_candidates') else set()) or not isinstance(returned,dict) or set(returned)!=set(wanted):
                issues.append({'code':'INVALID_SHOTS','segment_id':sid});continue
            base=retained.get(sid,{})
            if set(returned)&set(base):
                issues.append({'code':'INVALID_SHOTS','segment_id':sid});continue
            notes=((request or {}).get('_retained_expansion_notes') or {}).get(sid,{})
            row={**row,'shots':{**base,**returned},**notes}
        choice_spec=issued_rows.get(sid,{}).get('text_shot_candidates') or {}
        choices=(issued_rows.get(sid,{}).get('_locked_text_shot_choices') or row.get('text_shot_choices') or {})
        try:
            selected_text_directory=shot_text_literals.select_directory(issued_rows.get(sid,{}).get('shot_text_directory',{}),choice_spec,choices)
        except ValueError:
            issues.append({'code':'INVALID_TEXT_SHOT_CHOICE','segment_id':sid});continue
        cross_spec=issued_rows.get(sid,{}).get('_cross_text_dependencies') or issued_rows.get(sid,{}).get('cross_text_candidates') or {}
        locked_cross=issued_rows.get(sid,{}).get('_locked_cross_text_choices') or {}
        cross_selected={key:locked_cross.get(key,next(iter(observed_cross.get(key,())),None)) for key in cross_spec}
        try:
            if conflicts.intersection(cross_spec):raise ValueError('跨段选择不一致。')
            selected_text_directory,cross_assignments=shot_text_literals.select_cross_directory(selected_text_directory,issued_rows.get(sid,{}).get('_cross_text_local') or {},cross_spec,cross_selected,sid)
        except (ValueError,KeyError,TypeError):
            issues.append({'code':'INVALID_CROSS_TEXT_CHOICE','segment_id':sid});continue
        row=dict(row);row.pop('text_shot_choices',None);row.pop('cross_text_choices',None)
        field_notes=[]
        if response_contract == TRANSLATED_RESPONSE_CONTRACT:
            row=dict(row)
            for field in fields:
                if row.get(field) is None or isinstance(row.get(field),str) and not row[field].strip():
                    row[field]=_SUMMARY_FALLBACK if field=='summary' else 'N/A'
                    field_notes.append({'code':'CONFLICTING_OPTIONAL_PROSE','segment_id':sid,'field':field,'reason':'empty'})
        metadata_issued=issued_rows.get(sid,{}).get('english_metadata_candidates') or {}
        if metadata_issued:
            from .video_english_metadata import validate_candidates
            try: metadata_translations=validate_candidates(metadata_issued,row.get('english_metadata'))
            except ValueError:
                issues.append({'code':'INVALID_ENGLISH_METADATA','segment_id':sid});continue
            row=dict(row);row.pop('english_metadata')
        else: metadata_translations={}
        if set(row) != {'segment_id','shots',*fields} or any(not isinstance(row.get(k),str) or not row[k].strip() for k in fields):
            issues.append({'code':'INVALID_SEGMENT_FIELDS','segment_id':sid});continue
        shots = _ordered_shots(row['shots'], len(plans[sid].get('shots', [])), response_contract)
        if shots is None:
            issues.append({'code':'INVALID_SHOTS','segment_id':sid});continue
        if not owned and sid in action_context and any(non_english_visual_text(shot['video_direction'],action_context[sid].get('required_visual_actions')) for shot in shots):
            issues.append({'code':'NON_ENGLISH_VISUAL_ACTION','segment_id':sid,'detail':'Translate every non-dialogue shot action into English, keep only exact in-world writing.'});continue
        if sid in action_context:
            for field in fields:
                if non_english_visual_text(row[field]):
                    row[field]=_SUMMARY_FALLBACK if field=='summary' else 'N/A'
                    field_notes.append({'code':'CONFLICTING_OPTIONAL_PROSE','segment_id':sid,'field':field,'reason':'non_english_prose'})
        prose = [shot['video_direction'] for shot in shots]
        if response_contract != TRANSLATED_RESPONSE_CONTRACT:
            prose.extend(row[k] for k in fields)
        if not owned and any(DIALOGUE_TAG.search(value) for value in prose):
            issues.append({'code':'UNAUTHORIZED_DIALOGUE_MARKUP','segment_id':sid});continue
        result=copy.deepcopy({**row,'shots':shots})
        if metadata_translations:result['english_metadata_translations']=metadata_translations
        if response_contract == TRANSLATED_RESPONSE_CONTRACT:
            from .storyboard_source_bindings import binding_mentions
            segment_shots=plans[sid].get('shots', [])
            scopes=[{v.get('binding_ref') for v in shot.get('visible_characters', []) if v.get('binding_ref')} for shot in segment_shots]
            all_refs=set().union(*scopes) if scopes else set()
            row_issues=[]; row_corrections=[]
            for shot, source_shot, allowed in zip(result['shots'], segment_shots, scopes):
                idx=shot['shot_index']
                if owned:
                    entries=selected_text_directory.get(str(idx),[])
                    direction,errors,details,notes=_owned_shot(shot['video_direction'],source_shot,entries,
                        require_time_prefix=bool((request or {}).get('expansion_time_prefix')),identities=identities)
                    shot['video_direction']=direction
                    for code in errors:
                        issue={'code':code,'segment_id':sid,'shot_index':idx}
                        if code=='TRANSLATION_BINDING_SCOPE':
                            issue.update({k:details[k] for k in ('missing_bindings','unknown_bindings')})
                        if code=='TRANSLATION_OFFSCREEN_SCOPE':
                            issue.update({k:details[k] for k in ('missing_offscreen','unexpected_offscreen')})
                        if code=='UNISSUED_SHOT_TEXT':issue['unknown_text_tokens']=details['unknown_text_tokens']
                        if code in ('TRANSLATION_TIME_OF_DAY','TRANSLATION_TIME_PREFIX'):
                            issue.update(expected_time_of_day=_time_of_direction(source_shot.get('director_plan')),
                                         actual_time_of_day=_time_of_direction(direction))
                        if code=='NON_ENGLISH_VISUAL_ACTION':
                            issue['detail']='Translate non-dialogue actions to English; emit only issued text placeholders on their physical carriers.'
                        row_issues.append(issue)
                    for code,items in notes:
                        row_corrections.append({'code':code,'segment_id':sid,'shot_index':idx,'items':items})
                    continue
                direction=shot['video_direction'].strip()
                direction, normalized = _normalize_explicit_duplicate(direction, source_shot, identities)
                if normalized:
                    shot['video_direction'] = direction
                    row_corrections.append({'code':'DUPLICATE_OFFSCREEN_ALIAS','segment_id':sid,
                                            'shot_index':shot['shot_index'],'removed_bindings':normalized})
                direction, mentioned = _normalize_nonvisual(direction, source_shot, identities)
                if mentioned:
                    shot['video_direction'] = direction
                    row_corrections.append({'code':'NONVISUAL_REFERENCE','segment_id':sid,
                                            'shot_index':shot['shot_index'],'removed_bindings':mentioned})
                found, found_offscreen = _translated_scope(direction, source_shot)
                errors=validate_translation(direction,source_shot,require_time_prefix=bool((request or {}).get('expansion_time_prefix')))
                for code in errors:
                    problem={'code':code,'segment_id':sid,'shot_index':shot['shot_index']}
                    if code=='TRANSLATION_BINDING_SCOPE':
                        problem.update(missing_bindings=sorted(allowed-found),unknown_bindings=sorted(found-allowed))
                    if code=='TRANSLATION_OFFSCREEN_SCOPE':
                        _, expected_offscreen = binding_mentions(source_shot.get('director_plan'))
                        problem.update(missing_offscreen=sorted(expected_offscreen-found_offscreen),
                                       unexpected_offscreen=sorted(found_offscreen-expected_offscreen))
                    if code in ('TRANSLATION_TIME_OF_DAY','TRANSLATION_TIME_PREFIX'):
                        problem.update(expected_time_of_day=_time_of_direction(source_shot.get('director_plan')),
                                       actual_time_of_day=_time_of_direction(direction))
                    row_issues.append(problem)
            if row_issues:
                issues.extend(row_issues);continue
            corrections.extend(row_corrections)
            # The full shot translation is not optional prose: never replace it
            # with N/A because a valid translation mentions time or a planned cut.
            for field in fields:
                value=result[field]
                conflict=_optional_conflict(value,field)
                if DIALOGUE_TAG.search(value) or re.search(r'<\s*/?\s*(?:Audio|Video)\s+\d+\s*>',value,re.I):
                    conflict='reserved_control_tag'
                elif set(_BINDING_TOKEN.findall(value))-all_refs:
                    conflict='unbound_reference'
                if conflict=='time_of_day' and field=='summary' and _summary_matches_locked_time(result[field],segment_shots):
                    conflict=None
                if conflict:
                    issues.append({'code':'CONFLICTING_OPTIONAL_PROSE','segment_id':sid,'field':field,'reason':conflict})
                    result[field]=_SUMMARY_FALLBACK if field=='summary' else 'N/A'
        else:
            _clean_optional_prose(result, fields, issues)
            _clean_unknown_bindings(result, plans[sid], issues)
        if response_contract in (RESPONSE_CONTRACT, TRANSLATED_RESPONSE_CONTRACT):
            result['response_contract']=response_contract
        if sid in action_context:
            result['english_action_input_sha256']=action_context[sid]['english_action_input_sha256']
        if owned:
            result['shot_authority_contract']=shot_text_literals.CONTRACT
            result['shot_text_directory']=copy.deepcopy(selected_text_directory)
            if choice_spec:result['text_shot_choices']=copy.deepcopy(choices)
            if cross_spec:
                result['cross_text_choices']=copy.deepcopy(cross_selected)
                result['cross_text_assignments']=copy.deepcopy(cross_assignments)
        if (state_notes:=issued_rows.get(sid,{}).get('wardrobe_state_by_shot')):
            from .shot_wardrobe_state import apply as preserve_layers
            preserve_layers(result,state_notes,plans[sid])
        issues.extend(field_notes)
        accepted[sid]=result
    return {'segments':accepted,'missing_segment_ids':[sid for sid in ids if sid not in accepted],
            'issues':issues, **({'technical_corrections':corrections} if corrections else {})}

def parse_incomplete_stream(raw, episode_id, ids, snapshot, *, response_contract=LEGACY_RESPONSE_CONTRACT, request=None):
    """Recover only complete, individually valid rows from an interrupted JSON prefix."""
    if not isinstance(raw, str): raise ValueError('响应不是文本')
    # Only accept the unambiguous root prefix with episode_id before segments.
    # A partial root cannot otherwise prove which episode produced its rows.
    match=re.match(r'^\s*\{\s*"episode_id"\s*:\s*("(?:[^"\\]|\\.)*")\s*,\s*"segments"\s*:\s*\[',raw)
    if not match or json.loads(match.group(1)) != episode_id: raise ValueError('不完整回执缺少明确的集数和片段数组')
    def unique(pairs):
        result={}
        for key,value in pairs:
            if key in result: raise ValueError('响应对象包含重复字段')
            result[key]=value
        return result
    decoder=json.JSONDecoder(object_pairs_hook=unique);pos=match.end();rows=[]
    while True:
        while pos<len(raw) and raw[pos].isspace():pos+=1
        if pos>=len(raw) or raw[pos]==']':break
        try:row,end=decoder.raw_decode(raw,pos)
        except json.JSONDecodeError:break
        rows.append(row);pos=end
        while pos<len(raw) and raw[pos].isspace():pos+=1
        if pos>=len(raw) or raw[pos]==']':break
        if raw[pos]!=',':raise ValueError('片段之间的格式无效')
        pos+=1
    return parse({'episode_id':episode_id,'segments':rows},episode_id,ids,snapshot,
                 response_contract=response_contract,request=request)

def _visible_chorus(context,groups):
    # Apply only to new expansions, after the locked plan's fingerprint matches.
    # The renderer uses a turn-level list, so each shot of a continued turn must agree.
    if not groups:return {}
    actors={b['binding_ref']:b['person_ref'] for b in context['bindings'] if b.get('person_ref')}
    approved={};blocked=set()
    for shot in context['plan'].get('shots',()):
        present=[actors.get(v.get('binding_ref')) for v in shot.get('visible_characters',())]
        for line in shot.get('dialogue',()):
            tid=line.get('turn_ref')
            refs=groups.get(tid)
            if not refs:continue
            from .dialogue_binding import visible_unison
            if line.get('delivery','source')!='source' or not visible_unison(refs,present,line.get('addressee_ref')):
                blocked.add(tid)
            else:approved[tid]=list(refs)
    return {k:v for k,v in approved.items() if k not in blocked}


def apply(project, job, parsed):
    eid=job['episode_id']; board=project.get('storyboards',{}).get(eid)
    if not board or not plan_current(project,eid): return []
    payload=native.storyboard_request(project,eid,payload_only=True,with_source=True)['payload']; applied=[]
    current_cross = current_saved = None
    rows=segment_rows(board)
    lookup=_batch_payload(payload,rows,len(parsed['segments']))
    for sid, row in parsed['segments'].items():
        try: context=segment_context(project,eid,sid,lookup)
        except (KeyError,ValueError,TypeError): continue
        issued = job['expansion_input_sha256'].get(sid)
        if not plan_current(project,eid) or issued not in _context_fingerprints(context, lazy=True):
            continue
        previous=(board.get('prompt_expansion') or {}).get(sid)
        if previous:
            # The issued fingerprint just matched this exact context, including legacy variants.
            # Always validate the saved directions before letting a prior receipt win.
            if previous.get('input_sha256') == issued:
                matches = saved_directions_current(previous, sid, context['plan'])
            else:
                matches = expansion_matches(project,eid,sid,lookup,segment=context['plan'])
            if matches:
                if previous.get('source_job_id')==job['id']:
                    applied.append(sid)
                continue
        if row.get('cross_text_assignments'):
            if current_cross is None:
                current_cross, current_saved = _cross_text_state(project, eid, rows, payload,lookup)
            conflict=False
            for fact in row['cross_text_assignments'].values():
                key=(fact.get('source_paragraph_id'),fact.get('text'),fact.get('carrier'))
                current=current_cross.get(key) or {}
                target=fact.get('selected'); owner=target.rsplit('#',1)[0] if isinstance(target,str) and '#' in target else None
                if (not current or target not in current['contexts'] or current['locked'] not in (None,target)
                        or (owner in current_saved and current['locked']!=target)):
                    conflict=True;break
            if conflict:continue
        saved=copy.deepcopy(row)
        from .director_coaching import DIRECTION_POLICY
        saved.pop('direction_policy', None)
        from . import cinematic_direction as cinema
        saved.pop(cinema.KEY,None)
        if cinema.enabled(job.get('request') or {}):
            saved[cinema.KEY]=cinema.VERSION
        if (job.get('request') or {}).get('direction_policy') == DIRECTION_POLICY:
            saved['direction_policy'] = DIRECTION_POLICY
        chorus=_visible_chorus(context,payload.get('collective_speakers'))
        if chorus:
            performance=saved.setdefault('performance',{})
            explicit=performance.setdefault('visible_chorus',{})
            for tid,members in chorus.items():explicit.setdefault(tid,members)
        board.setdefault('prompt_expansion',{})[sid]={'input_sha256':issued,'layer_input_version':1,'source_job_id':job['id'],'result':saved}
        if current_cross is not None:
            current_saved[sid] = board['prompt_expansion'][sid]
            shot_text_literals.remember_text_ownership(current_cross, sid, row)
        applied.append(sid)
    return applied

def materialize(project, episode_id, segment_id, segment, payload=None):
    current=materialize_if_current(project,episode_id,segment_id,segment,payload)
    if current is None: raise ValueError('分镜段视频提示词待展开')
    return current


def materialize_if_current(project, episode_id, segment_id, segment, payload=None):
    if not expansion_matches(project,episode_id,segment_id,payload): return None
    result=project['storyboards'][episode_id]['prompt_expansion'][segment_id]['result']
    out=copy.deepcopy(segment)
    for row in result['shots']: out['shots'][row['shot_index']-1]['video_direction']=row['video_direction']
    out['video_prompt_fields']={k:result[k] for k in ('cinematic_direction','direction_policy','summary','retention_analysis','overall_soundscape','response_contract','visual_source_staging','english_action_input_sha256','shot_authority_contract','shot_text_directory','text_shot_choices','english_metadata_translations') if k in result}
    if 'performance' in result:
        out['video_prompt_fields']['performance'] = copy.deepcopy(result['performance'])
    out['video_prompt_fields']['non_diegetic_music']='N/A'
    return out
