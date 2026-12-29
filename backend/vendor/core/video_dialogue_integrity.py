"""Literal execution-prompt coverage of already approved timed dialogue.

No inference, translation, paid calls or source-script resegmentation. Recovery
only adds a precisely bound speech ledger when none of a segment's spoken text
was embedded. Partially embedded or manually overridden text needs human review.
"""
import hashlib
import html
import json
import math
import re

POLICY = 'TIMED_DIALOGUE_PROMPT_V1'
BEGIN = '<!-- TIMED_DIALOGUE_PROMPT_V1 -->'
END = '<!-- /TIMED_DIALOGUE_PROMPT_V1 -->'
RULE = '''EXECUTION DIALOGUE CONTRACT: The detailed_description field itself must
contain EVERY shots[].dialogue[].text literally, once in source/timeline order,
inside <d>...</d> (escape literal < > & inside speech as XML text). Beside each
utterance put its actual speaker, start/end seconds and voice_mode. English
directions do not translate Chinese dialogue. "Say the first line", "exact
dialogue record", "her reply" and similar references cannot replace the words.
Off-screen speech belongs to its original speaker; visible listeners keep their
mouths closed. Internal thoughts/voice_over do not create visible lip-sync.
Labels/timing are instructions only, never spoken or displayed as subtitles.
No dialogue may be added for a silent shot. Preserve the supplied exact words.
'''


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def lines(segment):
    from storyboard_reference_scope_policy import segment_enabled,dialogue_lines
    if segment_enabled(segment):return dialogue_lines(segment)
    shots = segment.get('shots') or []
    if isinstance(shots, str):
        shots = json.loads(shots)
    result = []
    for number, shot in enumerate(shots, 1):
        for line in shot.get('dialogue') or []:
            if (not isinstance(line, dict) or not isinstance(line.get('text'), str)
                    or not line['text'].strip() or not isinstance(line.get('speaker'), str)
                    or not line['speaker'].strip() or line.get('voice_mode') not in
                    {'spoken', 'off_screen', 'voice_over', 'internal'}):
                raise ValueError('分镜对白字段不完整，请先核对分镜，未自动补写。')
            lo, hi = line.get('start'), line.get('end')
            if (any(isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t) for t in (lo, hi))
                    or hi <= lo or lo < shot['start'] or hi > shot['end']):
                raise ValueError('分镜对白时间无效，请先核对分镜，未自动补写。')
            result.append({'shot': number, **line})
    return result


def coverage(segment, prompt):
    from storyboard_reference_scope_policy import segment_enabled,POLICY as reference_policy
    if segment_enabled(segment):
        return {'ok':None,'reviewed':False,'review_scope':reference_policy,'code':'NOT_REVIEWED','expected':None,'present':None,'can_append':False}
    from v2_h3_prompt_envelope import parse_envelope
    expected = lines(segment)
    fields = parse_envelope(prompt)
    if fields is None:
        raise ValueError('需先核对六字段视频提示词格式，未自动修改。')
    detail = fields['detailed_description']
    from h3_speech_render_policy import enabled as speech_enabled,language
    if speech_enabled(segment):
        tagged=re.findall(r'<d>(.*?)</d>',detail,re.S)
        actual=[html.unescape(x) for x in tagged]
        wanted=['['+language(line,segment)+'] '+line['text'] for line in expected]
        exact=actual==wanted and len(re.findall(r'</?d(?=\s|>|/|$)',detail))==2*len(actual)
        return {'ok':exact,'expected':len(expected),'present':len(actual),'code':None if exact else 'VIDEO_DIALOGUE_TAG_MISMATCH','can_append':False}
    # Unescape exactly once: a line can itself contain literal entity text.
    tagged = re.findall(r'<d>(.*?)</d>', detail, re.S)
    if '<d>' in detail or '</d>' in detail:
        actual = [html.unescape(x) for x in tagged]
        exact = actual == [x['text'] for x in expected]
        return {'ok': exact, 'expected': len(expected), 'present': len(actual),
                'code': None if exact else 'VIDEO_DIALOGUE_TAG_MISMATCH',
                'can_append': bool(expected) and not actual and '<d>' not in detail and '</d>' not in detail}
    # Preserve historical non-tagged prompts that already contain the words.
    # Inspect only executable directions; summaries are not a speech script.
    position = 0
    present = 0
    for line in expected:
        where = detail.find(line['text'], position)
        if where >= 0:
            present += 1
            position = where + len(line['text'])
    anywhere = sum(line['text'] in prompt for line in expected)
    ok = present == len(expected)
    return {'ok': ok, 'expected': len(expected), 'present': present,
            'code': None if ok else 'VIDEO_DIALOGUE_MISSING',
            'can_append': bool(expected) and anywhere == 0 and BEGIN not in prompt and END not in prompt}


def require(segment, prompt):
    from storyboard_reference_scope_policy import segment_enabled
    if segment_enabled(segment):return coverage(segment,prompt)
    from dialogue_action_policy import require_clean
    require_clean(segment)
    result = coverage(segment, prompt)
    if not result['ok']:
        raise ValueError('VIDEO_DIALOGUE_MISSING: 视频提示词未完整包含分镜对白或顺序不一致；'
                         '请暂停项目，在制作视频页使用“检查并补齐对白”，核对后再提交。')
    return result


def append_missing(segment, prompt):
    from storyboard_reference_scope_policy import segment_enabled
    if segment_enabled(segment):return prompt
    from v2_h3_prompt_envelope import parse_envelope, format_envelope
    result = coverage(segment, prompt)
    if result['ok']:
        return prompt
    if not result['can_append']:
        raise ValueError('提示词已有部分对白、标签冲突或重复，请人工核对；未自动覆盖。')
    fields = parse_envelope(prompt)
    speech = [BEGIN,
        'Exact timed speech for the existing shot directions. References above to a first line, '
        'continuation or reply mean ONLY the corresponding utterances below, once at the listed '
        'times. Speak only the content inside the dialogue tags, never labels. Do not display it as text.']
    for index, line in enumerate(lines(segment), 1):
        mouth = ('Only this visible speaker lip-syncs; other people remain silent.' if line['voice_mode'] == 'spoken'
                 else 'Visible listeners keep mouths closed; only the named off-screen speaker is audible.' if line['voice_mode'] == 'off_screen'
                 else 'Narration is heard without visible mouth movement.' if line['voice_mode'] == 'voice_over'
                 else 'This is the named person\'s inner voice; their visible mouth and listeners\' mouths stay closed.')
        speech.append(f"Utterance {index}, Shot {line['shot']}, {line['start']:g}–{line['end']:g} seconds; "
                      f"speaker={line['speaker']}; voice_mode={line['voice_mode']}. {mouth}\n"
                      f"<d>{html.escape(line['text'], quote=False)}</d>")
    speech.append(END)
    fields['detailed_description'] += '\n\n' + '\n'.join(speech)
    fixed = format_envelope(fields)
    require(segment, fixed)
    return fixed


def binding(row):
    return hashlib.sha256(_dump(dict(row)).encode('utf8')).hexdigest()
