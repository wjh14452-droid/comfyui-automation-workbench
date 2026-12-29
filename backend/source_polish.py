"""Source-line correction transport; semantic decisions belong to the model."""
import copy
import hashlib
import re
from .source_draft import lines
from .episode_headers import headings, number
from .input_budget import fit_request
from .text_stage_schema import obj as _object

POLICY='SOURCE_POLISH_V1'
SYSTEM=('结合完整可见原稿和上下文，仅修正有明确依据的原文错误，例如确属同一人物的人名同音错字。'
        '不能因姓名相似合并不同人物；依据不足时放入unresolved，不猜测。保持剧情、动作、对白含义、各自语言和人物身份，'
        '不改变集场划分或编号；可调整原场标题编号与日夜、内外标记之间的空格（如38-2日/内→38-2 日/内），不得新增、删除或拆并行。'
        '不翻译缺失译文，也不重写已有重复译文。source_lines为本次可编辑行；'
        'context仅供判断，不能编辑。每项original必须逐字复制整行及原换行，replacement只替换该行且保留其换行。'
        'evidence_line_ids列出有依据的原文编号；没有错误时edits和unresolved均为空数组。')
STRING={'type':'string'}


def _schema():
    edit=_object({'source_line_id':STRING,'original':STRING,'replacement':STRING,'reason':STRING,
                  'evidence_line_ids':{'type':'array','items':STRING}})
    issue=_object({'source_line_id':STRING,'reason':STRING})
    return _object({'edits':{'type':'array','items':edit},'unresolved':{'type':'array','items':issue}})


def _original(source):
    text=source.get('text',source.get('original_text'))
    if not isinstance(text,str) or not text:raise ValueError('原稿为空。')
    return text


def _hash(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def request(source,capacity,cursor=0):
    """Freeze a contiguous source range; cursor is the zero-based next line."""
    text=_original(source);units=lines(text)
    if type(cursor) is not int or not 0<=cursor<=len(units):raise ValueError('润色游标无效。')
    if cursor==len(units):return None
    capacity=capacity or {};fmt={'type':'json_schema','json_schema':{'name':'source_polish_v1','strict':True,'schema':_schema()}}
    source_sha=_hash(text)
    def make(end):
        payload={'task':'source_polish','source_lines':units[cursor:end],
                 'context_before':units[max(0,cursor-5):cursor],'context_after':units[end:min(len(units),end+5)]}
        return {'system':SYSTEM,'payload':payload,'response_format':fmt,'polish_policy':POLICY,
                'source_sha256':source_sha,'start_index':cursor,'end_index':end,'total_lines':len(units)}
    return fit_request(make, cursor, len(units), capacity, '单行原稿与上下文超过输入容量。')


from .source_scene_metadata import SCENE_NUMBER as _SCENE


def _signature(text):
    hs=headings(text)
    episode=tuple(number(x.group('number'),-1) for x in hs)
    m=_SCENE.match(text)
    return episode,tuple(int(x) for x in m.groups()) if m else None


def _ending(text):
    if text.endswith('\r\n'):return '\r\n'
    if text.endswith('\n'):return '\n'
    if text.endswith('\r'):return '\r'
    return ''


def response_result(obj, frozen_request, source, previous_records=None):
    """Validate records against the frozen current input, not a rewritten batch."""
    text=_original(source);units=lines(text);lookup={x['id']:x for x in units}
    if frozen_request.get('polish_policy')!=POLICY or frozen_request.get('source_sha256')!=_hash(text):raise ValueError('原稿润色依据已变化。')
    start=frozen_request.get('start_index');end=frozen_request.get('end_index')
    if type(start) is not int or type(end) is not int or not 0<=start<end<=len(units) or frozen_request.get('total_lines')!=len(units) or frozen_request.get('payload',{}).get('source_lines')!=units[start:end]:raise ValueError('原稿润色范围无效。')
    if not isinstance(obj,dict) or set(obj)!={'edits','unresolved'} or not isinstance(obj['edits'],list) or not isinstance(obj['unresolved'],list):raise ValueError('原稿润色格式无效。')
    eligible={x['id'] for x in units[start:end]};seen=set();edits=[];unresolved=[]
    def validate(row,allowed):
        if not isinstance(row,dict) or set(row)!={'source_line_id','original','replacement','reason','evidence_line_ids'}:raise ValueError('原稿修改字段无效。')
        sid=row['source_line_id'];original=row['original'];replacement=row['replacement'];evidence=row['evidence_line_ids']
        if not isinstance(sid,str) or sid not in allowed or sid in seen:raise ValueError('原稿修改行号无效或重复。')
        if original!=lookup[sid]['text'] or not isinstance(replacement,str) or not replacement.strip() or not isinstance(row['reason'],str) or not row['reason'].strip():raise ValueError('原文或修改说明无效。')
        ending=_ending(original)
        if _ending(replacement)!=ending or len(replacement.splitlines(keepends=True))!=1 or _signature(original)!=_signature(replacement):
            raise ValueError(f'{sid}：修改改变行结构或集场编号（{_signature(original)} → {_signature(replacement)}）。')
        if not isinstance(evidence,list) or not evidence or any(not isinstance(x,str) or x not in lookup for x in evidence):raise ValueError('原文证据编号无效。')
        seen.add(sid);return copy.deepcopy(row)
    previous=[]
    for row in previous_records or []:previous.append(validate(row,{item['id'] for item in units[:start]}))
    for row in obj['edits']:edits.append(validate(row,eligible))
    for row in obj['unresolved']:
        if not isinstance(row,dict) or set(row)!={'source_line_id','reason'} or not isinstance(row['source_line_id'],str) or row['source_line_id'] not in eligible or row['source_line_id'] in seen or not isinstance(row['reason'],str) or not row['reason'].strip():raise ValueError('待确认行无效。')
        seen.add(row['source_line_id']);unresolved.append(copy.deepcopy(row))
    all_records=previous+edits;by_id={r['source_line_id']:r['replacement'] for r in all_records}
    return {'source_text':''.join(by_id.get(row['id'],row['text']) for row in units),'records':all_records,
            'batch_records':edits,'unresolved':unresolved,'next_cursor':end,'complete':end==len(units),
            'source_sha256':_hash(text),'policy':POLICY}
