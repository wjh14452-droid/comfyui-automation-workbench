"""Source-owned physical writing. Actions and spoken dialogue remain separate."""
import re
from collections import Counter

CONTRACT='R52_SHOT_VISUAL_AUTHORITY_V1'
TAG=re.compile(r'\{\{TEXT_([1-9][0-9]*)\}\}')
QUOTE=re.compile(r'“([^”\r\n]{1,300})”|「([^」\r\n]{1,300})」|"([^"\r\n]{1,300})"')
HAN=re.compile(r'[\u3400-\u9fff]')
_LIGHT_LETTERING=r'(?<!灯)光字(?!样)|发光的(?:文字|字样)|\b(?:floating|glowing|holographic)\s+(?:lettering|text|words)\b'
_LIGHT_CUE=re.compile(_LIGHT_LETTERING,re.I)
CARRIERS=(
 ('phone',re.compile(r'手机(?:屏幕|屏显|显示|上)|群聊|高管群|短信|微信|置顶|红包|\b(?:phone screen|group chat|text message)\b',re.I)),
 ('computer',re.compile(r'电脑(?:屏幕|界面|上)|文件夹|回收站|按钮|鼠标|桌面|选项|\b(?:computer screen|folder|recycle bin|desktop dialog)\b',re.I)),
 ('stage screen',re.compile(r'\bLED\b|巨幕|大屏|红色滚动字|滚动的红字|屏幕红字|\bstage screen\b',re.I)),
 ('door sign',re.compile(r'门牌|门上的牌子|\b(?:door sign|doorplate)\b',re.I)),
 ('physical sign or document',re.compile(r'牌匾|路牌|招牌|告示|纸条|铭牌|告示牌|标签|刻着|写着|\b(?:sign|placard|label|engraved|written|note reads)\b',re.I)),
 ('in-world display',re.compile(r'屏幕|面板|弹窗|显示屏|界面|光幕|\b(?:screen|display|holographic panel)\b|'+_LIGHT_LETTERING,re.I)),
)
DISPLAY_CUE=re.compile(r'\b(?:text|screen|phone|display|panel|sign|label(?:ed|led)?|reads?|written|shows?|lettering|folder|button|chat|message|announcement|cursor|mouse)\b',re.I)
SCROLL=re.compile(r'红(?:色|字|框)?[^。！？；]{0,14}(?:滚动|滚屏)|滚动[^。！？；]{0,12}红字')
UNSAFE=re.compile(r'<[^>]+>|\{\{|[\x00-\x1f]|BIND_[A-Za-z0-9_]+|OFFSCREEN\(',re.I)

_PRINT_CONTEXT = re.compile(
    r'公告|文字|滚动|显示|弹出|写着|写有|印着|标着|刻着|题为|提示|字样|红字|红色大字|移到|选中|选项|标注'
    r'|\b(?:read(?:s)?|lettering|writes?|written|inscribed|engraved|labels?|label(?:ed|led)|displays?|shows?|scrolls?|pops? up|message)\b', re.I)
_PRINT_RIGHT = re.compile(r'^\s*(?:刷满|刷屏|的字样|的提示|(?:文件夹|按钮|选项|标识)|\b(?:message|folder|button|label|option|sign)\b)',re.I)
_SPEECH_LEFT=re.compile(r'(?:说|喊|叫|念|问|答道|\b(?:says?|yells?|shouts?|reads? aloud|asks?|replies?)\b)\s*[:：,]?\s*$',re.I)
_FIELD_END=re.compile(r'(?:最后一栏|末栏|报告栏|表格栏)\s*$')
_FIELD_LETTERS=re.compile(r'^\s*(?:几个|一行|一排)?(?:大字|小字|字样)')
_SCREEN_RESULT=re.compile(r'(?:屏幕|显示屏)(?:上)?(?:跳出|显示|弹出)(?:最终)?(?:鉴定|检测|检验)结果[：:]\s*([^\s“”「」"。！？；\r\n]{1,120}[。！？]?)\s*$')
_DISPLAY_CONTINUATION=re.compile(r'\s*(?:上面|其上|其中)?\s*(?:显示着?|写着|浮现|亮出|写有)\s*[：:]?\s*')
_CLAUSE_BREAK=re.compile(r'([。！？；，,;\n”」])')

def _carrier(text):
    return next((name for name,probe in CARRIERS if probe.search(text)),None)

def _paragraph_rows(payload):
    return {u['paragraph_id']:u for u in payload.get('source_units',())
            if u.get('kind')=='action' and not u.get('analysis_only')}

_PRINTED = re.compile(r'印着|打印字|英文(?:条款|抬头|笔迹)|签(?:下|着)|写下|标注着?|字迹|题签|engraved|printed|signed', re.I)
_PAPER = re.compile(r'签名栏|文件|纸面|纸页|笔迹|单子|单据|签字|抬头|表格|单副本|指示牌|牌子|信封|报告|化验单|标注|label|document|paper', re.I)
_READOUT = re.compile(r'显示|跳到|跳动|飙升|闪烁|跳出|跳上|定格|翻转|弹出|刷过|屏幕.*(?:数字|红字|英文)|进度条|倒计时')
_CLOCK_VAL = re.compile(r'(?:\d{1,2}:){1,2}\d{2}(?:\.\d+)?|\d{1,3}(?:\.\d+)?[%％]')
_SPOKEN_OR_SOUND = re.compile(r'(?:喊道|问道|念道|说着|说道|低语|嘀咕|大喊|回答|说出|朗读|复述|声音|一声|发出|想起|心想|自言自语)[^，。！？；\n]{0,15}$')
def _printed_detail(context, immediate, literal, right, prior):
    """Use nearby print/display verbs, not a paragraph-wide quotation rule."""
    if (_SPEECH_LEFT.search(immediate) or _SPOKEN_OR_SOUND.search(immediate)
            or re.match(r'^\s*(?:一?声|的声音|作响)',right)):
        return None
    if prior and re.fullmatch(r'\s*(?:与|和|及|、|and)\s*',immediate,re.I):
        return prior[-1]['carrier']
    near = re.split(r'[。！？；\n]', context)[-1]
    if _PRINTED.search(immediate) and (_PAPER.search(near) or _PAPER.search(right)):
        return 'physical sign or document'
    if re.search(r'(?:按下|点击|轻触|点选)\s*$',immediate) and re.search(r'界面|屏幕|页面|手机|按钮',context):
        return 'phone' if '手机' in context else 'in-world display'
    if _CLOCK_VAL.fullmatch(literal) and re.search(r'倒计时|进度条|(?:数字|读数).{0,10}(?:跳|定格|闪烁|变为|亮起)',immediate):
        return 'in-world display'
    if _READOUT.search(immediate) and re.search(r'倒计时|屏幕|面板|进度条|中控台|手机屏|账户界面',near):
        if not (re.search(r'数字|红字|英[文语]|进度条|提[示醒]|通知|倒计时|余额|屏幕|界面',immediate) or '通知' in right):
            return None
        return ('phone' if '手机' in near else 'computer' if '电脑' in near else 'in-world display')
    return None


# An explicit label in an action can introduce unquoted text. A described
# video, montage, spoken message or phone call is not a text label.
_LABELED=re.compile(r'(屏幕文字|道具文字|物件文字|手机文字|(?:屏幕|手机)(?:上)?显示(?:的)?消息|消息文字|配文|配(?:着|有)(?:醒目)?的?标题|添上一行字|发来(?:的)?消息|(?:手机|屏幕)(?:上)?跳出[^：:\r\n，。]{0,15}消息|^[\u3400-\u9fff]{1,6}消息)$')
def explicit_label(text,paragraph,episode):
    lead,sep,body=re.sub(r'^[▲△\s]+','',text).partition('：')
    if not sep:return None
    lead=lead.strip()
    if not _LABELED.search(lead) or re.search(r'语音|播报|念出|朗读|话音|传来声音|语音电话',lead):
        return None
    literal=body.strip()
    if not literal or len(literal)>300 or UNSAFE.search(literal) or not re.search(r'[\u3400-\u9fffA-Za-z0-9]',literal):
        return None
    if quoted:=QUOTE.fullmatch(literal):
        literal=next(v for v in quoted.groups() if v is not None)
    carrier='phone' if '手机' in lead else 'computer' if '电脑' in lead else _carrier(lead) or 'in-world display'
    return dict(text=literal,carrier=carrier,source_paragraph_id=paragraph,source_episode_id=episode,scrolling=False)

def pending_explicit_labels(project):
    """Upgrade earlier receipts of the same run without rewriting directions.

    The normal shot directory owns new requests. At completion restore only a
    provably unique action -> shot link if a worker predating the label parser
    has already published that shot. No inferred actor, voice or new lettering.
    """
    from . import native, storyboard_expansion as sp
    shared=None
    for ep in project.get('episodes',()):
        if not any(_LABELED.search(line.partition('：')[0].lstrip('▲△ ').rstrip())
                   for line in ep.get('text','').splitlines() if '：' in line):continue
        eid=ep['id']
        board=project.get('storyboards',{}).get(eid) or {}
        expanded=board.get('prompt_expansion') or {}
        if not expanded:continue
        if shared is None:shared=native.storyboard_batch(project)
        payload=native.storyboard_request(project,eid,payload_only=True,with_source=True,shared=shared)['payload']
        actions=_paragraph_rows(payload)
        owners={};held=set();numbers={}
        for sid,segment in sp.segment_rows(board):
            result=(expanded.get(sid) or {}).get('result') or {}
            if result.get('shot_authority_contract')!=CONTRACT:continue
            lists=result.get('shot_text_directory') or {}
            nums=[int(v['id'][5:]) for values in lists.values() for v in values
                  if re.fullmatch('TEXT_[0-9]+',v.get('id',''))]
            numbers[sid]=max(nums,default=0)
            for values in lists.values():
                held.update((v.get('source_paragraph_id'),v.get('text')) for v in values)
            for i,shot in enumerate(segment['shots'],1):
                for pid in dict.fromkeys(shot.get('source_paragraph_ids') or []):
                    if pid in actions:owners.setdefault(pid,[]).append((sid,str(i),shot.get('director_plan') or ''))
        for pid,options in owners.items():
            label=explicit_label(actions[pid]['text'],pid,eid)
            if not label or (pid,label['text']) in held:continue
            chosen=[v for v in options if label['text'] in v[2]] or options
            if len(chosen)!=1:continue
            sid,no,_=chosen[0]
            numbers[sid]+=1
            label.pop('scrolling')
            yield eid,sid,no,dict(label,id='TEXT_'+str(numbers[sid]))


def _literals(text,paragraph,episode):
    source={'source_paragraph_id':paragraph,'source_episode_id':episode}
    from .vendor.core.source_display_roles import panel_line
    if entry:=explicit_label(text,paragraph,episode):return [entry]
    if panel := panel_line(text):
        literal=panel[1].strip()
        if quote:=QUOTE.fullmatch(literal):
            literal=next(group for group in quote.groups() if group is not None)
        if re.search(r'[A-Za-z0-9\u3400-\u9fff]',literal) and not UNSAFE.search(literal):
            return [{'text':literal,'carrier':'in-world display',**source,'scrolling':False}]
        return []
    out=[]
    for m in QUOTE.finditer(text):
        literal=next(g for g in m.groups() if g is not None)
        if not re.search(r'[A-Za-z0-9\u3400-\u9fff]',literal) or UNSAFE.search(literal):continue
        context=text[max(0,m.start()-100):m.start()]
        clauses=_CLAUSE_BREAK.split(context)
        immediate=clauses[-1]
        right=re.split(r'[。！？；，,;\n]',text[m.end():m.end()+80])[0]
        carrier=_carrier(immediate) or _carrier(right)
        # A subjectless display continuation may inherit immediately preceding
        # luminous lettering across a comma, but never across a new sentence.
        continued_lettering = (not carrier and len(clauses)>2 and clauses[-2] in ('，', ',')
                               and _DISPLAY_CONTINUATION.fullmatch(immediate)
                               and _LIGHT_CUE.search(clauses[-3]) and _carrier(clauses[-3])=='in-world display')
        if continued_lettering:
            carrier='in-world display'
        printed_field = bool(_FIELD_END.search(immediate) and _FIELD_LETTERS.match(right))
        if printed_field:carrier='physical sign or document'
        detail=_printed_detail(context,immediate,literal,right,out)
        # A placard or a labelled readout may introduce the quote without
        # 写着. Bind only to a nearby physical carrier in the same action.
        if not detail and re.search(r'(?:竖着|立着|挂着|放着|举着|竖起|立起)(?:一[块面个])?[^，。；！？“”]{0,6}牌子\s*[:：]?\s*$',immediate):
            detail='physical sign or document'
        if not detail and re.fullmatch(r'\s*(?:(?:上面|其上|上边)(?:显示|写着)(?:着|了)?|(?:附[着有]?|配[着有]?|留[着有]?)?一行(?:小|大|红|白)?字)\s*[:：]?\s*',immediate):
            near=re.split(r'[！？；“”「」\n]',context)[-1]
            if (near.count('。')<=1 and not re.search(r'(?:说|喊|回答|问道|念道|开口|听见|听到|播报|传来|电话那头|声音|心想)',near)
                    and re.search(r'手机|电脑|屏幕|面板',near)):
                detail='phone' if '手机' in near else 'computer' if '电脑' in near else 'in-world display'
        if detail and (not carrier or not _PRINT_CONTEXT.search(immediate)):carrier=detail
        if not carrier:continue
        if (not detail and not printed_field and not continued_lettering and not _PRINT_CONTEXT.search(immediate) and not _LIGHT_CUE.search(immediate)
                and not _PRINT_RIGHT.search(text[m.end():m.end()+24])):
            continue
        if _SPEECH_LEFT.search(immediate):continue
        out.append({'text':literal,'carrier':carrier,**source,'scrolling':bool(SCROLL.search(context))})
    screen=_SCREEN_RESULT.search(text)
    if screen and re.search(r'\d(?:[%％]|[a-zA-Z]{0,4})[。！？]?$',screen[1]) and not UNSAFE.search(screen[1]):
        out.append({'text':screen[1],'carrier':'in-world display','source_paragraph_id':paragraph,
                    'source_episode_id':episode,'scrolling':False})
    return out

def directory(project,eid,plan,payload,*,first_segment=False,previous_payload=None,with_choices=False):
    """Assign source-owned text once, or issue an explicit ambiguous shot choice."""
    cur=_paragraph_rows(payload); candidates={}; shots=plan.get('shots',())
    used={ref for shot in shots for ref in shot.get('source_paragraph_ids') or () if ref in cur}
    extracted={ref:_literals(cur[ref]['text'],ref,eid) for ref in used}
    counts={ref:Counter((row['text'],row['carrier']) for row in rows) for ref,rows in extracted.items()}
    for n,shot in enumerate(shots,1):
        for ref in dict.fromkeys(shot.get('source_paragraph_ids') or ()):
            for row in extracted.get(ref,()):
                fact=(row['text'],row['carrier'])
                key=(row['source_episode_id'],ref,*fact)
                record=candidates.setdefault(key,{'row':row,'shots':[],'source_repeats':counts[ref][fact]>1})
                record['shots'].append(str(n))
    # Retain only the already-supported cross-episode scrolling continuation.
    first_scene=(shots or [{}])[0].get('scene_ref')
    if not candidates and first_segment and previous_payload and first_scene:
        for n,shot in enumerate(shots,1):
            if shot.get('scene_ref')!=first_scene or _carrier(shot.get('director_plan',''))!='stage screen' or not SCROLL.search(shot.get('director_plan','')):continue
            prev_eid,prev_plan,prev_payload=previous_payload
            if prev_plan.get('scene_ref')!=first_scene or not SCROLL.search(prev_plan.get('director_plan','')):continue
            if callable(prev_payload):
                prev_payload=prev_payload()
                previous_payload=(prev_eid,prev_plan,prev_payload)
            source=_paragraph_rows(prev_payload)
            prior=[r for pid in prev_plan.get('source_paragraph_ids',()) if pid in source
                   for r in _literals(source[pid]['text'],pid,prev_eid)
                   if r['scrolling'] and r['carrier']=='stage screen']
            if len({r['text'] for r in prior})==1:
                row={**prior[0],'continued_from_previous_episode':True}
                key=(prev_eid,row['source_paragraph_id'],row['text'],row['carrier'])
                candidates.setdefault(key,{'row':row,'shots':[]})['shots'].append(str(n))
    result={}; choices={}
    for i,entry in enumerate(candidates.values(),1):
        row={'id':'TEXT_'+str(i),**{k:v for k,v in entry['row'].items() if k!='scrolling'}}
        possible=list(dict.fromkeys(entry['shots']))
        exact=[n for n in possible if row['text'] in (shots[int(n)-1].get('director_plan') or '')]
        carrier=[n for n in possible if _carrier(shots[int(n)-1].get('director_plan') or '')==row['carrier']]
        owned=exact or carrier or possible
        if len(owned)>1 and not entry.get('source_repeats'):
            choices[row['id']]=owned
        for n in owned:result.setdefault(n,[]).append(dict(row))
    return (result,choices) if with_choices else result


def cross_index(segments, payload, saved):
    """Index each source fact once over the full episode; never mutate saved segments."""
    import hashlib
    source=_paragraph_rows(payload); facts={}
    extracted={ref:_literals(row['text'],ref,'') for ref,row in source.items()}
    counts={ref:Counter((row['text'],row['carrier']) for row in rows) for ref,rows in extracted.items()}
    for sid,segment in segments:
        for n,shot in enumerate(segment.get('shots',()),1):
            for ref in dict.fromkeys(shot.get('source_paragraph_ids') or ()):
                if ref not in source:continue
                for row in extracted[ref]:
                    if counts[ref][(row['text'],row['carrier'])]>1:
                        continue  # The source actually prints these words again.
                    key=(ref,row['text'],row['carrier'])
                    token='CROSS_'+hashlib.sha256(('\0'.join(key)).encode('utf-8')).hexdigest()[:16]
                    record=facts.setdefault(key,{'id':token,'candidates':[],'exact':[],'carrier_matches':[],'locked':None,'carrier':row['carrier'],'contexts':{}})
                    candidate=sid+'#'+str(n)
                    record['candidates'].append(candidate)
                    direction=shot.get('director_plan') or ''
                    if row['text'] in direction:record['exact'].append(candidate)
                    elif _carrier(direction)==row['carrier']:record['carrier_matches'].append(candidate)
                    brief=shot.get('director_plan') or ''
                    for literal in extracted[ref]:brief=brief.replace(literal['text'],'[in-world lettering]')
                    record['contexts'][candidate]=brief
    result={}
    for key,value in facts.items():
        if len({x.rsplit('#',1)[0] for x in value['candidates']})>1:
            value['candidates']=value['exact'] or value['carrier_matches'] or value['candidates']
            result[key]=value
    for sid, expansion in saved.items():
        remember_text_ownership(result, sid, expansion.get('result') or {})
    return result


def remember_text_ownership(index, segment_id, result):
    """Apply the saved decision even when its chosen shot is in a different segment."""
    def remember(entry, target):
        fact = index.get((entry.get('source_paragraph_id'), entry.get('text'), entry.get('carrier')))
        if fact and not fact['locked'] and target in fact['contexts']:
            fact['locked'] = target

    for assignment in (result.get('cross_text_assignments') or {}).values():
        remember(assignment, assignment.get('selected'))
    for number, entries in (result.get('shot_text_directory') or {}).items():
        for entry in entries:
            remember(entry, segment_id + '#' + number)


def scope_cross_segment(directory, choices, index, current_id, saved):
    """Prepare same-source cross-segment choices without changing any saved result."""
    entries={r['id']:r for rows in directory.values() for r in rows}
    cross={}; local={}; fixed={}
    for token,row in entries.items():
        if row.get('continued_from_previous_episode'):continue
        key=(row['source_paragraph_id'],row['text'],row['carrier']); fact=index.get(key)
        if not fact:continue
        candidates=[x for x in fact['candidates'] if x.rsplit('#',1)[0] not in saved]
        selected=fact['locked']
        if not selected and len(candidates)==1:selected=candidates[0]
        if selected:
            fixed[token]=selected
            sid,shot=selected.rsplit('#',1)
            if sid==current_id and not any(r['id']==token for r in directory.get(shot,[])):
                directory.setdefault(shot,[]).append(dict(row))
        elif candidates:
            for option in candidates:
                sid,shot=option.rsplit('#',1)
                if sid==current_id and not any(r['id']==token for r in directory.get(shot,[])):
                    directory.setdefault(shot,[]).append(dict(row))
            cross[fact['id']]=candidates
            local[fact['id']]={'id':token,'source_paragraph_id':key[0],'text':key[1],'carrier':key[2]}
        else:
            fixed[token]=''
        choices.pop(token,None)
    directory={shot:[r for r in rows if r['id'] not in fixed or fixed[r['id']]==current_id+'#'+shot]
               for shot,rows in directory.items() if any(r['id'] not in fixed or fixed[r['id']]==current_id+'#'+shot for r in rows)}
    return directory,choices,cross,local


def select_cross_directory(directory, local, choices, selected, segment_id):
    if not isinstance(selected,dict) or set(selected)!=set(choices):raise ValueError('跨段原字选择不完整。')
    if any(selected[k] not in options for k,options in choices.items()):raise ValueError('跨段原字选择超出范围。')
    assignments={key:{**local[key],'selected':value} for key,value in selected.items()}
    bytoken={value['id']:value['selected'] for value in assignments.values()}
    directory={shot:[r for r in rows if r['id'] not in bytoken or bytoken[r['id']]==segment_id+'#'+shot]
               for shot,rows in directory.items() if any(r['id'] not in bytoken or bytoken[r['id']]==segment_id+'#'+shot for r in rows)}
    return directory,assignments

def select_directory(directory, choices, selected):
    """Validate the model's single choice and retain it for exactly one shot."""
    if not isinstance(selected,dict) or set(selected)!=set(choices):
        raise ValueError('画面文字镜头选择不完整。')
    if any(not isinstance(selected[k],str) or selected[k] not in allowed for k,allowed in choices.items()):
        raise ValueError('画面文字镜头选择超出范围。')
    return {shot:[r for r in rows if r['id'] not in choices or selected[r['id']]==shot]
            for shot,rows in directory.items() if any(r['id'] not in choices or selected[r['id']]==shot for r in rows)}

def mask_source(value, entries):
    """Avoid asking the model to copy the same issued physical words."""
    if not isinstance(value,str):return value
    for row in sorted(entries,key=lambda x:-len(x['text'])):
        value=value.replace(row['text'],'{{'+row['id']+'}}')
    return value


_HUMAN_SUBJECT=re.compile(r'\b(?:he|she|they|someone|the (?:actor|man|woman|speaker|listener)|BIND_[A-Za-z0-9_]+)\s+(?:[\w-]+\s+){0,2}(?:says?|speaks?|asks?|shouts?|yells?|whispers?|recites?|pronounces?|reads?\s+aloud)\b[^;,.!?]{0,30}$',re.I)
_ALOUD_SUFFIX=re.compile(r'^[”"’)]*\s*(?:aloud|out loud)\b',re.I)

def spoken_literal(value):
    for m in TAG.finditer(value):
        left=value[max(0,m.start()-110):m.start()].rstrip(' “"')
        if _HUMAN_SUBJECT.search(left) or _ALOUD_SUFFIX.search(value[m.end():]):
            return True
    return False

def normalize(value, entries):
    """Recognize only proven quotations; don't accept arbitrary Chinese prose."""
    byid={r['id']:r for r in entries}
    quote_spans=[]
    def replace(m):
        body=next(g for g in m.groups() if g is not None)
        prefix=value[max(0,m.start()-145):m.start()]
        if not DISPLAY_CUE.search(prefix):return m.group(0)
        # An English sentence-ending period is sometimes moved inside
        # quotation marks. Restore the exact authored inscription.
        matches=[r for r in entries if (body==r['text'] or (body.endswith('.') and body[:-1]==r['text'])
                 or (r.get('continued_from_previous_episode') and r['text'].startswith(body+' · ')))]
        if len(matches)!=1:return m.group(0)
        row=matches[0]
        quote_spans.append(row['id'])
        return '{{'+row['id']+'}}'+('.' if body.endswith('.') and not row['text'].endswith('.') else '')
    normalized=QUOTE.sub(replace,value)
    unknown=[m.group() for m in TAG.finditer(normalized) if 'TEXT_'+m.group(1) not in byid]
    malformed='{{' in TAG.sub('',normalized) or '}}' in TAG.sub('',normalized)
    han=bool(HAN.search(normalized))
    return normalized,unknown,malformed,han,quote_spans

def render(direction, entries):
    """Bind each issued label to its physical carrier; never narrate it."""
    if spoken_literal(direction):raise ValueError('画面文字不得变成朗读或对白。')
    byid={r['id']:r for r in entries}
    if any(r.get('carrier') not in {c for c,_ in CARRIERS} or not isinstance(r.get('text'),str)
           or UNSAFE.search(r['text']) for r in byid.values()):
        raise ValueError('剧内文字或载体不符合已锁定格式。')
    seen=set()
    def replace(m):
        key='TEXT_'+m.group(1)
        if key not in byid:raise ValueError('动作提示词引用未签发的剧内文字。')
        row=byid[key]
        if key in seen:return 'the same in-world lettering'
        seen.add(key)
        return '“'+row['text']+'” (visible only on the physical '+row['carrier']+')'
    body=TAG.sub(replace,direction)
    fixed=[]
    for key,r in byid.items():
        if key not in seen:
            fixed.append('On the physical '+r['carrier']+' only, display the exact original lettering “'+r['text']+'”.')
    if byid:fixed.append('In-world lettering is visual only: do not read it aloud or use it as overlay text.')
    return body, ' '.join(fixed)
