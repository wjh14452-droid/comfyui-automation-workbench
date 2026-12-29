"""Frozen ordered source turns and exact substring expansion; no repair/I/O."""
from copy import deepcopy
import hashlib,json,math,re

POLICY='R47_ORDERED_SOURCE_TURN_LEDGER_V1'
PROJECTION_POLICY='R47_SOURCE_TURN_PART_EXPANSION_V1'
API_FIELDS={'turn_ref','part_start','part_end','delivery','start','end'}
EXPANDED_FIELDS=('source_paragraph_id','speaker_ref','voice_mode','text','start','end')

# These fields reproduce the draft hashes already used by saved R52 plans.
# Future projection fields are deliberately outside this historical layout.
_PRODUCTION_FIELDS = ('block_id chinese display_speaker english identity source_label source_speaker '
                      'source_text speaker spoken_text translation_needed voice_mode').split()
_HISTORICAL_FIELDS = {
    (): ('analysis_materials blocks content_review context episodes exact_match format_version issues language '
         'parser_contract production production_mode source_projection_contract source_sha256 '
         'source_visual_label_policy status version').split(),
    ('blocks',): ('analysis_only end id kind physical_writing production production_source_projection '
                  'production_text source_performance source_utterances speaker start text uncertain '
                  'voice_source').split(),
    ('episodes',): 'name block_ids text'.split(),
    ('issues',): 'id text kind speaker'.split(),
    ('blocks', 'production'): _PRODUCTION_FIELDS,
    ('blocks', 'production_source_projection'): 'policy source_text_sha256 marked_dialogue'.split(),
    ('blocks', 'source_utterances'): 'speaker voice_mode spoken_text start end line_index'.split(),
    ('blocks', 'source_performance'): 'start end text source_text location speaker voice_mode source_text_sha256'.split(),
    ('production',): ('characters dialogue_count existing_english_count issues language preview '
                       'translation_count version voiceover_count').split(),
    ('production', 'characters'): 'aliases identity name'.split(),
    ('production', 'preview'): _PRODUCTION_FIELDS,
}


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def reject(code,path,message,**facts):
    # Keep the native source-dialogue error family for existing classification;
    # precise turn/range facts remain diagnostics, never a new recovery phase.
    from storyboard_v4_speech_ledger import SpeechLedgerRejected
    raise SpeechLedgerRejected(code,path,message,**facts)


def _historical_draft(value, path=()):
    if isinstance(value, list):
        return [_historical_draft(item, path) for item in value]
    if isinstance(value, dict):
        names = _HISTORICAL_FIELDS.get(path, value)
        return {key: _historical_draft(value[key], (*path, key)) for key in names if key in value}
    return value


def _turn_ref(source_sha256, index, row):
    return 'TURN_' + digest([source_sha256, index, row['source_paragraph_id'],
                             row['speaker_ref'], row['voice_mode'], row['text']])[:24]


def source_identity(draft, episode_id, turns, saved_refs):
    """Use source content for new IDs and recognize proven historical IDs on saved plans."""
    stable = digest(['R52_SOURCE_TURN_IDENTITY_V1', episode_id, draft['source_sha256']])
    if not saved_refs or not turns:
        return stable
    saved_refs = set(saved_refs)

    def matches(source_sha):
        return sum(_turn_ref(source_sha, index, turn) in saved_refs for index, turn in enumerate(turns))

    if matches(stable) == len(turns):
        return stable
    historical = _historical_draft(draft)
    classified = digest(historical)
    for block in historical['blocks']:
        block.pop('voice_source', None)
    older = digest(historical)
    # Accept an older recipe only if its derived IDs occur on the saved plan.
    # Do not infer a correspondence from line position or the length of the text.
    candidates = dict.fromkeys((stable, classified, older, digest(draft)))
    return max(candidates, key=matches)


def restore_lettered_turn_ids(ledger, draft, episode_id, dialogue, saved_refs):
    """An older board omitted letter-suffixed roles. Prove its original IDs
    from the complete older sequence, without removing any newly found lines.
    The caller rebuilds the ledger index and checksum after speaker resolution.
    """
    if not saved_refs:return
    from source_numbered_speaker_compat import lettered_speaker
    kept=[i for i,row in enumerate(dialogue) if not lettered_speaker(row.get('speaker'))]
    if not kept or len(kept)==len(dialogue) or len(kept)>len(saved_refs):return
    old=[dialogue[i] for i in kept]
    sha=source_identity(draft,episode_id,old,saved_refs)
    refs=[_turn_ref(sha,i,row) for i,row in enumerate(old)]
    if not set(refs).issubset(saved_refs):return
    for index,ref in zip(kept,refs):
        ledger['turns'][index]['turn_ref']=ref


def build(required_dialogue,*,source_sha256):
    """Enhance original caller rows without discarding performance metadata.

    Offsets count Python/Unicode codepoints in the exact original audible text,
    not UTF-16 units, bytes, paragraph text, speaker labels or normalized text.
    """
    if not isinstance(source_sha256,str)or re.fullmatch('[0-9a-f]{64}',source_sha256)is None:
        reject('SOURCE_TURN_LEDGER','source_sha256','Frozen source hash required')
    if not isinstance(required_dialogue,list):reject('SOURCE_TURN_LEDGER','required_dialogue','Ordered original source rows required')
    turns=[]
    for index,original in enumerate(required_dialogue):
        if (not isinstance(original,dict)or any(not isinstance(original.get(k),str)or not original[k]for k in ('source_paragraph_id','speaker_ref','voice_mode','text'))
                or not original['text'].strip()or original['voice_mode']not in('spoken','off_screen','internal','voice_over')):
            reject('SOURCE_TURN_LEDGER',f'required_dialogue[{index}]','Complete original audible identity and words required')
        row=deepcopy(original);ref=_turn_ref(source_sha256,index,original)
        length=len(row['text'])
        row.update(turn_ref=ref,source_turn_index=index+1,char_length=length,
                   offset_unit='UNICODE_CODEPOINT_IN_THIS_EXACT_TEXT',whole_part={'part_start':0,'part_end':length},
                   allowed_delivery=['source','off_screen']if row['voice_mode']=='spoken' or row.get('ambiguous_os') is True else['source'])
        if row.get('ambiguous_visual') is True:row['allowed_delivery']=['source','off_screen','visual_only']+(['visual_and_audio'] if row.get('ambiguous_visual_dual') is True else [])
        turns.append(row)
    result={'policy':POLICY,'source_sha256':source_sha256,'turns':turns}
    result['ledger_sha256']=digest(result);result['by_ref']={row['turn_ref']:deepcopy(row)for row in turns}
    return result


def expand(raw,ledger,*,ordered_speech=False):
    """Preserve API allocation, replacing refs/ranges only with original facts.

    Complete global order and contiguous parts are mandatory. Speech-start
    reversal is a dialogue-order failure; this does not judge speech speed,
    camera/action timing, or overlap between different source speakers.
    """
    if (not isinstance(ledger,dict)or ledger.get('policy')!=POLICY
            or digest({k:v for k,v in ledger.items()if k not in('by_ref','ledger_sha256')})!=ledger.get('ledger_sha256')
            or {row['turn_ref']:row for row in ledger['turns']}!=ledger.get('by_ref')):
        reject('SOURCE_TURN_LEDGER','turn_ledger','Exact frozen ordered ledger/hash required')
    if not isinstance(raw,dict)or raw.get('done')is not True or not isinstance(raw.get('segments'),list)or not raw['segments']:
        reject('SOURCE_TURN_INCOMPLETE','segments/done','A complete ordered response is required')
    fields = API_FIELDS - {'start', 'end'} if ordered_speech else API_FIELDS
    if ledger.get('speaker_choice_enabled'):
        fields = fields | {'speaker_choice'}
    result=deepcopy(raw);at=offset=0;previous_start=None;segments=[];visual_choices={};speaker_choices={}
    for si,item in enumerate(result['segments']):
        shots=[]
        for shi,shot in enumerate(item['segment']['shots']):
            lines=[]
            for li,part in enumerate(shot['dialogue']):
                path=f'segments[{si}].segment.shots[{shi}].dialogue[{li}]'
                if not isinstance(part,dict)or set(part)!=fields:
                    reject('SOURCE_TURN_FIELDS',path,'Expected exact dialogue fields: '+', '.join(sorted(fields)))
                ref=part['turn_ref']
                if not isinstance(ref,str)or ref not in ledger['by_ref']:
                    reject('SOURCE_TURN_UNKNOWN',path+'.turn_ref','Use an issued original source turn reference')
                if at>=len(ledger['turns']):reject('SOURCE_TURN_EXTRA',path,'Original speech was already completely consumed')
                turn=ledger['turns'][at]
                if ref!=turn['turn_ref']:
                    reject('SOURCE_TURN_ORDER',path+'.turn_ref','Actual speech must consume its next original source turn',expected_turn_index=at+1,actual_turn_index=ledger['by_ref'][ref]['source_turn_index'])
                start,end=part['part_start'],part['part_end']
                if type(start)is not int or type(end)is not int or not 0<=start<end<=turn['char_length']:
                    reject('SOURCE_TURN_PART_RANGE',path,'Part bounds must be valid Unicode-codepoint [start,end) offsets in this exact source turn')
                if start!=offset:
                    reject('SOURCE_TURN_PART_OVERLAP'if start<offset else'SOURCE_TURN_PART_GAP',path,'Consecutive parts must reconstruct the unchanged complete source text',expected_part_start=offset,actual_part_start=start)
                if part['delivery']not in turn['allowed_delivery']:
                    reject('SOURCE_TURN_DELIVERY',path+'.delivery','Source voice category is locked; only original spoken may become off_screen')
                if turn.get('ambiguous_visual') is True and turn.get('ambiguous_visual_mixed') is not True:
                    visual_only=part['delivery']=='visual_only'
                    previous_choice=visual_choices.setdefault(ref,visual_only)
                    if previous_choice!=visual_only:
                        reject('SOURCE_TURN_DELIVERY',path+'.delivery','An ambiguous source turn must have one consistent presentation across its parts')
                choice=part.get('speaker_choice')
                if choice is not None and (turn.get('ambiguous_visual') is not True or part['delivery']=='visual_only' or choice not in turn.get('allowed_speaker_choices',[])):
                    reject('SOURCE_TURN_SPEAKER',path+'.speaker_choice','Only a source-supported issued character may be selected for ambiguous media speech')
                if part['delivery']!='visual_only':
                    speaker=choice or turn['speaker_ref']
                    prior_speaker=speaker_choices.setdefault(ref,speaker)
                    if speaker!=prior_speaker:
                        reject('SOURCE_TURN_SPEAKER',path+'.speaker_choice','All audible parts of one source turn must keep the same speaker',expected_speaker_ref=prior_speaker,actual_speaker_ref=speaker)
                text=turn['text'][start:end]
                if not text.strip():reject('SOURCE_TURN_EMPTY_PART',path,'Whitespace alone is not a separate audible speech entry')
                expanded={'source_paragraph_id':turn['source_paragraph_id'],'speaker_ref':choice or turn['speaker_ref'],
                          'voice_mode':turn['voice_mode']if part['delivery'] in ('source','visual_only') else'off_screen',
                          'text':text}
                if not ordered_speech:
                    a,b=part['start'],part['end']
                    if any(type(value)not in(int,float)or not math.isfinite(value)for value in(a,b))or not 0<=a<b<=10:
                        reject('SOURCE_TURN_SECONDS',path,'Speech start/end must be increasing finite segment-relative seconds within 0..10')
                    absolute_start=si*10+a
                    if previous_start is not None and absolute_start<previous_start:
                        reject('SOURCE_TURN_TIME_ORDER',path+'.start','Actual speech starts run backwards relative to the declared ordered allocation')
                    previous_start=absolute_start
                    expanded.update(start=a,end=b)
                shot['dialogue'][li]=expanded
                lines.append({'line_index':li,'turn_ref':ref,'part_start':start,'part_end':end,
                              'delivery':part['delivery'],**({'speaker_choice':choice} if ledger.get('speaker_choice_enabled') else {}),'expanded_line_sha256':digest(expanded)})
                offset=end
                if offset==turn['char_length']:at+=1;offset=0
            shots.append({'shot_index':shi,'lines':lines})
        segments.append({'segment_index':si,'shots':shots})
    if at!=len(ledger['turns'])or offset:
        reject('SOURCE_TURN_MISSING','segments','Original audible source remains unconsumed',next_turn_index=at+1,part_start=offset)
    proof={'policy':PROJECTION_POLICY,'native_raw_sha256':digest(raw),'expanded_input_sha256':digest(result),
           'ledger_sha256':ledger['ledger_sha256'],'segments':segments}
    proof['projection_sha256']=digest(proof)
    return result,proof
