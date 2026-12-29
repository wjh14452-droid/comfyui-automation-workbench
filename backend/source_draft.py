"""Source-span transport for arranging a script without retyping its contents."""
import copy
import json
import re
from collections import Counter
from .episode_headers import headings, is_heading, number
from .source_scene_metadata import SCENE_NUMBER

CONTRACT='R52_SOURCE_SPAN_DRAFT_V1'
PAIRED_CONTRACT='R52_SOURCE_SPAN_DRAFT_V2'
AUDITED_CONTRACT='R52_SOURCE_SPAN_DRAFT_V3'
PAIRED_CONTRACTS=frozenset((PAIRED_CONTRACT,AUDITED_CONTRACT))
SUPPORTED_CONTRACTS=frozenset((CONTRACT,*PAIRED_CONTRACTS))


def lines(text):
    if not isinstance(text,str) or not text:
        raise ValueError('原稿为空。')
    return [{'id':f'L{i:06d}','text':line} for i,line in enumerate(text.splitlines(keepends=True),1)]


def normalize_batch_references(source_text, spans, start, stop):
    """Normalize only unambiguous IDs and relocate declarations by source ID."""
    units=lines(source_text);lookup={row['id']:i for i,row in enumerate(units)}
    if not isinstance(spans,list) or not 0<=start<stop<=len(units):return spans,[]
    spans=copy.deepcopy(spans);changes=[];batch_ids={row['id'] for row in units[start:stop]};all_ids=set(lookup)
    def canon(value,eligible):
        if not isinstance(value,str) or value in eligible:return value
        if not re.fullmatch(r'L[0-9]{1,12}',value):return value
        fixed='L'+str(int(value[1:])).zfill(6)
        if fixed in eligible:
            changes.append({'kind':'leading_zero','from':value,'to':fixed});return fixed
        return value
    boundaries=[];cursor=start
    for span in spans:
        if not isinstance(span,dict):return spans,changes
        span['source_end_id']=canon(span.get('source_end_id'),batch_ids)
        end=lookup.get(span.get('source_end_id'))
        if end is None or not cursor<=end<stop:return spans,changes
        boundaries.append((cursor,end));cursor=end+1
        for item in span.get('line_splits',[]) if isinstance(span.get('line_splits',[]),list) else []:
            if isinstance(item,list) and len(item)==3:item[0]=canon(item[0],batch_ids)
            elif isinstance(item,dict) and 'source_line_id' in item:item['source_line_id']=canon(item['source_line_id'],batch_ids)
        for ref in span.get('alternate_refs',[]) if isinstance(span.get('alternate_refs',[]),list) else []:
            if isinstance(ref,list) and len(ref)==3:
                ref[0]=canon(ref[0],batch_ids);ref[1]=canon(ref[1],all_ids)
        for ref in span.get('dialogue_refs',[]) if isinstance(span.get('dialogue_refs',[]),list) else []:
            if isinstance(ref,list) and len(ref) in (5,7):
                ref[0]=canon(ref[0],batch_ids)
                for i in (2,3,4,*((5,6) if len(ref)==7 else ())):
                    if ref[i] is not None:ref[i]=canon(ref[i],all_ids)
    moves=[]
    for index,span in enumerate(spans):
        refs=span.get('dialogue_refs')
        if not isinstance(refs,list):continue
        for ref in refs:
            if not isinstance(ref,list) or len(ref) not in (5,7):continue
            source_index=lookup.get(ref[0]);left,right=boundaries[index]
            if source_index is None or left<=source_index<=right:continue
            target=next((i for i,(a,b) in enumerate(boundaries) if a<=source_index<=b),None)
            if target is not None and isinstance(spans[target].get('dialogue_refs'),list):moves.append((index,target,ref))
    for source,target,ref in moves:
        spans[source]['dialogue_refs'].remove(ref);spans[target]['dialogue_refs'].append(ref)
        changes.append({'kind':'dialogue_ref_relocated','source_line_id':ref[0],
                        'from_end':spans[source]['source_end_id'],'to_end':spans[target]['source_end_id']})
    return spans,changes


def _line_splits(span, expected, start, end, lookup=None, contract=CONTRACT):
    """Resolve exact, unambiguous anchors without classifying source content."""
    values=span.get('line_splits',[])
    if not isinstance(values,list):raise ValueError('行内切分必须是数组。')
    if not values:return {}
    if lookup is None:lookup={row['id']:i for i,row in enumerate(expected)}
    result={};previous=(-1,-1)
    for item in values:
        if contract in PAIRED_CONTRACTS and isinstance(item,list) and len(item)==3:
            item={'source_line_id':item[0],'before':item[1],'section':item[2]}
        if not isinstance(item,dict) or set(item)-{'source_line_id','before','section','episode_heading','episode_break'}:
            raise ValueError('行内切分字段不符合协议。')
        line_id=item.get('source_line_id');index=lookup.get(line_id) if isinstance(line_id,str) else None
        anchor=item.get('before');section=item.get('section')
        if index is None or not start<=index<=end or not isinstance(anchor,str) or not anchor or '\n' in anchor or '\r' in anchor:
            raise ValueError('行内切分编号或原文锚点无效。')
        text=expected[index]['text'];offset=text.find(anchor)
        if offset<=0 or text.find(anchor,offset+1)>=0 or (index,offset)<=previous:
            raise ValueError('行内切分锚点不存在、不唯一或顺序错误。')
        if section not in ('story','analysis','context','alternate'):raise ValueError('行内切分类型无效。')
        heading=item.get('episode_heading','');episode_break=item.get('episode_break',False)
        if not isinstance(heading,str) or not isinstance(episode_break,bool):raise ValueError('行内集标题字段无效。')
        if heading and (section!='story' or '\n' in heading or '\r' in heading or not is_heading(heading)):
            raise ValueError('行内补充集标题格式无效。')
        if heading and is_heading(text[offset:].strip()):raise ValueError('原文已有集标题，不能重复添加。')
        if episode_break and (section!='story' or not (heading or is_heading(text[offset:].strip()))):
            raise ValueError('行内集边界缺少可识别的标题。')
        result.setdefault(index,[]).append((offset,section,heading,episode_break));previous=(index,offset)
    return result


def _alternate_line_ids(expected, start, end, section, splits):
    """Identify nonempty portions assigned to alternate, without judging content."""
    result=set()
    for index in range(start,end+1):
        text=expected[index]['text'];positions=[(0,section,'',False),*splits.get(index,[])]
        for part,(offset,kind,_,_) in enumerate(positions):
            stop=positions[part+1][0] if part+1<len(positions) else len(text)
            if kind=='alternate' and text[offset:stop].strip():result.add(expected[index]['id'])
    return result


def _episode_index(expected):
    current=None;result={}
    for row in expected:
        found=headings(row['text'])
        if found:current=number(found[0].group('number'),0)
        result[row['id']]=current
    return result


def _validate_alternate_refs(span, expected, start, end, splits, lookup, language, episode_index):
    """Validate model-issued identifiers and coverage, not translation meaning."""
    alternate=_alternate_line_ids(expected,start,end,span['section'],splits)
    refs=span.get('alternate_refs',[])
    if not isinstance(refs,list):raise ValueError('备用内容对应关系必须是数组。')
    seen=set()
    for ref in refs:
        if not isinstance(ref,list) or len(ref)!=3 or any(not isinstance(x,str) for x in ref):
            raise ValueError('备用内容对应关系必须是[原文行,保留行,类型]。')
        source,target,kind=ref
        if source not in alternate or source in seen or target not in lookup:
            raise ValueError('备用内容行缺失、重复或引用了不存在的原文行。')
        if episode_index.get(source) and episode_index.get(target) and episode_index[source]!=episode_index[target]:
            raise ValueError('备用内容对应行不属于同一集。')
        scene_ids=[SCENE_NUMBER.match(expected[lookup[sid]]['text']) for sid in (source,target)]
        if all(scene_ids) and tuple(map(int,scene_ids[0].groups()))!=tuple(map(int,scene_ids[1].groups())):
            raise ValueError('备用场标题对应的场次编号不一致：'+source+' → '+target)
        if kind=='header':
            a=headings(expected[lookup[source]]['text']);b=headings(expected[lookup[target]]['text'])
            if len(a)!=1 or len(b)!=1 or number(a[0].group('number'),0)!=number(b[0].group('number'),0):
                raise ValueError('重复集标题必须引用相同集号的保留标题。')
        elif kind not in ('zh','en') or kind==language:
            raise ValueError('备用对白语言必须与项目选择的对白语言不同。')
        seen.add(source)
    if seen!=alternate:raise ValueError('备用内容缺少逐行原文对应关系。')
    return refs


def _validate_dialogue_refs(span, start, end, lookup, episode_index):
    """Validate the model's declared dialogue IDs; never classify source text."""
    refs=span.get('dialogue_refs')
    if not isinstance(refs,list):raise ValueError('需要本范围的对白编号清单。')
    seen=set()
    for ref in refs:
        if not isinstance(ref,list) or len(ref) not in (5,7):
            raise ValueError('对白记录必须是[原文行,语言,说话人行,对应行,场次行]。')
        source,lang,speaker,pair,scene=ref[:5]
        if (lang=='pair')!=(len(ref)==7):raise ValueError('双语紧凑记录需要分别提供两侧人物和场次。')
        other_speaker,other_scene=ref[5:] if len(ref)==7 else (None,None)
        if not isinstance(source,str) or source not in lookup or not start<=lookup[source]<=end:
            raise ValueError('对白行不属于当前原文范围。')
        if lang not in ('zh','en','unknown','pair') or (source,lang) in seen:
            raise ValueError('对白语言无效或编号重复。')
        for target in (speaker,pair,scene,other_speaker,other_scene):
            if target is not None and (not isinstance(target,str) or target not in lookup):
                raise ValueError('对白归属或对应行编号不存在。')
            if target is not None and episode_index.get(source) and episode_index.get(target) and episode_index[source]!=episode_index[target]:
                raise ValueError('对白归属或对应行不属于同一集。')
        if lang=='unknown' and pair is not None:raise ValueError('语言未知的对白不能强行配对。')
        if lang=='pair' and pair is None:raise ValueError('双语对白对缺少英文对应行。')
        seen.add((source,lang))
    return refs


def _dialogue_reference_issue(spans, story_ids, alternate_ids, language, expected=None, lookup=None):
    """Cross-check declared pairs and source destinations, not their meaning."""
    rows={};alternates={};owners={}
    for index,span in enumerate(spans):
        for source,target,kind in span.get('alternate_refs',[]):alternates[source]=(target,kind)
        for ref in span.get('dialogue_refs',[]):
            source,lang,speaker,pair,scene=ref[:5]
            entries=((source,'zh',speaker,pair,scene),(pair,'en',ref[5],source,ref[6])) if lang=='pair' else ((source,lang,speaker,pair,scene),)
            for src,tag,person,other,location in entries:
                key=(src,tag)
                if key in rows:return index
                rows[key]=(person,other,location);owners[key]=index
    def same_reference(left,right,speaker=False):
        if left==right:return True
        if not left or not right or expected is None or lookup is None:return False
        # Full bilingual editions have distinct source IDs, including scene
        # headings and translated speaker labels. Trust only explicit model links.
        if alternates.get(left,(None,None))[0]==right or alternates.get(right,(None,None))[0]==left:
            return True
        a=expected[lookup[left]]['text'].strip();b=expected[lookup[right]]['text'].strip()
        if speaker:
            # Compare only identical explicit labels, not dialogue or inferred identities.
            match_a=re.match(r'^([^:：\r\n]{1,80})[:：]',a)
            match_b=re.match(r'^([^:：\r\n]{1,80})[:：]',b)
            return bool(match_a and match_b and match_a.group(1).strip()==match_b.group(1).strip())
        return False  # Equal location text can describe different scene occurrences.
    for (source,lang),(speaker,pair,scene) in rows.items():
        index=owners[(source,lang)]
        if pair is not None:
            other='en' if lang=='zh' else 'zh'
            if (pair,other) not in rows or rows[(pair,other)][1]!=source:return index
            if not same_reference(rows[(pair,other)][0],speaker,True):return index
            other_scene=rows[(pair,other)][2]
            # Scene references are nullable in the issued contract. A missing
            # optional side is not a contradictory scene assignment; never
            # infer/fill it. When both sides are supplied they must still agree.
            if scene is not None and other_scene is not None and not same_reference(other_scene,scene):return index
            if lang!=language:
                if source not in alternate_ids or alternates.get(source)!=(pair,lang):return index
            elif source not in story_ids:return index
        elif source not in story_ids or source in alternate_ids:
            # An unpaired spoken line is retained, even if it is not the
            # selected language. A mixed destination is ambiguous without a
            # paired source, so it cannot silently discard part of that line.
            return index
        if (lang==language or pair is None) and speaker is not None and speaker not in story_ids:return index
        if (lang==language or pair is None) and scene is not None and scene not in story_ids:
            if alternates.get(scene,(None,None))[0] not in story_ids:return index
    return None


def valid_prefix(source_text, spans, *, contract=CONTRACT, language=None):
    """Keep only the unambiguous contiguous prefix of a retained response."""
    expected=lines(source_text);lookup={row['id']:i for i,row in enumerate(expected)}
    cursor=0;accepted=[];episode_index=_episode_index(expected) if contract in PAIRED_CONTRACTS else {}
    if not isinstance(spans,list):return accepted,cursor
    for span in spans:
        fields={'source_end_id','section','episode_heading','line_splits','directory'}
        if contract in PAIRED_CONTRACTS:fields.add('alternate_refs')
        if contract==AUDITED_CONTRACT:fields.add('dialogue_refs')
        if not isinstance(span,dict) or set(span)-fields:break
        end=lookup.get(span.get('source_end_id'));section=span.get('section');heading=span.get('episode_heading','')
        if end is None or end<cursor or section not in ('story','analysis','context','alternate'):break
        directory=span.get('directory',False)
        if not isinstance(directory,bool) or (directory and section!='analysis'):break
        if not isinstance(heading,str) or (heading and (section!='story' or '\n' in heading or not is_heading(heading))):break
        if heading and is_heading(expected[cursor]['text'].strip()):break
        try:
            splits=_line_splits(span,expected,cursor,end,lookup,contract)
            if contract in PAIRED_CONTRACTS:_validate_alternate_refs(span,expected,cursor,end,splits,lookup,language,episode_index)
            if contract==AUDITED_CONTRACT:_validate_dialogue_refs(span,cursor,end,lookup,episode_index)
        except ValueError:break
        accepted.append(copy.deepcopy(span));cursor=end+1
    if contract in PAIRED_CONTRACTS and cursor==len(expected):
        story_ids=set();alternate_ids=set();offset=0
        for span in accepted:
            end=lookup[span['source_end_id']];splits=_line_splits(span,expected,offset,end,lookup,contract)
            for index in range(offset,end+1):
                text=expected[index]['text'];positions=[(0,span['section'],'',False),*splits.get(index,[])]
                for part,(start,kind,_,_) in enumerate(positions):
                    stop=positions[part+1][0] if part+1<len(positions) else len(text)
                    if kind=='story' and text[start:stop].strip():story_ids.add(expected[index]['id'])
                    if kind=='alternate' and text[start:stop].strip():alternate_ids.add(expected[index]['id'])
            offset=end+1
        offset=0
        for index,span in enumerate(accepted):
            if any(ref[1] not in story_ids for ref in span.get('alternate_refs',[])):
                return accepted[:index],offset
            offset=lookup[span['source_end_id']]+1
        if contract==AUDITED_CONTRACT:
            issue=_dialogue_reference_issue(accepted,story_ids,alternate_ids,language,expected,lookup)
            if issue is not None:
                offset=0 if issue==0 else lookup[accepted[issue-1]['source_end_id']]+1
                return accepted[:issue],offset
    return accepted,cursor


def retained_spans(raw):
    """Extract complete span objects only; never close a truncated object."""
    from .response_json import decode_response, _consistent_pairs
    try:
        obj,_=decode_response(raw)
        return obj.get('source_spans',[]) if isinstance(obj,dict) else []
    except (ValueError,TypeError):
        if not isinstance(raw,str):return []
        text=raw.strip().lstrip('\ufeff').lstrip()
        if text.startswith('```'):
            newline=text.find('\n');text=text[newline+1:] if newline>=0 else ''
        match=re.match(r'^\s*\{\s*"source_spans"\s*:\s*\[',text)
        if not match:return []
        decoder=json.JSONDecoder(object_pairs_hook=_consistent_pairs);pos=match.end();rows=[]
        while True:
            while pos<len(text) and text[pos].isspace():pos+=1
            try:row,end=decoder.raw_decode(text,pos)
            except ValueError:break
            if not isinstance(row,dict):break
            rows.append(row);pos=end
            while pos<len(text) and text[pos].isspace():pos+=1
            if pos<len(text) and text[pos]==']':return []
            if pos>=len(text) or text[pos]!=',':break
            pos+=1
        return rows


def _complete_numbered_scene_boundaries(body, original_rows):
    """Repair only a single missing episode bracketed by explicit neighbours.

    The first scene must be uniquely numbered N-1 between episode N-1 and
    N+1. This is a numbering projection; all original source text is retained.
    """
    found=headings(body);insertions=[]
    ids=[number(m.group('number'),0) for m in found]
    for left,right in zip(range(len(found)-1),range(1,len(found))):
        before,after=ids[left],ids[right]
        if after!=before+2 or ids.count(before)!=1 or ids.count(after)!=1:continue
        missing=before+1
        pattern=re.compile(r'(?m)^[^\S\r\n]*'+str(missing)+r'[^\S\r\n]*[-—－][^\S\r\n]*1[^\S\r\n]+[^\r\n：:]{1,160}$')
        matches=list(pattern.finditer(body,found[left].end(),found[right].start()))
        if len(matches)!=1:continue
        match=matches[0];line=match.group().strip()
        origins=[row['id'] for row in original_rows if row['text'].strip()==line]
        if len(origins)!=1:continue
        insertions.append((match.start(),missing,origins[0]))
    for offset,episode,_ in reversed(insertions):body=body[:offset]+'第'+str(episode)+'集\n'+body[offset:]
    return body,[{'episode_id':f'EP{episode:03}','source_line_id':source_id} for _,episode,source_id in insertions]


def assemble(source_text, supplied_lines, result, *, allow_incomplete=False, infer_numbered_scenes=False, contract=CONTRACT, language=None, bilingual_policy=None, keep_unpaired=False):
    """Only verify ranges and copy source. The model classifies source sections."""
    expected=lines(source_text)
    if supplied_lines!=expected:
        raise ValueError('请求原文行与冻结原稿不一致。')
    spans=result.get('source_spans') if isinstance(result,dict) else None
    if not isinstance(spans,list) or not spans:
        raise ValueError('缺少原文范围列表。')
    lookup={row['id']:i for i,row in enumerate(expected)}
    header_ids={}
    for row in expected:
        found=headings(row['text'])
        if found:header_ids[row['id']]=number(found[0].group('number'),0)
    header_counts=Counter(header_ids.values())
    cursor=0;story=[];pieces=[];materials=[];proof=[];story_line_ids=set();references=[]
    def append_story(text, sid):
        story.append(text);pieces.append((sid,text))
    episode_index=_episode_index(expected) if contract in PAIRED_CONTRACTS else {}
    paired_ids=set()
    if keep_unpaired:
        for span in spans:
            if not isinstance(span,dict):
                continue
            for ref in span.get('dialogue_refs',[]) or []:
                if isinstance(ref,list) and len(ref) in (5,7) and isinstance(ref[0],str) and isinstance(ref[3],str):
                    paired_ids.add(ref[0])
                    paired_ids.add(ref[3])
        body_start=next((i for i,row in enumerate(expected) if row['text'].strip() in ('【正式剧情】','[正式剧情]','正式剧情')),0)
    for span in spans:
        fields={'source_end_id','section','episode_heading','line_splits','directory'}
        if contract in PAIRED_CONTRACTS:fields.add('alternate_refs')
        if contract==AUDITED_CONTRACT:fields.add('dialogue_refs')
        if not isinstance(span,dict) or set(span)-fields:
            raise ValueError('原文范围字段不符合协议。')
        end=lookup.get(span.get('source_end_id'))
        if end is None or end<cursor:
            raise ValueError('原文结束编号无效或顺序重复。')
        section=span.get('section')
        if section not in ('story','analysis','context','alternate'):
            raise ValueError('原文范围类型无效。')
        directory=span.get('directory',False)
        if not isinstance(directory,bool) or (directory and section!='analysis'):
            raise ValueError('目录标记仅适用于资料范围。')
        selected=expected[cursor:end+1];splits=_line_splits(span,expected,cursor,end,lookup,contract)
        if contract in PAIRED_CONTRACTS:
            references.extend(_validate_alternate_refs(span,expected,cursor,end,splits,lookup,language,episode_index))
        if contract==AUDITED_CONTRACT:_validate_dialogue_refs(span,cursor,end,lookup,episode_index)
        heading=span.get('episode_heading','')
        if not isinstance(heading,str) or (heading and (section!='story' or '\n' in heading or not is_heading(heading))):
            raise ValueError('补充集标题格式无效。')
        if heading:
            if is_heading(selected[0]['text'].strip()):
                raise ValueError('原文已有集标题，不能重复添加。')
            append_story(heading+'\n',selected[0]['id'])
        restored=[]
        for index in range(cursor,end+1):
            row=expected[index];text=row['text'];events=splits.get(index,[])
            positions=[(0,section,'',False),*events]
            for part,(offset,kind,part_heading,episode_break) in enumerate(positions):
                stop=positions[part+1][0] if part+1<len(positions) else len(text)
                piece=text[offset:stop]
                if part_heading or episode_break:
                    if story and not story[-1].endswith(('\n','\r')):append_story('\n',row['id'])
                    if part_heading:append_story(part_heading+'\n',row['id'])
                episode_number=header_ids.get(row['id']) if offset==0 else None
                if kind=='story':
                    append_story(piece,row['id'])
                    if piece.strip():story_line_ids.add(row['id'])
                elif kind=='alternate':
                    if keep_unpaired and row['id'] not in paired_ids:
                        reference=next((ref for ref in references if ref[0]==row['id']),None)
                        original_heading=SCENE_NUMBER.match(text)
                        linked_heading=SCENE_NUMBER.match(expected[lookup[reference[1]]]['text']) if reference else None
                        if not (reference and (reference[2]=='header' or
                                (original_heading and linked_heading and original_heading.groups()==linked_heading.groups()))):
                            append_story(piece,row['id'])
                elif keep_unpaired and index>=body_start and not (directory and episode_number is not None and header_counts[episode_number]>1):
                    append_story(piece,row['id'])
                elif not directory and episode_number is not None and header_counts[episode_number]==1:
                    append_story(piece,row['id']);restored.append(row['id'])
                elif kind=='context':
                    append_story('▲原稿时空信息（不是叠加字幕）：'+piece,row['id'])
                    if part+1<len(positions) and not piece.endswith(('\n','\r')):append_story('\n',row['id'])
                else:materials.append(piece)
        projection={'source_start_id':selected[0]['id'],'source_end_id':selected[-1]['id'],'section':section,'episode_heading':heading}
        if directory:projection['directory']=True
        if span.get('line_splits'):projection['line_splits']=copy.deepcopy(span['line_splits'])
        if span.get('alternate_refs'):projection['alternate_refs']=copy.deepcopy(span['alternate_refs'])
        if contract==AUDITED_CONTRACT:projection['dialogue_refs']=copy.deepcopy(span['dialogue_refs'])
        if restored:projection['restored_episode_heading_ids']=restored
        proof.append(projection)
        cursor=end+1
    if cursor!=len(expected) and not allow_incomplete:raise ValueError('原文范围未覆盖最后一行。')
    if contract in PAIRED_CONTRACTS and cursor==len(expected):
        for source,target,kind in references:
            if target not in story_line_ids:raise ValueError('备用内容对应的保留原文行未进入制作稿：'+target)
    if contract==AUDITED_CONTRACT and cursor==len(expected):
        accepted,covered=valid_prefix(source_text,spans,contract=contract,language=language)
        if accepted!=spans or covered!=len(expected):raise ValueError('模型声明的对白对应与制作稿引用不一致。')
    body=''.join(story);inferred=[];merged=[]
    if bilingual_policy and cursor==len(expected):
        from .bilingual_assembly import POLICY, merge
        if bilingual_policy!=POLICY:raise ValueError('不支持的双语组装版本。')
        body,merged,pieces=merge(expected,pieces,references,return_pieces=True)
    if infer_numbered_scenes and cursor==len(expected):body,inferred=_complete_numbered_scene_boundaries(body,expected)
    # Preserve actual assembled order, including version-only lines moved by
    # explicit bilingual anchors. This is provenance, not language inference.
    lineage=[];position=0
    for sid,piece in pieces:
        if not piece:continue
        start=body.find(piece,position)
        if start<0:raise ValueError('制作稿原文来源片段无法定位。')
        lineage.append({'source_line_id':sid,'start':start,'end':start+len(piece)})
        position=start+len(piece)
    return {'production_text':body,'analysis_materials':''.join(materials),
            'non_story_only':not bool(body.strip()),'source_span_projection':copy.deepcopy(proof),'inferred_episode_headers':inferred,
            'source_cursor':cursor,'source_complete':cursor==len(expected),'production_lineage':lineage,
            **({'bilingual_merge':{'policy':bilingual_policy,'placements':merged}} if bilingual_policy else {})}


def _unpaired_index(prefix, units):
    lookup={row['id']:row for row in units};episodes=_episode_index(units);by_episode={}
    for span in prefix:
        for ref in span.get('dialogue_refs',[]):
            if len(ref)==5 and ref[1] in ('zh','en') and ref[3] is None and episodes.get(ref[0]) is not None and ref[0] in lookup:
                by_episode.setdefault(episodes[ref[0]],[]).append({'source_line_id':ref[0],'language':ref[1],
                    'speaker_line_id':ref[2],'scene_line_id':ref[4],'text':lookup[ref[0]]['text']})
    return episodes,by_episode


def continuation_references(prefix, batch, units=None, prepared=None):
    """Only carry earlier references whose counterpart enters this batch."""
    ids={row['id'] for row in batch};dialogue=[];alternates=[]
    for span in prefix:
        for ref in span.get('dialogue_refs',[]):
            if len(ref) in (5,7) and ref[3] in ids:dialogue.append(copy.deepcopy(ref))
        for ref in span.get('alternate_refs',[]):
            if len(ref)==3 and ref[1] in ids:alternates.append(copy.deepcopy(ref))
    result={}
    if dialogue:result['prior_dialogue_refs']=dialogue
    if alternates:result['prior_alternate_refs']=alternates
    if units and prefix:
        episodes,by_episode=prepared or _unpaired_index(prefix,units)
        relevant={episodes.get(row['id']) for row in batch}-{None}
        unresolved=[row for episode in sorted(relevant) for row in by_episode.get(episode,[])]
        if unresolved:result['prior_unpaired_dialogue']=unresolved
    return result


def source_episode_boundaries(batch):
    """Expose physical heading positions, never infer translation equivalence."""
    return [row['id'] for row in batch if is_heading(row['text'])]


def pack(units, cursor, system, filename, capacity, contract=CONTRACT, prefix=None, schema_factory=None):
    """Use the configured input budget; prefer an episode boundary if split is required."""
    from .input_budget import input_budget,input_cost,prefix_end
    prior=units[max(0,cursor-8):cursor]
    prepared=_unpaired_index(prefix,units) if contract==AUDITED_CONTRACT and prefix else None
    def cost(end):
        payload={'task':'arrange','source_contract':contract,'source_lines':units[cursor:end],
                 'source_filename':filename,'prior_context':prior}
        payload['source_episode_boundaries']=source_episode_boundaries(units[cursor:end])
        if contract==AUDITED_CONTRACT:payload.update(continuation_references(prefix or [],units[cursor:end],units,prepared))
        request={'system':system,'payload':payload}
        if schema_factory is not None:request['response_format']=schema_factory(payload)
        return input_cost(request,capacity)
    budget=input_budget(capacity)
    lo=prefix_end(cursor,len(units),lambda end:cost(end)<=budget)
    if lo==cursor:raise ValueError('单行原稿与固定指令超过输入容量，未发送。')
    if lo<len(units):
        boundary=next((i for i in range(lo,cursor,-1) if is_heading(units[i]['text'])),None)
        if boundary is not None:lo=boundary
    return units[cursor:lo],prior
