"""Pure pre-send field-role checks for the exact R47 schema and inline guide.

This checks the transport contract, never story, motion, pace or model output.
"""
import hashlib
import json

DIALOGUE_KEYS={'turn_ref','part_start','part_end','delivery','start','end'}
SHOT='$.segments[*].segment.shots[*]'
SEGMENT='$.segments[*].segment'
ROLE_DESCRIPTIONS={
 SHOT+'.video_direction':'English visible execution direction for THIS SHOT, using its selected eligible binding_ref for visible actors/listeners. Pure voices need no visual binding. Later shots begin Cut to ... . Do not put audible words here; turn_ref and speech offsets belong only to structured dialogue. Preserve the API-planned action and timing.',
 SHOT+'.description':'Short readable Chinese UI caption for THIS SHOT, with original names where useful. This caption neither selects an image nor supplies audible dialogue or execution directions.',
 SHOT+'.start':'Finite seconds from THIS ten-second segment start; this is the visual shot start/cut boundary, not a source-text character offset.',
 SHOT+'.end':'Finite seconds from THIS ten-second segment start; this is the visual shot end, not a source-text character offset.',
 SHOT+'.source_paragraph_ids':'Original source context anchors for THIS SHOT only. These anchors do not emit or replace any source speech turn.',
 SHOT+'.visible_characters[*].binding_ref':'One eligible immutable visual binding for an actually visible person/group member in THIS SHOT. It fixes the person and owned LOOK; voices outside the frame do not require a body image.',
 SHOT+'.scene_ref':'The caller-issued logical scene identity for THIS SHOT. It is an uploaded LOCATION reference only when the caller actually supplies that LOCATION asset.',
 SHOT+'.scene_image_required':'Whether this shot requires its applicable real LOCATION image. A logical scene without an actual image must not be declared an uploaded LOCATION.',
 SHOT+'.dialogue':'Audible source-turn parts in original ledger order and array order. Every turn_ref and its consecutive part range resolve exact original words and owner; prose/anchors do not emit speech. Do not sort the returned entries.',
 SHOT+'.dialogue[*].turn_ref':'One exact immutable source speech turn from required_dialogue. The caller supplies its original text, paragraph, speaker and voice category; the API does not select those fields again.',
 SHOT+'.dialogue[*].part_start':'Zero-based Unicode codepoint start offset in this turn_ref original text, inclusive. This is a character offset, not seconds; use whole_part.part_start for an unsplit whole turn.',
 SHOT+'.dialogue[*].part_end':'Zero-based Unicode codepoint end offset in this turn_ref original text, exclusive and greater than part_start. This is a character offset, not seconds; use whole_part.part_end for an unsplit whole turn.',
 SHOT+'.dialogue[*].delivery':'source preserves the turn original voice category. off_screen is permitted only when that original category is spoken and the speaker is outside this shot frame; text and source owner remain immutable.',
 SHOT+'.dialogue[*].start':'Finite audible execution start in seconds relative to THIS ten-second segment, not a character offset or another turn identifier.',
 SHOT+'.dialogue[*].end':'Finite audible execution end in seconds relative to THIS ten-second segment, not a character offset or another turn identifier.',
 SEGMENT+'.end_state.person_states[*].person_ref':'Original person identity whose ending dynamic state is recorded. This state identity does not select a new visual binding or emit speech.',
 SEGMENT+'.end_state.person_states[*].position':'Ending dynamic position of this person after the segment. This is state data, not a complete shot execution direction or audible text.',
 SEGMENT+'.end_state.person_states[*].pose':'Ending dynamic pose of this person after the segment. This is state data, not a complete shot execution direction or audible text.',
 SEGMENT+'.end_state.person_states[*].gaze':'Ending dynamic gaze of this person after the segment. This is state data, not a complete shot execution direction or audible text.',
 SEGMENT+'.end_state.lighting':'Ending lighting state after the segment. This is state data, not dialogue or a shot execution direction.',
 SEGMENT+'.end_state.prop_states[*].state':'Ending dynamic state of this actual prop after the segment. This is state data, not dialogue or a complete shot execution direction.',
 SEGMENT+'.video_prompt_fields.summary':'English generation instruction beginning exactly [reference generation], then this video visible beat. Visible identities use selected binding_ref. This is not the Chinese UI caption or an audible speech field.',
 SEGMENT+'.video_prompt_fields.retention_analysis':'English preservation requirements for this video selected visual bindings, scene and props. This is not an audience-retention hook or an audible speech field.',
 SEGMENT+'.video_prompt_fields.overall_soundscape':'English environment/action/voice sound guidance without repeating audible words. Pure voices may use source speaker_ref without selecting a body image.',
 SEGMENT+'.video_prompt_fields.non_diegetic_music':'The exact fixed value N/A. This field never supplies speech or execution directions.',
 '$.appearance_candidates[*].binding_ref':'One eligible binding issued for a new fixed text description. Existing locked descriptions are reused; this row does not select shot visibility.',
 '$.appearance_candidates[*].text_description':'One English fixed appearance for this eligible immutable binding, with no alternatives or redesign. It is a unique appearance master, not an action plan or audible text.',
}


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def nodes(schema):
    result={}
    def walk(node,path):
        result[path]=node
        for key,child in node.get('properties',{}).items():walk(child,path+'.'+key)
        if 'items' in node:walk(node['items'],path+'[*]')
        for i,child in enumerate(node.get('anyOf',[])):walk(child,path+'<variant'+str(i+1)+'>')
    walk(schema,'$');return result


def _descriptions(allow_visual, allow_speaker_choice=False, allow_visual_audio=False):
    descriptions=dict(ROLE_DESCRIPTIONS)
    if allow_visual:
        descriptions[SHOT+'.dialogue']='Original ordered source-turn parts, including marked ambiguous video text. Preserve every exact source range; only an ambiguous_visual turn may be presented as visual_only when context supports it.'
        descriptions[SHOT+'.dialogue[*].turn_ref']='Exact immutable source turn from required_dialogue: text, paragraph and speaker are fixed; marked ambiguous turns allow the specified source-grounded presentation choice.'
        descriptions[SHOT+'.dialogue[*].delivery']='source keeps original speech; off_screen is for off-screen speech or an ambiguous OS turn supported by context; visual_only is permitted only for an ambiguous_visual turn when its source context identifies a visual title, never for speech.'
        if allow_visual_audio:descriptions[SHOT+'.dialogue[*].delivery']+=' visual_and_audio presents the same exact source range visually while speaking it once.'
        descriptions[SHOT+'.dialogue[*].start']='Finite audible or visual execution start in seconds relative to THIS ten-second segment, not a character offset or another turn identifier.'
        descriptions[SHOT+'.dialogue[*].end']='Finite audible or visual execution end in seconds relative to THIS ten-second segment, not a character offset or another turn identifier.'
    if allow_speaker_choice:
        descriptions[SHOT+'.dialogue[*].speaker_choice']='Only for ambiguous media speech with explicit source support: select an issued character speaker_ref. Otherwise, including visual-only and ordinary dialogue, use null. Never guess a person.'
    return descriptions

def apply_roles(schema, *, allow_visual=False):
    allow_speaker_choice='speaker_choice' in schema['properties']['segments']['items']['properties']['segment']['properties']['shots']['items']['properties']['dialogue']['items']['properties']
    allow_visual_audio='visual_and_audio' in schema['properties']['segments']['items']['properties']['segment']['properties']['shots']['items']['properties']['dialogue']['items']['properties']['delivery'].get('enum',[])
    descriptions=_descriptions(allow_visual,allow_speaker_choice,allow_visual_audio)
    def fresh(value):
        if isinstance(value,dict):return {key:fresh(child)for key,child in value.items()}
        if isinstance(value,list):return [fresh(child)for child in value]
        return value
    def project(node,path):
        result={}
        for key,value in node.items():
            if key=='properties':result[key]={name:project(child,path+'.'+name)for name,child in value.items()}
            elif key=='items':result[key]=project(value,path+'[*]')
            elif key=='anyOf':result[key]=[project(child,path+'<variant'+str(i+1)+'>')for i,child in enumerate(value)]
            else:result[key]=fresh(value)
        if path in descriptions:result['description']=descriptions[path]
        return result
    result=project(schema,'$');indexed=nodes(result)
    for path in descriptions:
        if path not in indexed:raise ValueError('R47 missing field role: '+path)
    return result


def check(response_format,guide=None,system=None,*,allow_visual=False):
    schema=response_format['json_schema']['schema'];indexed=nodes(schema)
    allow_speaker_choice=SHOT+'.dialogue[*].speaker_choice' in indexed
    allow_visual_audio='visual_and_audio' in indexed[SHOT+'.dialogue[*].delivery'].get('enum',[])
    descriptions=_descriptions(allow_visual,allow_speaker_choice,allow_visual_audio)
    seen={}
    def unique(value,path):
        if isinstance(value,(dict,list)):
            if id(value) in seen:raise ValueError('R47 schema mutable node alias: '+seen[id(value)]+' / '+path)
            seen[id(value)]=path
            for key,child in value.items() if isinstance(value,dict) else enumerate(value):unique(child,path+'.'+str(key))
    unique(schema,'$')
    for path,description in descriptions.items():
        if path not in indexed or indexed[path].get('description')!=description:raise ValueError('R47 schema field role mismatch: '+path)
    dialogue=indexed[SHOT+'.dialogue[*]']
    if set(dialogue['properties'])!=(DIALOGUE_KEYS | ({'speaker_choice'} if allow_speaker_choice else set())) or set(dialogue['required'])!=(DIALOGUE_KEYS | ({'speaker_choice'} if allow_speaker_choice else set())):
        raise ValueError('R47 dialogue must contain only the six turn/part/delivery/time keys')
    for field in ('part_start','part_end'):
        if indexed[SHOT+'.dialogue[*].'+field].get('type')!='integer':raise ValueError('R47 source offsets must be Unicode codepoint integers')
    for field in ('start','end'):
        node=indexed[SHOT+'.dialogue[*].'+field]
        if node.get('type')!='number' or node.get('minimum')!=0 or node.get('maximum')!=10:raise ValueError('R47 dialogue execution time must be segment-relative 0..10 seconds')
    delivery=set(indexed[SHOT+'.dialogue[*].delivery'].get('enum',[]))
    if delivery not in (({'source','off_screen','visual_only'}, {'source','off_screen','visual_only','visual_and_audio'}) if allow_visual else ({'source','off_screen'},)):raise ValueError('R47 delivery vocabulary differs')
    if guide is not None:
        if guide.get('response_format_sha256')!=digest(response_format) or guide.get('schema_sha256')!=digest(schema):raise ValueError('R47 inline guide is bound to another actual schema')
        fields=guide.get('fields') or []
        if len(fields)!=len(indexed) or {row['path'] for row in fields}!=set(indexed):raise ValueError('R47 guide field tree differs from actual schema')
        for row in fields:
            description=indexed[row['path']].get('description')
            if description and not row['details'].endswith(description):raise ValueError('R47 guide field role differs from actual schema: '+row['path'])
            table=row['path']+' | '+('yes' if row['required'] else 'array-item')+' | '+'/'.join(row['types'])+' | '+('yes' if row['nullable'] else 'no')+' | '+row['details']
            if guide['text'].count(table)!=1:raise ValueError('R47 actual inline field table differs: '+row['path'])
        if 'response_format_sha256='+digest(response_format) not in guide['text']:raise ValueError('R47 inline guide schema identity missing')
        if system is not None and system.count(guide['text'])!=1:raise ValueError('R47 actual system must include this exact guide once')
    elif system is not None:raise ValueError('R47 system check requires its actual guide')
    return {'policy':'R47_ACTUAL_SCHEMA_GUIDE_FIELD_ROLES_V1','response_format_sha256':digest(response_format),'schema_sha256':digest(schema),'checked_roles':len(ROLE_DESCRIPTIONS),'guide_checked':guide is not None,'system_checked':system is not None}
