"""Place retained version-only lines using model-declared source correspondences.

No language detection, translation matching or plot classification takes place here.
Raw lines and span receipts remain immutable. Only new projects opt into this policy.
"""
from bisect import bisect_left
from .episode_headers import is_heading

POLICY = 'EXPLICIT_BILINGUAL_ANCHORS_V1'


def merge(units, pieces, references, *, return_pieces=False):
    def finish(chunks, records):
        value=(''.join(text for _,text in chunks),records)
        return (*value,chunks) if return_pieces else value
    lookup = {row['id']:i for i,row in enumerate(units)}
    section = {}; current = None
    for row in units:
        if is_heading(row['text'].strip()): current = row['id']
        section[row['id']] = current
    headers = {source:target for source,target,kind in references if kind == 'header'}
    if not headers: return finish(pieces, [])
    # A repeated title inside the same retained episode is already in place.
    # Do not move its continuation ahead of the preceding original story.
    retained_headers={sid for sid,_ in pieces if section.get(sid)==sid}
    headers={source:target for source,target in headers.items()
             if not (lookup[target]<lookup[source] and
                     not any(lookup[target]<lookup[other]<lookup[source] for other in retained_headers))}
    if not headers: return finish(pieces, [])
    moving = {sid for sid,text in pieces if section.get(sid) in headers}
    if not moving: return finish(pieces, [])
    visible = {sid for sid,_ in pieces} - moving
    maps = {}
    for source,target,_ in references:
        source_header = section.get(source)
        if source_header not in headers: continue
        if target not in visible or section.get(target) != headers[source_header]:
            raise ValueError('双语合并锚点未指向同集保留版本：'+source+' → '+target)
        maps.setdefault(source_header, []).append((lookup[source], target))
    for anchors in maps.values():
        anchors.sort()
        target_order = [lookup[target] for _,target in anchors]
        if target_order != sorted(target_order):
            raise ValueError('双语对应顺序冲突，不能确定独有剧情的位置；原文已保留。')
    before = {}; after = {}; records = []; placements = {}
    for sid,text in pieces:
        if sid not in moving: continue
        source_header = section[sid]; anchors = maps.get(source_header, [])
        at = bisect_left([index for index,_ in anchors], lookup[sid])
        if at < len(anchors): target = anchors[at][1]; position = 'before'; destination = before
        elif at: target = anchors[at-1][1]; position = 'after'; destination = after
        else: raise ValueError('独有剧情缺少同集对应锚点：'+sid+'；原文已保留。')
        # For an explicitly split source row, keep an exact retained suffix
        # after its translated counterpart; retain an original prefix before it.
        if at<len(anchors) and anchors[at][0]==lookup[sid]:
            raw=units[lookup[sid]]['text'];offset=raw.find(text)
            if offset>0 and raw.find(text,offset+1)<0:
                position='after';destination=after
        destination.setdefault(target, []).append((sid,text))
        key=(sid,target,position,text)
        if key not in placements:
            placements[key] = True
            raw=units[lookup[sid]]['text'];offset=raw.find(text)
            records.append({'source_line_id':sid,'anchor_line_id':target,'position':position,
                            **({'source_start':offset,'source_end':offset+len(text)} if offset>=0 and raw.find(text,offset+1)<0 else {}),
                            'source_episode_header':source_header,'retained_episode_header':headers[source_header]})
    output=[]; emitted_before=set(); last={sid:i for i,(sid,_) in enumerate(pieces) if sid not in moving}
    for i,(sid,text) in enumerate(pieces):
        if sid in moving: continue
        if sid not in emitted_before:
            output.extend(before.get(sid,[])); emitted_before.add(sid)
        output.append((sid,text))
        if last[sid] == i: output.extend(after.get(sid,[]))
    chunks=[];previous_id=None;previous_text=''
    for sid,text in output:
        if (chunks and sid!=previous_id and (sid in moving or previous_id in moving)
                and previous_text==units[lookup[previous_id]]['text']
                and not previous_text.endswith(('\n','\r'))):
            chunks.append((previous_id,'\n'))
            for record in records:
                if record['source_line_id']==previous_id:record['separator_added_after']=True
        chunks.append((sid,text));previous_id=sid;previous_text=text
    return finish(chunks, records)
