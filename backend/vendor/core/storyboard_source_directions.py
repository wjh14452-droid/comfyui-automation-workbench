"""New frozen structural source directions; old storyboard jobs keep their grammar."""
import re
KEY='storyboard_source_direction_policy'
POLICY='STRUCTURAL_SOURCE_DIRECTIONS_V1'

def enabled(context):
    if KEY in context and context[KEY]!=POLICY:raise ValueError('Unsupported frozen source direction policy')
    return context.get(KEY)==POLICY

def check_job(job):
    payload,versions=job.get('payload',{}),job.get('versions',{})
    if KEY not in payload and KEY not in versions:return False
    if payload.get(KEY)!=POLICY or versions.get(KEY)!=POLICY:
        raise ValueError('Source direction policy differs from frozen task versions')
    return True

def label(value,legacy,*,numbered=False,source_policy=None):
    from production_source_projection import MODERN_POLICIES, grammar
    if source_policy in MODERN_POLICIES:
        parsed=grammar(source_policy).parse_label(value,numbered=numbered)
        if parsed is None:raise ValueError('Source speaker syntax unresolved')
        from production_source_projection import storyboard_voice_mode
        return parsed['name'],storyboard_voice_mode(value,legacy(parsed['name'])[1],numbered=numbered,policy=source_policy),list(parsed['directions'])
    from source_voice_syntax_v3 import parse_label
    if numbered:
        from source_numbered_speaker_compat import parse_label
    parsed=parse_label(value)
    if parsed is None:raise ValueError('Source speaker syntax unresolved')
    # Preserve the established voice spelling semantics; remove only exact
    # verified performance spans before the existing voice parser.
    cleaned=value
    for span in reversed(parsed['direction_spans']):cleaned=cleaned[:span['start']]+cleaned[span['end']:]
    _,mode=legacy(cleaned)
    return parsed['name'],mode,list(parsed['directions'])

def prefix(text,start,*,path,issues,source_policy=None):
    from source_voice_syntax_v3 import _annotations,VOICE_CLAIM
    from source_voice_syntax import VOICE
    try:
        from production_source_projection import MODERN_POLICIES,grammar
        if source_policy in MODERN_POLICIES:
            syntax=grammar(source_policy)
            spans,used=syntax.annotations(text[start:].rstrip('\r\n'),start,prefix_only=True)
            notes=[]
            for span in spans:
                mode,direction=syntax._meaning(span)
                if mode:raise ValueError('INLINE_SOURCE_VOICE_REQUIRES_SPEAKER_LINE')
                if direction:notes.append(direction['text'])
            return start+used,notes
        spans,used=_annotations(text[start:].rstrip('\r\n'),start,prefix_only=True)
        for span in spans:
            key=re.sub(r'[ \t_\-]+','',span['text']).casefold()
            if key in VOICE or VOICE_CLAIM.search(span['text']):raise ValueError('INLINE_SOURCE_VOICE_UNRESOLVED')
        return start+used,[s['text'] for s in spans]
    except ValueError as error:
        issues.append({'code':'SOURCE_SPEECH_DIRECTION_UNRESOLVED','path':path,'message':str(error)})
        return start,[]

def ranges(block,*,numbered=False):
    from source_voice_syntax_v3 import line
    from production_source_projection import BLOCK_KEY,MODERN_POLICIES,grammar
    source_policy=block.get(BLOCK_KEY,{}).get('policy')
    current=source_policy in MODERN_POLICIES
    marked = block.get(BLOCK_KEY, {}).get('marked_dialogue')
    if marked:
        from source_voice_syntax_v5 import mask_action_marks
    if current:
        line=lambda value:grammar(source_policy).line(value,numbered=numbered)
    elif numbered:
        from source_numbered_speaker_compat import line
    result=[];offset=0
    for raw in block['text'].splitlines(keepends=True):
        value=raw.rstrip('\r\n')
        if value.strip():
            parsed=line(mask_action_marks(value) if marked else value)
            if parsed is not None:
                for span in parsed['performance_spans']:
                    result.append((offset+span['start'],offset+span['end'],'speaker_label_direction' if span['location']=='speaker_label' else 'speech_leading_direction'))
            else:
                issues=[];end,notes=prefix(value,0,path='source.'+str(block['id']),issues=issues,source_policy=source_policy if current else None)
                if issues:raise ValueError(issues[0]['message'])
                if notes:
                    if current:
                        from source_voice_syntax_v4 import annotations as _annotations
                    else:
                        from source_voice_syntax_v3 import _annotations
                    spans,_=_annotations(value,0,prefix_only=True)
                    result.extend((offset+s['start'],offset+s['end'],'speech_leading_direction') for s in spans)
        offset+=len(raw)
    return result
