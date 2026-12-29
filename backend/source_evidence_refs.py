"""Resolve explicitly bounded source ranges using the supplied episode blocks."""
import re


def expand_reference(ref, episode_blocks):
    """Return exact IDs for a validated range; otherwise leave the reference alone."""
    if not isinstance(ref,str) or ':' not in ref:return [ref]
    episode,part=ref.split(':',1)
    match=re.fullmatch(r'(P\d+)-(P\d+)',part)
    if not match:return [ref]
    ids=episode_blocks.get(episode)
    if not isinstance(ids,list) or len(ids)!=len(set(ids)):return [ref]
    try:start=ids.index(match.group(1));end=ids.index(match.group(2))
    except ValueError:return [ref]
    if start>end:return [ref]
    return [ref]+[episode+':'+item for item in ids[start:end+1]]


def source_block_index(sources):
    result={}
    for source in sources:
        if not isinstance(source,dict):continue
        draft=source.get('draft') or {};blocks=draft.get('blocks') if isinstance(draft,dict) else None
        if not isinstance(blocks,list) or not all(isinstance(b,dict) and isinstance(b.get('id'),str) for b in blocks):continue
        episode=source.get('episode_id')
        if isinstance(episode,str):result[episode]=[b['id'] for b in blocks]
    return result


def expanded_refs(refs,index):
    result=[];seen=set()
    for ref in refs:
        for value in expand_reference(ref,index):
            if isinstance(value,str):
                if value in seen:continue
                seen.add(value);result.append(value)
            elif value not in result:result.append(value)
    return result


def local_evidence_ids(refs, episode_id, ordered_ids):
    """Resolve only explicit local/qualified IDs and bounded ranges in this episode."""
    if not isinstance(refs,list):return []
    qualified=[ref if ':' in ref else episode_id+':'+ref for ref in refs if isinstance(ref,str)]
    allowed=set(ordered_ids);result=[]
    for ref in expanded_refs(qualified,{episode_id:ordered_ids}):
        if not isinstance(ref,str) or ':' not in ref:continue
        eid,sid=ref.split(':',1)
        if eid==episode_id and sid in allowed:result.append(sid)
    return result
