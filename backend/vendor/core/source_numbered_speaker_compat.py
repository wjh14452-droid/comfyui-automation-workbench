"""Opt-in numbered source-label grammar; all original names/spans stay exact.

Only new sealed cast tasks select this module. V1/V2/V3 syntax is untouched.
"""
import re
from source_voice_syntax import PERSON as LEGACY_PERSON,VOICE
from source_voice_syntax_v3 import PREFIX,VOICE_CLAIM,PAIRS,_annotations

_NUMBERED=re.compile(r"(?:[\u3400-\u9fff·]{1,24}|[A-Za-z][A-Za-z'’.-]*(?:[ \t]+[A-Za-z][A-Za-z'’.-]*){0,4})[ \t]*[0-9]{1,8}\Z")
# Chinese role labels use a single uppercase suffix to distinguish speakers.
# This grammar is only selected for numbered cast labels. Action prose,
# navigation headers and the separate legacy grammar remain unchanged.
_LETTERED=re.compile(r"(?!(?:第|场|场次|场景|镜头|分镜|页|章节|道具|字幕|屏幕|画面|地点|时间|人物|角色|注释|编号|证件|照片|特写|组别|标题|音效|音乐)[ \t]*[A-ZＡ-Ｚ]\Z)[\u3400-\u9fff·]{1,24}[ \t]*[A-ZＡ-Ｚ]\Z")


def lettered_speaker(value):
 return _LETTERED.fullmatch(value) if isinstance(value,str) else None


_NAVIGATION=re.compile(r'(?:第|场|场次|场景|镜头|分镜|页|章节|scene|shot|act|chapter|section|ep|int|ext)[ \t]*[0-9]+',re.I)
class _Person:
 def fullmatch(self,value):
  if LEGACY_PERSON.fullmatch(value):return LEGACY_PERSON.fullmatch(value)
  if _NAVIGATION.fullmatch(value):return None
  return _NUMBERED.fullmatch(value) or lettered_speaker(value)
PERSON=_Person()

def enabled_for_job(job):
 if not isinstance(job,dict):return False
 if job.get('job_type') in ('GLOBAL_ASSET_ANALYSIS','ASSET_DEFINITION_PLAN','ASSET_DEFINITION_UNIT'):
  from asset_cast_visual_scope import enabled
  return enabled(job)
 from storyboard_cast_image_planning import check_job
 return check_job(job)

def parse_label(label,*,allow_plain=True):
    if not isinstance(label,str):return None
    if len(label)>4096:raise ValueError('SOURCE_SPEAKER_LABEL_TOO_LONG')
    original=label;label=label.strip();first=re.search('[（(]',label)
    if first:
        name=label[:first.start()].strip()
        annotations,_=_annotations(label[first.start():],first.start())
    else:
        annotations=[]
        attached=re.fullmatch(r'(.+?)[ \t]+(V\.?O\.?|O\.?S\.?)',label,re.I) or re.fullmatch(r'([\u3400-\u9fff·]{1,24})(V\.?O\.?|O\.?S\.?)',label,re.I)
        if attached:
            name=attached[1].strip();annotations=[{'text':attached[2],'source_text':attached[2],'start':attached.start(2),'end':attached.end(2)}]
        else:name=label
    if not PERSON.fullmatch(name):return None
    modes=[];directions=[]
    leading=len(original)-len(original.lstrip())
    for item in annotations:
        key=re.sub(r'[ \t_\-]+','',item['text']).casefold()
        mode=VOICE.get(key)
        if mode:modes.append(mode)
        else:
            if VOICE_CLAIM.search(item['text']):raise ValueError('AMBIGUOUS_SOURCE_VOICE_ANNOTATION')
            directions.append({**item,'start':item['start']+leading,'end':item['end']+leading})
    if len(set(modes))>1:raise ValueError('CONFLICTING_SOURCE_VOICE_LABELS')
    voice=modes[0] if modes else None
    if voice is None and not allow_plain:return None
    return {'name':name,'voice_mode':voice,'label':original,'directions':[d['text'] for d in directions],
            'direction_spans':directions,'speaker':name+('（OS）' if voice=='internal' else '（VO）' if voice=='offscreen' else '')}

def line(text):
    match=PREFIX.match(text) if isinstance(text,str) else None
    if not match:return None
    parsed=parse_label(match[1])
    if parsed is None:return None
    prefix_spans,used=_annotations(match[2],match.start(2),prefix_only=True)
    for item in prefix_spans:
        key=re.sub(r'[ \t_\-]+','',item['text']).casefold()
        if key in VOICE or VOICE_CLAIM.search(item['text']):raise ValueError('INLINE_SOURCE_VOICE_UNRESOLVED')
    speech_start=match.start(2)+used
    while speech_start<len(text) and text[speech_start] in ' \t':speech_start+=1
    speech_end=len(text.rstrip(' \t'))
    return {**parsed,'body':match[2].strip(), 'spoken_text':text[speech_start:speech_end],
            'speech_start':speech_start,'speech_end':speech_end,
            'performance_spans':[{**s,'start':s['start']+match.start(1),'end':s['end']+match.start(1),'location':'speaker_label'} for s in parsed['direction_spans']]+[{**s,'location':'body_prefix'} for s in prefix_spans]}

def units(text):
    if not isinstance(text,str):raise ValueError('SOURCE_TEXT_NOT_STRING')
    rows=[];offset=0
    for index,value in enumerate(text.splitlines(keepends=True)):
        line_text=value.rstrip('\r\n')
        if line_text.strip():
            parsed=line(line_text)
            if parsed is None:raise ValueError('MULTILINE_SOURCE_STRUCTURE_UNRESOLVED')
            parsed['performance_spans']=[{**v,'start':v['start']+offset,'end':v['end']+offset} for v in parsed['performance_spans']]
            rows.append({**parsed,'line_index':index,'speech_start':parsed['speech_start']+offset,'speech_end':parsed['speech_end']+offset})
        offset+=len(value)
    return rows

def equivalent(raw,effective):
    a,b=units(raw),units(effective)
    def key(r):return r['name'],r['voice_mode'],[(s['location'],s['text']) for s in r['performance_spans']],r['spoken_text']
    return bool(a) and len(a)==len(b) and all(key(x)==key(y) for x,y in zip(a,b))
