"""Lossless lookup compaction. Source text and design values are never summarized."""
from .snapshot_copy import copy_data
import json
import re
from collections import Counter


def storyboard_bindings(payload, system):
    result = copy_data(payload)
    directory = result.get('visual_binding_directory')
    candidates = result.get('appearance_candidate_bindings')
    if not isinstance(directory,list) or not isinstance(candidates,list): return result,system
    by_ref = {r.get('binding_ref'):r for r in directory if isinstance(r,dict)}
    # Retain differing/ambiguous rows in full rather than discarding facts.
    if len(by_ref)!=len(directory) or None in by_ref or any(
        not isinstance(r,dict) or by_ref.get(r.get('binding_ref'))!=r for r in candidates):
        return result,system
    result['appearance_candidate_binding_refs']=[r['binding_ref'] for r in candidates]
    del result['appearance_candidate_bindings']
    system=system.replace('appearance_candidate_bindings','appearance_candidate_binding_refs')
    system+='\nappearance_candidate_binding_refs selects complete entries from visual_binding_directory by exact binding_ref, in listed order. It is the candidate subset, not a second identity directory; all locked people, LOOK ownership and eligibility facts remain in visual_binding_directory.\n'
    return result,system


def restore_storyboard_bindings(payload):
    result=copy_data(payload)
    if 'appearance_candidate_binding_refs' in result:
        by_ref={r['binding_ref']:r for r in result['visual_binding_directory']}
        result['appearance_candidate_bindings']=[copy_data(by_ref[ref]) for ref in result.pop('appearance_candidate_binding_refs')]
    return result


def asset_prompt_parents(payload, system):
    result=copy_data(payload);parents={};counts={}
    for row in result.get('assets',[]):
        parent=row.get('parent_character')
        if isinstance(parent,dict) and isinstance(parent.get('asset_id'),str):
            aid=parent['asset_id']
            if aid in parents and parents[aid]!=parent: return result,system
            parents[aid]=parent;counts[aid]=counts.get(aid,0)+1
    repeated={aid:p for aid,p in parents.items() if counts[aid]>1}
    if not repeated:return result,system
    result['parent_character_directory']=list(repeated.values())
    for row in result['assets']:
        parent=row.get('parent_character')
        if isinstance(parent,dict) and parent.get('asset_id') in repeated:
            row['parent_character_ref']=parent['asset_id'];del row['parent_character']
    system+='\nFor an asset entry with parent_character_ref, read its complete unchanged parent_character from parent_character_directory by asset_id. Entries retaining parent_character use that inline definition. Preserve every face, body, identity, age and locked outfit fact; do not output this lookup directory.\n'
    return result,system


def restore_asset_prompt_parents(payload):
    result=copy_data(payload)
    directory={r['asset_id']:r for r in result.pop('parent_character_directory',[])}
    for row in result.get('assets',[]):
        if 'parent_character_ref' in row:row['parent_character']=copy_data(directory[row.pop('parent_character_ref')])
    return result


def asset_prompt_render_rules(payload, system):
    rows = payload['assets']
    counts = Counter(row['render_rules'] for row in rows)
    refs = {
        rule: str(i)
        for i, rule in enumerate((rule for rule, count in counts.items() if count > 1), start=1)
    }
    if not refs:
        return payload, system

    compacted_rows = []
    for row in rows:
        ref = refs.get(row['render_rules'])
        if ref is not None:
            row = {**row, 'render_rule_ref': ref}
            del row['render_rules']
        compacted_rows.append(row)
    payload = {
        **payload,
        'assets': compacted_rows,
        'render_rule_directory': {ref: rule for rule, ref in refs.items()},
    }
    system += (
        '\nFor an asset with render_rule_ref, use the exact complete text at that key in '
        'render_rule_directory as its render_rules. For all other assets use their inline '
        'render_rules. Apply only the supplied rules for that asset. Do not output rule keys '
        'or the directory.\n'
    )
    return payload, system


def grammar_text(response_format):
    """Render the final schema once. Large choice sets already live in the schema."""
    from storyboard_schema_guide import build
    from storyboard_v4_wire import _check
    guide = build(response_format, validate=_check, fields_only=True)
    paths = {}
    for row in guide['fields']:
        match = re.match(r'enum=(ENUM_\d+)\b',row['details'])
        if match:
            paths.setdefault(match[1],row['path'])
    by_name = {row['name']: paths[row['name']] for row in guide['enum_sets']
               if len(row['values']) >= 8 and row['name'] in paths}
    def compact(match):
        key = match[1]
        return (key+' = the exact enum in response_format at '+by_name[key]+' (same complete list; no new IDs).'
                if key in by_name else match[0])
    return re.sub(r'^(ENUM_\d+)=.*$',compact,guide['text'],flags=re.M) if by_name else guide['text']
