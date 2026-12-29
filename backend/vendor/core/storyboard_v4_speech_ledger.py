"""Pure original-source speech bindings and safe numbering bounds.

Context anchors do not consume speech. Each actual line consumes only the next
exact original utterance prefix. These derived facts grant no saved acceptance,
provider authority, image approval or permission to send another request.
"""
from copy import deepcopy
import hashlib
import json

POLICY='V4_EXACT_SOURCE_LINE_BINDINGS_V1'


def _sha(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,
        separators=(',',':'),allow_nan=False).encode('utf-8')).hexdigest()


class SpeechLedgerRejected(ValueError):
    code='SOURCE_SPEECH_LEDGER_REJECTED'

    def __init__(self,code,path,message,**facts):
        self.diagnostics=[{'code':code,'path':path,'message':message,**facts}]
        super().__init__(message)


def _reject(code,path,message,**facts):
    raise SpeechLedgerRejected(code,path,message,**facts)


def _cursor(blocks,index,offset):
    """Use the existing original-character cursor, including its exact prefix."""
    if index==len(blocks):return index
    text=str(blocks[index]['text'])
    if offset==len(text):return index+1
    if offset==0:return index
    return {'paragraph':index,'paragraph_id':blocks[index]['id'],'offset':offset,
        'consumed_prefix':text[:offset]}


def build(raw,context,*,speakers,expected=None,source_end=None):
    """Return per-line original spans and per-segment safe speech frontiers.

    lower_frontier is the cumulative actually consumed speech endpoint;
    upper_frontier is the next still-unheard source character. The numbering
    caller may clamp its context-anchor coverage between them, while preserving
    strict advancement. It must still validate source coverage and references.
    """
    from storyboard_cursor import blocks_of,position
    from storyboard_source_speech import source_interval,_same_owner
    blocks=blocks_of(context['production_script'])
    start=deepcopy(context.get('source_cursor',0))
    if source_end is None:
        interval=context.get('source_interval')
        source_end=interval['end'] if isinstance(interval,dict) else len(blocks)
    end=deepcopy(source_end)
    if position(end,blocks)<=position(start,blocks):
        _reject('SOURCE_SPEECH_INTERVAL','source_cursor/source_end','Original speech interval must advance')
    if not isinstance(raw,dict) or raw.get('done') is not True:
        _reject('SOURCE_SPEECH_INCOMPLETE','done','Only a complete requested response can establish a full speech ledger')
    segments=raw.get('segments')
    if not isinstance(segments,list) or not segments:
        _reject('SOURCE_SPEECH_INCOMPLETE','segments','A nonempty original segment array is required')
    if not isinstance(speakers,dict):
        _reject('SOURCE_SPEECH_OWNER','speakers','Frozen caller speaker directory required')
    facts=source_interval({**context,'source_cursor':start},end)
    if facts['issues']:
        first=facts['issues'][0]
        _reject(first['code'],first['path'],first['message'])
    utterances=facts['utterances']
    indices={block['id']:i for i,block in enumerate(blocks)}
    if len(indices)!=len(blocks):
        _reject('SOURCE_SPEECH_SOURCE_ID','production_script','Original paragraph IDs must be unique')

    def voice(ref,path):
        row=speakers.get(ref) if isinstance(ref,str) else None
        if (not isinstance(ref,str) or not isinstance(row,dict)
                or not isinstance(row.get('name'),str) or not row['name']
                or row.get('speaker_ref',ref)!=ref):
            _reject('SOURCE_SPEECH_OWNER',path,'Speaker reference must come from the frozen caller directory')
        return row

    if expected is None:
        expected=[]
        for fact in utterances:
            matches=[ref for ref in speakers if _same_owner(voice(ref,'speakers')['name'],fact['speaker'],context)]
            if len(matches)!=1:
                _reject('SOURCE_SPEECH_OWNER','speakers','Original voice needs one unambiguous frozen speaker reference',paragraph_id=fact['paragraph_id'])
            expected.append({'source_paragraph_id':fact['paragraph_id'],'speaker_ref':matches[0],
                'speaker':fact['speaker'],'voice_mode':fact['voice_mode'],'text':fact['text']})
    expected=deepcopy(expected)
    if not isinstance(expected,list) or len(expected)!=len(utterances):
        _reject('SOURCE_SPEECH_SOURCE','required_dialogue','Frozen required dialogue differs from original source facts')
    for i,(row,fact) in enumerate(zip(expected,utterances)):
        path=f'required_dialogue[{i}]'
        if (not isinstance(row,dict) or row.get('source_paragraph_id')!=fact['paragraph_id']
                or row.get('text')!=fact['text'] or row.get('voice_mode')!=fact['voice_mode']):
            _reject('SOURCE_SPEECH_SOURCE',path,'Required turn must retain its original paragraph, words and voice category')
        selected=voice(row.get('speaker_ref'),path+'.speaker_ref')
        if (not _same_owner(selected['name'],fact['speaker'],context)
                or 'speaker' in row and (not isinstance(row['speaker'],str)
                    or not _same_owner(row['speaker'],fact['speaker'],context))):
            _reject('SOURCE_SPEECH_OWNER',path+'.speaker_ref','Frozen required voice differs from the original speaker')

    at=offset=0
    lower=deepcopy(start)
    result=[]
    for si,item in enumerate(segments):
        base=f'segments[{si}].segment'
        segment=item.get('segment') if isinstance(item,dict) else None
        shots=segment.get('shots') if isinstance(segment,dict) else None
        if not isinstance(shots,list) or not shots:
            _reject('SOURCE_SPEECH_FIELDS',base+'.shots','Original shot array required')
        bindings=[]
        for shi,shot in enumerate(shots):
            path=base+f'.shots[{shi}].dialogue'
            lines=shot.get('dialogue') if isinstance(shot,dict) else None
            if not isinstance(lines,list):
                _reject('SOURCE_SPEECH_FIELDS',path,'Original structured dialogue array required')
            for di,line in enumerate(lines):
                line_path=path+f'[{di}]'
                if not isinstance(line,dict) or not isinstance(line.get('text'),str) or not line['text'].strip():
                    _reject('SOURCE_SPEECH_FIELDS',line_path,'Each actual line needs nonempty original audible text')
                selected=voice(line.get('speaker_ref'),line_path+'.speaker_ref')
                pid=line.get('source_paragraph_id')
                if not isinstance(pid,str) or pid not in indices:
                    _reject('SOURCE_SPEECH_SOURCE_ID',line_path+'.source_paragraph_id','Actual line needs its known original source ID')
                text=line['text'];remaining=text.strip();leading=len(text)-len(text.lstrip())
                taken=0;pieces=[]
                while remaining:
                    if at>=len(utterances):
                        _reject('SOURCE_SPEECH_EXTRA',line_path,'Actual speech duplicates or exceeds the complete original sequence')
                    fact=utterances[at];required=expected[at]
                    if pid!=fact['paragraph_id']:
                        _reject('SOURCE_SPEECH_SOURCE_ID',line_path+'.source_paragraph_id','Actual speech must consume its next original source turn',expected_paragraph_id=fact['paragraph_id'],actual_paragraph_id=pid)
                    if not _same_owner(selected['name'],fact['speaker'],context):
                        _reject('SOURCE_SPEECH_OWNER',line_path+'.speaker_ref','Actual voice differs from this original source turn',paragraph_id=pid)
                    allowed=(fact['voice_mode'],) if fact['voice_mode'] in ('internal','voice_over','off_screen') else ('spoken','off_screen')
                    if line.get('voice_mode') not in allowed:
                        _reject('SOURCE_SPEECH_VOICE_MODE',line_path+'.voice_mode','Actual voice category differs from original native speech policy',paragraph_id=pid)
                    tail=fact['text'][offset:];take=min(len(remaining),len(tail))
                    if not take or remaining[:take]!=tail[:take]:
                        _reject('SOURCE_SPEECH_TEXT',line_path+'.text','Actual line must consume the exact next original character prefix',paragraph_id=pid,source_turn=at)
                    begin=fact['start']+offset
                    pieces.append({'source_turn':at,'paragraph_id':pid,'source_start':begin,'source_end':begin+take,
                        'utterance_start':offset,'utterance_end':offset+take,'line_start':leading+taken,
                        'line_end':leading+taken+take,'expected_speaker_ref':required['speaker_ref'],
                        'actual_speaker_ref':line['speaker_ref'],'source_voice_mode':fact['voice_mode']})
                    lower=_cursor(blocks,indices[pid],begin+take)
                    remaining=remaining[take:];taken+=take;offset+=take
                    if offset==len(fact['text']):at+=1;offset=0
                spaces=[]
                # Match the native checker: only separating source whitespace
                # at a speech-line boundary may move to the following word.
                if at<len(utterances):
                    fact=utterances[at];tail=fact['text'][offset:]
                    gap=len(tail)-len(tail.lstrip())
                    if gap:
                        begin=fact['start']+offset;offset+=gap
                        spaces.append({'paragraph_id':fact['paragraph_id'],'source_start':begin,'source_end':begin+gap})
                        lower=_cursor(blocks,indices[fact['paragraph_id']],begin+gap)
                        if offset==len(fact['text']):at+=1;offset=0
                bindings.append({'path':line_path,'shot_index':shi,'line_index':di,'source_paragraph_id':pid,
                    'speaker_ref':line['speaker_ref'],'voice_mode':line.get('voice_mode'),
                    'raw_text_sha256':_sha(text),'source_pieces':pieces,'boundary_source_whitespace':spaces})
        upper=(_cursor(blocks,indices[utterances[at]['paragraph_id']],utterances[at]['start']+offset)
            if at<len(utterances) else deepcopy(end))
        if position(lower,blocks)>position(upper,blocks):
            _reject('SOURCE_SPEECH_INTERVAL',base,'Original speech frontier is inconsistent')
        result.append({'segment_index':si,'lower_frontier':deepcopy(lower),'upper_frontier':deepcopy(upper),
            'line_bindings':bindings})
    if at!=len(utterances) or offset:
        fact=utterances[at]
        _reject('SOURCE_SPEECH_MISSING','segments','Original audible text remains unconsumed',paragraph_id=fact['paragraph_id'],source_turn=at,utterance_offset=offset)
    ledger={'policy':POLICY,'segments':result,'complete':True,'raw_sha256':_sha(raw),
        'source_sha256':_sha(context['production_script']),'source_start':start,'source_end':end,
        'source_facts_sha256':_sha(facts),'required_dialogue_sha256':_sha(expected),'speakers_sha256':_sha(speakers)}
    ledger['ledger_sha256']=_sha(ledger)
    return ledger
