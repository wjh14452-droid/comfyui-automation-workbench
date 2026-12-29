"""Pure expansion of issued visual bindings, never correction or authority."""
from copy import deepcopy
import hashlib,json

POLICY='R46_LEGAL_BINDING_LOOKUP_PROJECTION_V1'


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def reject(code,path,message):
    error=ValueError(message);error.code=code
    error.diagnostics=[{'code':code,'path':path,'message':message}]
    raise error


def expand(raw,directory):
    """Deep-copy a new-schema response into the historical internal pair shape.

    Eligibility is supplied by the frozen native directory, not prose, model
    fields or this projection. No legacy person/LOOK pair is guessed/upgraded.
    """
    from storyboard_v46_binding_directory import POLICY as directory_policy
    if (not isinstance(directory,dict) or directory.get('policy')!=directory_policy
            or digest({k:v for k,v in directory.items() if k not in ('directory_sha256','by_ref')})!=directory.get('directory_sha256')):
        reject('R46_BINDING_DIRECTORY_INVALID','binding_directory','Frozen binding directory identity/hash required')
    owned=directory['owned_bindings'];by_ref={row['binding_ref']:row for row in owned}
    if len(by_ref)!=len(owned) or by_ref!=directory.get('by_ref'):
        reject('R46_BINDING_DIRECTORY_INVALID','binding_directory','Unique original binding identities required')
    eligible={row['binding_ref'] for row in directory['eligible_bindings']}
    def lookup(ref,path):
        if not isinstance(ref,str) or ref not in by_ref:
            reject('R46_BINDING_UNKNOWN',path,'Binding must be issued by the frozen caller directory')
        row=by_ref[ref]
        if ref not in eligible or row.get('eligible') is not True:
            reject('R46_BINDING_INELIGIBLE',path,'Owned binding is not issued for this episode')
        return row
    result=deepcopy(raw);segments=[]
    for i,candidate in enumerate(result['appearance_candidates']):
        path=f'appearance_candidates[{i}]'
        if not isinstance(candidate,dict) or set(candidate)!={'binding_ref','text_description'}:
            reject('R46_BINDING_FIELDS',path,'New appearance rows contain only binding_ref and text_description')
        row=lookup(candidate['binding_ref'],path+'.binding_ref')
        result['appearance_candidates'][i]={'person_ref':row['person_ref'],'look_ref':row['look_ref'],
                                          'text_description':candidate['text_description']}
    for i,item in enumerate(result['segments']):
        shots=[]
        for j,shot in enumerate(item['segment']['shots']):
            rows=[]
            for k,person in enumerate(shot['visible_characters']):
                path=f'segments[{i}].segment.shots[{j}].visible_characters[{k}]'
                if not isinstance(person,dict) or set(person)!={'binding_ref'}:
                    reject('R46_BINDING_FIELDS',path,'New visible rows contain only binding_ref')
                row=lookup(person['binding_ref'],path+'.binding_ref')
                rows.append({key:deepcopy(row[key])for key in ('binding_ref','person_ref','character_id','look_ref')})
                shot['visible_characters'][k]={'person_ref':row['person_ref'],'look_ref':row['look_ref']}
            shots.append({'shot_index':j,'bindings':rows})
        segments.append({'segment_index':i,'shots':shots})
    proof={'policy':POLICY,'native_raw_sha256':digest(raw),'directory_sha256':directory['directory_sha256'],
           'expanded_input_sha256':digest(result),'segments':segments}
    proof['projection_sha256']=digest(proof)
    return result,proof
