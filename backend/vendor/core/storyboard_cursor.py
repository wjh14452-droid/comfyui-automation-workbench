"""Version-bound paragraph and intra-paragraph checkpoints; legacy integers remain valid."""
import json


class SourceCursorEvidenceMismatch(ValueError):
    def __init__(self, cursor, block):
        super().__init__('Cursor source evidence mismatch')
        self.diagnostic = {
            'code': 'SOURCE_CURSOR', 'path': 'next_cursor/done', 'message': str(self),
            'returned_cursor': cursor,
            'original_paragraph_id': block['id'],
            'original_text': block['text'],
            'expected_prefix_at_returned_offset': block['text'][:cursor['offset']],
            'requirement': 'Select the first unconsumed ORIGINAL source boundary, including the speaker label. '
                'Copy original_text[:offset] exactly. Do not use production_text or translated/rewritten '
                'dialogue to calculate it. This diagnostic is not source coverage or a corrected cursor.'}

def blocks_of(script):
    return [b for b in script.get('blocks',[]) if str(b.get('text','')).strip()]

def position(cursor, blocks=None):
    if isinstance(cursor,int) and not isinstance(cursor,bool):
        index, offset = cursor, 0
    elif isinstance(cursor,dict):
        index,offset=cursor.get('paragraph'),cursor.get('offset')
        if any(not isinstance(x,int) or isinstance(x,bool) for x in (index,offset)):
            raise ValueError('Invalid paragraph cursor')
    else: raise ValueError('Invalid source cursor')
    if index<0 or offset<0: raise ValueError('Negative source cursor')
    if blocks is not None:
        if index>len(blocks) or (index==len(blocks) and offset): raise ValueError('Cursor beyond production')
        if offset:
            text=str(blocks[index]['text'])
            if offset>=len(text): raise ValueError('Finished paragraph must advance to next paragraph')
            if cursor.get('paragraph_id')!=blocks[index]['id'] or cursor.get('consumed_prefix')!=text[:offset]:
                raise SourceCursorEvidenceMismatch(cursor, blocks[index])
    return index,offset

def transition(start,end,done,blocks):
    a,b=position(start,blocks),position(end,blocks)
    if b<=a or not isinstance(done,bool) or done!=(b==(len(blocks),0)):
        raise ValueError('Storyboard cursor/done does not match production interval')
    return a,b

def fragments(start,end,blocks):
    a,b=position(start,blocks),position(end,blocks)
    result=[]
    for i in range(a[0],min(len(blocks),b[0]+bool(b[1]))):
        text=str(blocks[i]['text']);lo=a[1] if i==a[0] else 0;hi=b[1] if i==b[0] else len(text)
        result.append({'paragraph_id':blocks[i]['id'],'start':lo,'end':hi,'source_text':text[lo:hi]})
    return result

def final_in_script(cursor,script):
    return position(cursor,blocks_of(script))==(len(blocks_of(script)),0)

def normalize_envelope(output):
    """Only relocate unambiguous transport fields; preserve original stored output."""
    if not isinstance(output, dict) or not isinstance(output.get('segment'), dict):
        raise ValueError('Storyboard Agent must return an atomic VIDEO_SEGMENT')
    result = dict(output); segment = dict(output['segment']); result['segment'] = segment
    for key in ('next_cursor', 'done'):
        if key in segment:
            if key in result and (type(result[key]) is not type(segment[key]) or result[key] != segment[key]):
                raise ValueError('Conflicting storyboard transport field: ' + key)
            result[key] = segment.pop(key)
    return result


def align_speaker_prefixed_cursor(output, blocks):
    """Restore an omitted dialogue speaker label only when source text proves it."""
    cursor = output.get('next_cursor') if isinstance(output, dict) else None
    if not isinstance(cursor, dict):
        return output
    index, offset = cursor.get('paragraph'), cursor.get('offset')
    if not isinstance(index, int) or isinstance(index, bool) or not isinstance(offset, int) or isinstance(offset, bool):
        return output
    if index < 0 or index >= len(blocks) or offset <= 0:
        return output
    block = blocks[index]
    speaker = str(block.get('speaker') or '').strip()
    text = str(block.get('text') or '')
    label = speaker + ': '
    copied = cursor.get('consumed_prefix')
    if not speaker or not text.startswith(label) or not isinstance(copied, str):
        return output
    if cursor.get('paragraph_id') != block.get('id') or copied != text[len(label):len(label)+len(copied)]:
        return output
    if offset != len(copied) or text[:offset] == copied:
        return output
    corrected_offset = len(label) + len(copied)
    corrected_cursor = index + 1 if corrected_offset == len(text) else {
        **cursor, 'offset': corrected_offset, 'consumed_prefix': text[:corrected_offset]}
    return {**output, 'next_cursor': corrected_cursor}
