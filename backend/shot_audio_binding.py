"""Verify the actual files, order and spoken rows across the final video request."""
import re
from .dialogue_binding import owner

_TAG = re.compile(r'<Audio\s+(\d+)>',re.I)
_SHOT = re.compile(r'^\s*\[Shot\s+(\d+)\]',re.I)
_SPOKEN = re.compile(r'<d>(?:\[(?:English|Chinese)\] )?(.*?)</d>',re.S)
_BOUND = re.compile(r'referenced from\s+<Audio\s+(\d+)>',re.I)

def manifest(wire, references, prompt):
    directory=wire.get('audio_directory') or []
    if len(references)!=len(directory):raise ValueError('参考音频文件数量与提示词录音表不一致。')
    files=[];by_speaker={}
    for number,(record,row) in enumerate(zip(references,directory),1):
        if (row.get('tag')!='Audio '+str(number) or row.get('audio_id')!=record.get('id')
                or row.get('speaker_ref')!=record.get('speaker_ref') or not record.get('sha256')
                or not record.get('relative_path') or record.get('speaker_ref') in by_speaker):
            raise ValueError('参考音频序号、文件或说话人不一致。')
        by_speaker[record['speaker_ref']]=number
        files.append({key:record[key] for key in ('id','speaker_ref','relative_path','sha256')})
    lines=iter(wire.get('dialogue') or ())
    timeline=[];expected=[]
    for shot_index,shot in enumerate(wire.get('segment',{}).get('shots',()),1):
        for part in shot.get('dialogue',()):
            line=next(lines,None)
            if line is None or any(line.get(k)!=part.get(k) for k in ('turn_ref','part_start','part_end')):
                raise ValueError('对白音频没有对应到原分镜的话轮范围。')
            if line.get('delivery')=='visual_only':continue
            speaker=owner(line)
            ordinal=by_speaker.get(speaker)
            timeline.append({'shot':shot_index,'turn_ref':line['turn_ref'],'start':line['part_start'],
                'end':line['part_end'],'speaker_ref':speaker,'audio_number':ordinal,
                'audio_id':files[ordinal-1]['id'] if ordinal else None})
            expected.append((shot_index,line['text'],ordinal))
    if next(lines,None) is not None:raise ValueError('存在没有分镜归属的音频对白。')
    if set(by_speaker)-{r['speaker_ref'] for r in timeline}:raise ValueError('提交清单包含本段未发声人物的录音。')
    section=0;actual=[]
    # Anchor to the production speech records. Quoted tags inside a spoken
    # sentence never change which uploaded file belongs to this utterance.
    for row in prompt.splitlines():
        header=_SHOT.match(row)
        if header:section=int(header[1])
        match=_SPOKEN.search(row)
        if not match:continue
        bound=_BOUND.findall(row[:match.start()])
        if len(bound)>1:raise ValueError('同一句台词出现多个参考音频。')
        actual.append((section,match[1],int(bound[0]) if bound else None))
    if actual!=expected:raise ValueError('最终提示词的镜号、原台词或参考音频与分镜不一致。')
    return {'files':files,'lines':timeline}

def verify(request):
    assembly=request.get('prompt_assembly') or {}
    if 'shot_audio_binding' not in assembly:return
    import json
    wire=json.loads(assembly['raw_prompt'])
    actual=manifest(wire, request.get('audio_references',()),request['prompt'])
    if actual!=assembly['shot_audio_binding']:
        raise ValueError('实际提交的录音、对白所属镜号或文件校验值已变化。')
