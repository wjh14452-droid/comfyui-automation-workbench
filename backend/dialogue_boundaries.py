"""Lexical offset boundaries only; never rewrite speech or choose dramatic timing."""
import re

LEGACY_POLICY = 'R52_DIALOGUE_LEXICAL_BOUNDARIES_V1'
PUNCTUATION_POLICY = 'R52_DIALOGUE_LEXICAL_BOUNDARIES_V2'
POLICY = 'R52_DIALOGUE_PHRASE_BOUNDARIES_V3'
_CLOSING = frozenset('，。！？；、：,.!?;…）】」』》”’')
_OPENING = frozenset('（【「『《“')
# Latin words, contractions and hyphenated words, including decomposed accents.
WORD = re.compile(r"[A-Za-z\u00c0-\u024f0-9][A-Za-z\u00c0-\u024f0-9\u0300-\u036f]*(?:['’\-][A-Za-z\u00c0-\u024f0-9][A-Za-z\u00c0-\u024f0-9\u0300-\u036f]*)*")
_PAUSE = re.compile(r'[。！？；，、!?;]+[”’"」』）)\]]?[ \t]*|[.,][ \t]+')
INSTRUCTION = ('\n'+POLICY+': Keep English/Latin words, contractions and hyphenated words intact across BOTH shots and ten-second segments. '
    'Plan natural complete phrases and quiet pauses first, then place camera cuts and character offsets. '
    'For turns with safe_split_offsets, any internal part_start/part_end must use one of these supplied Unicode-codepoint offsets. '
    'These offsets are optional. Prefer a finished sentence or complete phrase at its original punctuation. Keep closing punctuation with the preceding words and opening punctuation with the next words. '
    'If a word/phrase cannot fit naturally, move the planned cut or allocate more time/segments; never split a word, rush, omit or rewrite speech. '
    'Listener reactions and empty-scene cutaways remain allowed with the same continuous speaker, using complete words on each side of the cut. '
    'Preserve all spaces and punctuation in adjacent exact ranges; do not normalize the source.\n')

def spans(text):
    return [(m.start(), m.end()) for m in WORD.finditer(text)]

def punctuation_cut(text, offset):
    return (0 < offset < len(text)
            and (text[offset] in _CLOSING or text[offset - 1] in _OPENING))


# After a complete sentence, keep a short English subject with its finite
# auxiliary. Both sides of whitespace denote the same spoken boundary.
_DANGLING = re.compile(r'''(?:^|(?<=[.!?]))\s*(?:(?i:but|and|so|yet)\s+)?(?:[A-Z][a-z]+|I|he|she|we|they|you|it)(?P<gap>\s+)(?=(?i:do(?:es)?(?:n['’]t)?|did(?:n['’]t)?|can(?:not|['’]t)?|will|won['’]t|is(?:n['’]t)?|are(?:n['’]t)?|was|were|has|have|had|would|should|could)\b)''')
def subject_gaps(text):
    return {pos for match in _DANGLING.finditer(text) for pos in range(match.start('gap'),match.end('gap')+1)}

def prepare(payload):
    payload['dialogue_boundary_policy'] = POLICY
    for turn in payload.get('required_dialogue', []):
        text = turn.get('text', '')
        blocked = {i for a, b in spans(text) for i in range(a + 1, b)}
        blocked.update(subject_gaps(text))
        allowed = [i for i in range(1, len(text)) if i not in blocked and not punctuation_cut(text, i)]
        if text:
            turn['safe_split_offsets'] = allowed
        pauses = [match for match in _PAUSE.finditer(text) if match.end() in allowed]
        if pauses:
            pauses.sort(key=lambda match: (match[0][0] not in '.!?。！？', match.end()))
            turn['pause_candidate_offsets'] = [match.end() for match in pauses]

def issues(candidate, payload):
    policy = payload.get('dialogue_boundary_policy')
    if policy not in (POLICY, PUNCTUATION_POLICY, LEGACY_POLICY):
        return []  # Historical frozen requests keep their original contract.
    turns = {t['turn_ref']:t for t in payload.get('required_dialogue', [])}
    bounds = {ref:spans(t.get('text','')) for ref,t in turns.items()}
    gaps = {ref:subject_gaps(t.get('text','')) for ref,t in turns.items()} if policy == POLICY else {}
    out = []
    for si,item in enumerate(candidate.get('segments', [])):
        for shi,shot in enumerate(item.get('segment',item).get('shots', [])):
            for li,line in enumerate(shot.get('dialogue', [])):
                ref = line.get('turn_ref')
                if ref not in turns: continue
                text = turns[ref].get('text','')
                for field in ('part_start','part_end'):
                    pos = line.get(field)
                    if type(pos) is not int: continue
                    for a,b in bounds[ref]:
                        if a < pos < b:
                            out.append({'code':'DIALOGUE_WORD_BOUNDARY','segment_index':si,'shot_index':shi,
                                'line_index':li,'turn_ref':ref,'field':field,'offset':pos,'word':text[a:b],
                                'word_start':a,'word_end':b})
                            break
                    else:
                        if pos in gaps.get(ref, ()):
                            out.append({'code':'DIALOGUE_SUBJECT_BOUNDARY','segment_index':si,'shot_index':shi,'line_index':li,'turn_ref':ref,'field':field,'offset':pos,'word':text[max(0,pos-15):pos+15]})
                        elif policy != LEGACY_POLICY and punctuation_cut(text, pos):
                            out.append({'code':'DIALOGUE_PUNCTUATION_BOUNDARY','segment_index':si,
                                'shot_index':shi,'line_index':li,'turn_ref':ref,'field':field,
                                'offset':pos,'word':text[pos-1:pos+1]})
    return out

def check(candidate, request):
    found = issues(candidate, request.get('payload', {}))
    if found:
        details = '; '.join(f"段{x['segment_index']+1}/镜{x['shot_index']+1} {x['turn_ref']} {x['field']}={x['offset']} ({x['word']})" for x in found)
        message = '对白在单词内部断句' if any(row['code']=='DIALOGUE_WORD_BOUNDARY' for row in found) else '对白断句把标点与原句分开'
        if any(row['code']=='DIALOGUE_SUBJECT_BOUNDARY' for row in found):message='对白把句首主语与后面的助动词拆开，请在前一句句末或完整短语处断句'
        raise ValueError(message+'：'+details)
