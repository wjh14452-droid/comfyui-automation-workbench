"""Exact, caller-frozen source-speech boundary; no model or data writes.

Read the ORIGINAL paragraph and offsets, including when a cursor is inside a
line. Never infer speech from the generated candidate or rewrite legacy source.
Only explicit speaker-colon syntax or existing typed speech blocks is parsed.
"""
from copy import deepcopy
import re

KEY='storyboard_source_speech_policy'
POLICY='EXACT_SOURCE_SPEECH_V1'
_VOICE=re.compile(r'(?:[（(]\s*(O\.?S\.?|V\.?O\.?|内心|心声|画外音|旁白)\s*[）)]|(?:\s+|(?<=[\u3400-\u9fff]))(O\.?S\.?|V\.?O\.?))\s*$',re.I)
_HEADER=re.compile(r'^\s*([^\n：:]{1,48})[：:]')
_NON_SPEAKERS={'人物','场景','地点','时间','镜头','画面','字幕','备注','音效','音乐','出场人物','场次','角色','Scene','Location','Time','Characters'}
_PHYSICAL_TEXT_HEADERS=frozenset(('屏幕显示','屏显','画面文字','手机显示','手机屏幕','门牌','招牌','路牌','标牌','物件文字'))
_NON_SPEAKERS.update(_PHYSICAL_TEXT_HEADERS|{'动作','行动','描述','画面描述'})
_EXTRA_DIRECTIONS=frozenset(('威胁','担心','双臂环胸','痛叫捂住脸','震惊'))
_EXPLICIT_AGE_NAME=re.compile(r'^(?:成年|幼年|少年|婴儿|童年|老年|青年|中年|幼儿|adult\s|adolescent\s|child\s|infant\s|elderly\s)|[（(]\s*\d+\s*岁\s*[）)]$',re.I)
_MUSIC_SUFFIX=re.compile(r'[（(]\s*(?:唱|唱歌|演唱|哼唱|singing|sings)\s*[）)]\s*$',re.I)
_MUSIC_NOTES=frozenset(('唱','唱歌','演唱','哼唱','singing','sings'))
_MUSIC_KINDS=frozenset(('song','lyrics','singing','music','music_playback'))
_PREFIX=re.compile(r'^\s*(?:（([^（）\n]*)）|\(([^()\n]*)\))\s*')
_READ_ALOUD=re.compile(r'(?:大声|轻声|低声|高声)?(?:念出|读出|朗读)[：:]\s*(?:“(?P<cn>[^”\r\n]+)”|"(?P<en>[^"\r\n]+)")')

def _explicit_read_aloud(line,context):
    """Only an explicitly named locked person reading a quoted line is speech."""
    from storyboard_actor_binding import _names
    if not line.lstrip().startswith(('▲','△')):return None
    found=_READ_ALOUD.search(line)
    if not found:return None
    group='cn' if found.group('cn') is not None else 'en'
    prefix=line[:found.start()]
    owners=[]
    for asset in context.get('global_asset_registry',[]):
        if asset.get('asset_type')!='CHARACTER':continue
        for name in _names(asset):
            if re.match(r'^\s*[▲△]\s*'+re.escape(name),prefix):
                owners.append((name,asset.get('asset_id')))
    if not owners:return None
    longest=max(len(x[0]) for x in owners);owners=[x for x in owners if len(x[0])==longest]
    if len({x[1] for x in owners})!=1:return None
    lead=re.match(r'^\s*[▲△]\s*'+re.escape(owners[0][0]),prefix)
    remainder=prefix[lead.end():]
    if re.search(r'听到|听见|让[^，。；]*|请[^，。；]*|命令[^，。；]*',remainder):return None
    for asset in context.get('global_asset_registry',[]):
        if asset.get('asset_type')!='CHARACTER' or asset.get('asset_id')==owners[0][1]:continue
        if any(name in remainder for name in _names(asset)):return None
    return {'speaker':owners[0][0],'text':found.group(group),'start':found.start(group),'end':found.end(group)}

def validate_marker(context):
    if KEY in context and context[KEY]!=POLICY:raise ValueError('Unsupported frozen source speech policy')
    return context.get(KEY)==POLICY

def enabled(context):return validate_marker(context)

def _speaker(value):
    name=str(value).strip();match=_VOICE.search(name);mode='spoken'
    if match:
        tag=(match.group(1) or match.group(2)).replace('.','').casefold()
        mode='internal' if tag in ('os','内心','心声') else 'off_screen' if tag=='画外音' else 'voice_over'
        name=name[:match.start()].strip()
    if name in ('旁白','解说'):mode='voice_over'
    return name,mode

def _body_start(text,start,*,path,issues):
    from dialogue_action_policy import inspect_text
    directions=[];at=start
    while True:
        m=_PREFIX.match(text[at:])
        if not m:break
        note=m.group(1) if m.group(1) is not None else m.group(2)
        tested=inspect_text(m.group(0).strip())
        if not tested['directions'] and note not in _EXTRA_DIRECTIONS:
            issues.append({'code':'SOURCE_SPEECH_DIRECTION_UNRESOLVED','path':path,
                'message':'Unrecognized leading parenthetical is not silently deleted or treated as audible speech',
                'annotation':m.group(0)})
            return at,directions
        directions.append(note);at+=m.end()
    return at,directions

def source_interval(context,end,*,by_block=None):
    """Pure source facts for one actual consumed interval, not the full window."""
    from storyboard_cursor import blocks_of,position
    script=context['production_script'];blocks=blocks_of(script)
    start=context['source_cursor'];a,b=position(start,blocks),position(end,blocks)
    if b==a:
        from storyboard_v4_wire import continuation_enabled
        if continuation_enabled(context):
            # Empty facts are not an authorization. The native candidate edge
            # guard proves the original child; issues() still rejects any
            # actual audible line against this empty source interval.
            result={'source_start':deepcopy(start),'source_end':deepcopy(end),
                'scope':'EXACT_CONSUMED_ORIGINAL_INTERVAL','utterances':[],
                'muted_source_music':[],'physical_source_text':[],'issues':[]}
            from storyboard_source_audio_policy import marker as audio_marker
            if audio_marker(context):result['source_audio_policy']='NO_MUSIC_OR_SINGING_V1'
            return result
    if b<=a:raise ValueError('Source speech interval must advance inside original source')
    utterances=[];muted=[];physical_text=[];problems=[]
    from storyboard_source_audio_policy import marker as audio_marker
    source_audio=audio_marker(context)
    from storyboard_source_directions import enabled as structural_enabled,label as structural_label,prefix as structural_prefix
    structural=structural_enabled(context)
    from storyboard_cast_image_planning import marker as cast_marker
    numbered=cast_marker(context)
    from production_source_projection import SUPPORTED_POLICIES,MODERN_POLICIES,BLOCK_KEY,grammar,VISUAL_ROLES_POLICY
    from source_voice_syntax_v4 import DEVICE_VOICE
    source_policy=script.get('source_projection_contract')
    new_confirmed_source=source_policy in SUPPORTED_POLICIES
    current_source=source_policy in MODERN_POLICIES
    # The V3 label allows source directions longer than the legacy 48-char
    # header. Select this bound only for the immutable new confirmed syntax.
    source_header=re.compile(r'^\s*([^\n：:]{1,4096})[：:]') if new_confirmed_source and structural else _HEADER
    if current_source and structural:
        from source_voice_syntax_v4 import PREFIX as source_header
    def source_label(value):
        speaker,mode,notes=structural_label(value,_speaker,numbered=numbered,source_policy=source_policy)
        if new_confirmed_source or numbered:
            from production_source_projection import storyboard_voice_mode
            mode=storyboard_voice_mode(value,mode,numbered=numbered,policy=source_policy if new_confirmed_source else 'CONFIRMED_SOURCE_DIRECTIONS_V1')
        return speaker,mode,notes
    # Capture exact per-block slices for the director in this same scan.
    # Offsets are by block index, never by a guessed speaker or a text match.
    if by_block is not None:
        lists={'utterances':utterances,'muted_source_music':muted,'physical_source_text':physical_text,'issues':problems}
    for index in range(a[0],min(len(blocks),b[0]+bool(b[1]))):
        block=blocks[index]
        if by_block is not None:
            before={name:len(rows) for name,rows in lists.items()}
        # Confirmed headings with colons are not dialogue.
        if (block.get('analysis_only') is True or
                (new_confirmed_source and block.get('kind') in ('episode','scene','context','blank'))):
            if by_block is not None:by_block[index]={name:[] for name in lists}
            continue
        full=str(block.get('text',''));lo=a[1] if index==a[0] else 0;hi=b[1] if index==b[0] else len(full)
        base=0
        for line in full.splitlines(keepends=True):
            line_end=base+len(line)
            if line_end<=lo or base>=hi:base=line_end;continue
            if (source_policy == VISUAL_ROLES_POLICY and block.get('source_screen_label')
                    and block.get('kind') == 'action'):
                physical_text.append({'paragraph_id':block['id'], 'start':max(lo,base),
                                      'end':min(hi,line_end), 'text':full[max(lo,base):min(hi,line_end)].strip(),
                                      'header':'系统面板','audible':False,'preserve_source_required_visual':True})
                base=line_end
                continue
            speaker_view = line
            if block.get(BLOCK_KEY, {}).get('marked_dialogue'):
                from source_voice_syntax_v5 import mask_action_marks
                speaker_view = mask_action_marks(line)
            stripped=speaker_view.lstrip();m=source_header.match(speaker_view)
            label_directions=[]
            speaker=mode=None;body=None;parsed=None;music=block.get('kind') in _MUSIC_KINDS
            ambiguous_os=False;ambiguous_visual=False;ambiguous_visual_mixed=False
            if block.get('kind') in ('action','scene_action','stage_direction'):
                quoted=_explicit_read_aloud(line,context)
                if quoted:
                    left=max(lo,base+quoted['start']);right=min(hi,base+quoted['end'])
                    if left<right:
                        selected=full[left:right];trimmed=selected.strip()
                        if trimmed:
                            left+=len(selected)-len(selected.lstrip());right=left+len(trimmed)
                            utterances.append({'paragraph_id':block['id'],'start':left,'end':right,
                                'speaker':quoted['speaker'],'voice_mode':'spoken','text':trimmed,'directions':[]})
                    base=line_end;continue
                if _READ_ALOUD.search(line):
                    problems.append({'code':'SOURCE_SPEECH_SOURCE_LABEL_UNRESOLVED',
                        'path':'source.'+str(block.get('id')),
                        'message':'Explicit quoted speech has no unambiguous matching speaker identity.'})
            if m and not stripped.startswith(('△','▲','◆','INT.','EXT.')):
                label=m.group(1).strip()
                if script.get('source_visual_label_policy') in ('R52_SOURCE_VISUAL_LABEL_V1','R52_SOURCE_VISUAL_LABEL_V2'):
                    ambiguous_os=bool(re.search(r'(?:[（(]\s*O\.?S\.?\s*[）)]|(?:\s+|(?<=[\u3400-\u9fff]))O\.?S\.?)\s*$',label,re.I))
                    ambiguous_visual=bool(label=='视频' and re.fullmatch(r'\s*视频\s*[：:]\s*【[^】\r\n]+】\s*',line))
                    ambiguous_visual_mixed=bool(script.get('source_visual_label_policy')=='R52_SOURCE_VISUAL_LABEL_V2' and label=='视频' and re.match(r'\s*视频\s*[：:]\s*【[^】\r\n]+】\s*\S',line))
                    ambiguous_visual=ambiguous_visual or ambiguous_visual_mixed
                from asset_source_speaker_policy import _PHYSICAL_HEADERS
                printed=label in _PHYSICAL_TEXT_HEADERS or (source_policy==VISUAL_ROLES_POLICY and label.casefold() in _PHYSICAL_HEADERS)
                if printed:
                    physical_text.append({'paragraph_id':block['id'],'start':max(lo,base),'end':min(hi,line_end),'text':full[max(lo,base):min(hi,line_end)].strip(),'header':label,'audible':False,'preserve_source_required_visual':True})
                if not printed and label not in _NON_SPEAKERS:
                    music=music or bool(_MUSIC_SUFFIX.search(label)) or label in ('歌声','歌词','歌曲')
                    try:
                        if structural and not music:speaker,mode,label_directions=source_label(label)
                        else:speaker,mode=_speaker(_MUSIC_SUFFIX.sub('',label))
                        body=m.start(2) if current_source and structural else m.end()
                        if current_source and structural and not music:
                            parsed=grammar(source_policy).line(speaker_view.rstrip('\r\n'),numbered=numbered)
                            if parsed is None:raise ValueError('SOURCE_SPEAKER_SYNTAX_UNRESOLVED')
                            speaker=parsed['name'];mode=parsed['voice_channel'] or mode
                            if (source_policy == VISUAL_ROLES_POLICY and block.get('voice_source') == DEVICE_VOICE
                                    and mode == 'spoken'):
                                mode = 'voice_over'
                            projected=block.get('source_chibi_form') or {}
                            if projected.get('speaker') and block.get(BLOCK_KEY,{}).get('policy')==source_policy:
                                speaker=projected['speaker']
                            body=parsed['speech_start']
                            label_directions=[span['text'] for span in parsed['performance_spans']]
                    except ValueError as error:
                        problems.append({'code':'SOURCE_SPEECH_SOURCE_LABEL_UNRESOLVED','path':'source.'+str(block.get('id')),'message':str(error),'label':label})
                        base=line_end;continue
                    if (block.get('kind') in ('action','stage_direction','scene_action') and not music
                            and mode=='spoken' and not _name_ids(speaker,context)
                            and str(block.get('speaker','')).strip()!=speaker):
                        problems.append({'code':'SOURCE_SPEECH_SOURCE_LABEL_UNRESOLVED','path':'source.'+str(block.get('id')),'message':'An action-block colon label is not assumed to be an unregistered audible person','label':label})
                        speaker=None;body=None
            elif (block.get('kind') in ('dialogue','speech') and isinstance(block.get('speaker'),str)
                  and block['speaker'].strip() and len(full.splitlines())==1):
                try:
                    if structural:speaker,mode,label_directions=source_label(block['speaker'])
                    else:speaker,mode=_speaker(block['speaker'])
                    body=0
                except ValueError as error:
                    problems.append({'code':'SOURCE_SPEECH_SOURCE_LABEL_UNRESOLVED','path':'source.'+str(block.get('id')),'message':str(error)})
                    base=line_end;continue
            if body is None and music:speaker=block.get('speaker') or 'source_music';mode='spoken';body=0
            if not speaker or body is None:base=line_end;continue
            music_note=_PREFIX.match(line[body:])
            if music_note and (music_note.group(1) or music_note.group(2)) in _MUSIC_NOTES:
                music=True;body+=music_note.end()
            if current_source and structural and m:directions=[]
            elif structural:body,directions=structural_prefix(line,body,path='source.'+str(block.get('id')),issues=problems,source_policy=source_policy)
            else:body,directions=_body_start(line,body,path='source.'+str(block.get('id')),issues=problems)
            directions=label_directions+directions
            pieces=(parsed.get('speech_fragments') if parsed and not music else None) or [{'start':body,'end':len(line)}]
            for piece in pieces:
                left=max(lo,base+piece['start']);right=min(hi,base+piece['end'],line_end)
                if left>=right:continue
                selected=full[left:right];trimmed=selected.strip()
                if trimmed:
                    left+=len(selected)-len(selected.lstrip());right=left+len(trimmed)
                    fact={'paragraph_id':block['id'],'start':left,'end':right,'speaker':speaker,'voice_mode':mode,'text':trimmed,'directions':directions}
                    if ambiguous_os and mode=='internal':fact['ambiguous_os']=True
                    if ambiguous_visual:fact['ambiguous_visual']=True
                    if ambiguous_visual and script.get('source_visual_label_policy')=='R52_SOURCE_VISUAL_LABEL_V2':fact['ambiguous_visual_dual']=True
                    if ambiguous_visual_mixed:fact['ambiguous_visual_mixed']=True
                    if music:
                        if source_audio:
                            muted.append({**fact,'audible':False,'reason':'FROZEN_NO_MUSIC_OR_SINGING_KEEP_VISUALS_AND_ORIGINAL_LEDGER'})
                        elif context.get('h3_concrete_policy')=='H3_CONCRETE_DIRECTION_V1':
                            muted.append({**fact,'audible':False,'reason':'FROZEN_H3_SOURCE_MUSIC_SILENT_KEEP_VISUALS_AND_ORIGINAL_LEDGER'})
                        else:problems.append({'code':'SOURCE_SPEECH_MUSIC_POLICY_UNRESOLVED','path':'source.'+str(block['id']),'message':'Explicit singing is not ordinary recited dialogue; a frozen music-delivery rule is required'})
                    else:utterances.append(fact)
            base=line_end
        if by_block is not None:
            by_block[index]={name:rows[before[name]:] for name,rows in lists.items()}
    result={'source_start':deepcopy(start),'source_end':deepcopy(end),'scope':'EXACT_CONSUMED_ORIGINAL_INTERVAL',
            'utterances':utterances,'muted_source_music':muted,'physical_source_text':physical_text,'issues':problems}
    if source_audio:result['source_audio_policy']='NO_MUSIC_OR_SINGING_V1'
    return result

def request_metadata(context,end=None):
    if not enabled(context):return None
    from storyboard_cursor import blocks_of,position
    exact=end is not None
    if end is None and isinstance(context.get('source_interval'),dict):end=context['source_interval']['end'];exact=True
    if end is None:
        blocks=blocks_of(context['production_script']);end=min(len(blocks),position(context['source_cursor'],blocks)[0]+int(context.get('_format_window_width',12)))
    result=source_interval(context,end)
    if not exact:result['scope']='LOOKAHEAD_ONLY_SELECT_LEGAL_NEXT_CURSOR_NOT_ALL_REQUIRED_IN_ONE_VIDEO'
    return result

def _name_ids(name,context):
    from storyboard_actor_binding import _names,_definition
    people=[a for a in context.get('global_asset_registry',[]) if a.get('asset_type')=='CHARACTER']
    canonical={a['asset_id'] for a in people if str(a.get('name','')).casefold()==name.casefold()}
    # A canonical name can itself be the approved generic source name. It
    # must not prematurely restrict that biological identity to the base card.
    generic_proof=any(a.get('definition_status')=='LOCKED' and isinstance(_definition(a).get('source_name'),str)
        and _definition(a)['source_name'].casefold()==name.casefold() for a in people)
    if canonical and (_EXPLICIT_AGE_NAME.search(name) or not generic_proof):return canonical
    result={a['asset_id'] for a in people if name.casefold() in {n.casefold() for n in _names(a)}}
    # Explicit shared biological identity keys support source-name speech across
    # locked age forms. Never infer aliases from a similar-looking name/prose;
    # an explicitly named canonical age form above stays exact.
    keys={_definition(a).get('identity_key') for a in people if a['asset_id'] in result and a.get('definition_status')=='LOCKED'
          and isinstance(_definition(a).get('identity_key'),str) and _definition(a)['identity_key'].strip()}
    return result|{a['asset_id'] for a in people if a.get('definition_status')=='LOCKED' and isinstance(_definition(a).get('identity_key'),str)
                  and _definition(a).get('identity_key') in keys}

def identity_groups(asset_ids,context):
    """Only explicit locked identity keys link age forms; missing keys stay apart."""
    from storyboard_actor_binding import _definition
    groups=set()
    for a in context.get('global_asset_registry',[]):
        if a.get('asset_type')!='CHARACTER' or a.get('asset_id') not in asset_ids:continue
        key=_definition(a).get('identity_key')
        groups.add(('identity_key',key) if a.get('definition_status')=='LOCKED' and isinstance(key,str) and key.strip() else ('asset_id',a['asset_id']))
    return groups

def _same_owner(actual,expected,context):
    actual_name,_=_speaker(actual)
    from storyboard_group_visual_refs import directory as group_directory,member_for_name
    groups=group_directory(context.get('global_asset_registry',[]))
    actual_member=member_for_name(groups,actual_name)
    expected_member=member_for_name(groups,expected)
    if actual_member is not None or expected_member is not None:
        return bool(actual_member and expected_member
            and (actual_member[0]['character_id'],actual_member[1]['member_key'])
                == (expected_member[0]['character_id'],expected_member[1]['member_key']))
    left,right=_name_ids(actual_name,context),_name_ids(expected,context)
    if len(identity_groups(left,context))>1 or len(identity_groups(right,context))>1:return False
    if actual_name==expected:return True
    return bool(left and right and left.intersection(right))

def issues(segment,context,end):
    if not enabled(context):return []
    if segment.get('_manual_prompt_override') is True:
        return [{'code':'SOURCE_SPEECH_MANUAL_BOUNDARY','path':'segment','message':'Manual prompt compilation is separate; provider output cannot claim a caller override to skip source checks'}]
    try:facts=source_interval(context,end)
    except (ValueError,TypeError,KeyError,IndexError) as exc:
        return [{'code':'SOURCE_SPEECH_INTERVAL','path':'source_cursor/next_cursor','message':str(exc)}]
    if facts['issues']:return facts['issues']
    expected=facts['utterances'];at=offset=0;problems=[]
    def add(code,path,message,**extra):problems.append({'code':code,'path':path,'message':message,**extra})
    shots=segment.get('shots')
    if not isinstance(shots,list):return [] # ordinary technical validator owns shape
    for si,shot in enumerate(shots):
        lines=shot.get('dialogue') if isinstance(shot,dict) else None
        if not isinstance(lines,list):continue
        for di,line in enumerate(lines):
            if not isinstance(line,dict) or not isinstance(line.get('text'),str):continue
            path=f'shots[{si}].dialogue[{di}]';remaining=line['text'].strip()
            if not remaining:continue
            while remaining:
                if at>=len(expected):
                    add('SOURCE_SPEECH_EXTRA',path,'No additional audible words belong to this consumed source interval',actual_text=remaining);return problems
                source=expected[at];tail=source['text'][offset:]
                if not _same_owner(line.get('speaker',''),source['speaker'],context):
                    add('SOURCE_SPEECH_OWNER',path+'.speaker','Source voice owner differs; do not borrow a listener',expected_speaker=source['speaker'],actual_speaker=line.get('speaker'))
                allowed=(source['voice_mode'],) if source['voice_mode'] in ('internal','voice_over','off_screen') else ('spoken','off_screen')
                if source.get('ambiguous_os') is True:allowed=('internal','off_screen')
                if line.get('voice_mode') not in allowed:
                    add('SOURCE_SPEECH_VOICE_MODE',path+'.voice_mode','Preserve explicit source OS/VO; ordinary speech may be staged on/off screen',expected_mode=source['voice_mode'],actual_mode=line.get('voice_mode'))
                take=min(len(remaining),len(tail))
                if remaining[:take]!=tail[:take]:
                    add('SOURCE_SPEECH_TEXT',path+'.text','Preserve exact original consumed words and order; do not summarize, alter, skip or repeat',expected_text=tail,actual_text=remaining,paragraph_id=source['paragraph_id']);return problems
                remaining=remaining[take:];offset+=take
                if offset==len(source['text']):at+=1;offset=0
            # Splitting an English utterance may place a separating source space
            # at a shot boundary. Never erase spaces inside an actual utterance.
            if at<len(expected):
                tail=expected[at]['text'][offset:];offset+=len(tail)-len(tail.lstrip())
                if offset==len(expected[at]['text']):at+=1;offset=0
    if at<len(expected):
        add('SOURCE_SPEECH_MISSING','shots.dialogue','Consumed original dialogue remains; choose an earlier legal cursor if it does not fit this clip',paragraph_id=expected[at]['paragraph_id'],missing_text=expected[at]['text'][offset:])
    return problems
