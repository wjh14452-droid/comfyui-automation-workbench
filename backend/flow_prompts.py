"""Expansion only. Neither path replans the wardrobe, cast or shot structure."""
import copy
from time import time as now
from . import assets as asset_library
from . import visual_style


def request(p, kind, episode_id, asset_ids, segment_ids, prepared_episode):
    if kind=='video_prompts':
        from .storyboard_expansion import request
        return request(p,episode_id,segment_ids,native_request=prepared_episode)
    if kind=='asset_prompts':return asset_library.request(p,asset_ids)


def parse(j, obj, allow_partial_prompts):
    if j['kind']=='video_prompts':
        from .storyboard_expansion import parse, separate_notes
        request=j.get('request') or {}
        result=parse(obj,j['episode_id'],j['segment_ids'],j['input_snapshot'],
                     response_contract=request.get('response_contract'),request=request)
        if not result['segments']:
            issues=copy.deepcopy(result['issues']) or [{'code':'EMPTY_EXPANSION'}]
            j['expansion_coverage']={'requested_segment_ids':list(j['segment_ids']),
                'returned_segment_ids':[],'applied_segment_ids':[],'stale_segment_ids':[],
                'missing_segment_ids':list(result['missing_segment_ids']),'issues':issues}
            separate_notes(j['expansion_coverage'])
            raise ValueError('本次响应没有可保存的视频提示词段。')
        return result
    if j['kind']=='asset_prompts':
        prompts=obj.get('prompts')
        if not isinstance(prompts,list) or not prompts:raise ValueError('响应需要非空prompts数组。')
        # Older receipts may include suggestions. New responses may omit the
        # redundant empty field; normalize only the missing case.
        for row in prompts:
            if isinstance(row,dict):row.setdefault('design_suggestions',[])
        selected=set(j['asset_ids']);seen=set()
        if allow_partial_prompts:
            groups={};issues=[]
            for row in prompts:
                aid=row.get('asset_id') if isinstance(row,dict) else None
                if not isinstance(aid,str) or aid not in selected:
                    issues.append({'code':'UNREQUESTED_OR_INVALID_ID','asset_id':aid});continue
                groups.setdefault(aid,[]).append(row)
            recovered=[]
            for aid,rows in groups.items():
                row=rows[0]
                def prompt_content(value):
                    return {k:v for k,v in value.items() if k!='casting_gender'}
                if any(prompt_content(other)!=prompt_content(row) for other in rows[1:]):
                    issues.append({'code':'CONFLICTING_DUPLICATE','asset_id':aid});continue
                if (not isinstance(row.get('image_prompt'),str) or not row['image_prompt'].strip()
                    or not isinstance(row.get('design_suggestions'),list)
                    or any(not isinstance(x,str) for x in row['design_suggestions'])):
                    issues.append({'code':'INVALID_PROMPT','asset_id':aid});continue
                if len(rows)>1:issues.append({'code':'IDENTICAL_DUPLICATE','asset_id':aid})
                recovered.append(copy.deepcopy(row));seen.add(aid)
            if not recovered:raise ValueError('没有可无歧义保存的资产提示词。')
            return {'prompts':recovered,'prompt_coverage':{'requested_asset_ids':sorted(selected),
                'recovered_asset_ids':sorted(seen),'missing_asset_ids':sorted(selected-seen),
                'complete':seen==selected,'issues':issues}}
        for row in prompts:
            if not isinstance(row,dict) or not isinstance(row.get('asset_id'),str):raise ValueError('提示词记录缺少asset_id。')
            aid=row['asset_id']
            if aid not in selected or aid in seen:raise ValueError('响应包含额外或重复资产ID：'+aid)
            seen.add(aid)
            if not isinstance(row.get('image_prompt'),str) or not row['image_prompt'].strip():raise ValueError('image_prompt不能为空。')
            if not isinstance(row.get('design_suggestions'),list) or any(not isinstance(x,str) for x in row['design_suggestions']):
                raise ValueError('design_suggestions必须是字符串数组。')
        if seen!=selected:
            if not allow_partial_prompts:raise ValueError('响应缺少选中资产ID：'+','.join(sorted(selected-seen)))
            return {'prompts':copy.deepcopy(prompts),'prompt_coverage':{
                'requested_asset_ids':sorted(selected),'recovered_asset_ids':sorted(seen),
                'missing_asset_ids':sorted(selected-seen),'complete':False}}
        return {'prompts':copy.deepcopy(prompts)}


def keep_unchanged_targets(parsed, issued, targets):
    if issued == targets:
        return parsed
    eligible = set(targets)
    prompts = [row for row in parsed['prompts'] if row['asset_id'] in eligible]
    if not prompts:
        raise ValueError('原回执没有可应用于未修改目标的图片提示词。')
    recovered = {row['asset_id'] for row in prompts}
    coverage = {**(parsed.get('prompt_coverage') or {}), 'requested_asset_ids': sorted(issued),
                'recovered_asset_ids': sorted(recovered), 'missing_asset_ids': sorted(eligible-recovered),
                'preserved_asset_ids': sorted(set(issued)-eligible), 'complete': False}
    return {**parsed, 'prompts': prompts, 'prompt_coverage': coverage}


def publish(engine, p, j, result):
    if j['kind']=='video_prompts':
        from .storyboard_expansion import apply, separate_notes
        applied=apply(p,j,result)
        returned=list(result['segments']);stale=[sid for sid in returned if sid not in applied]
        j['expansion_coverage']={'requested_segment_ids':list(j['segment_ids']),'returned_segment_ids':returned,'applied_segment_ids':applied,'missing_segment_ids':list(result['missing_segment_ids']),'stale_segment_ids':stale,'issues':copy.deepcopy(result['issues'])}
        separate_notes(j['expansion_coverage'])
        if result.get('technical_corrections'):
            j['expansion_coverage']['technical_corrections']=copy.deepcopy(result['technical_corrections'])
    elif j['kind']=='asset_prompts':
        snapshot=j['input_snapshot']
        fingerprints = asset_library.FingerprintContext(snapshot)
        by_id = fingerprints.by_id
        from .asset_identity import character_labels, casting_choices
        labels=character_labels(snapshot,fingerprints)
        choices=casting_choices(result['prompts'],by_id,labels)
        for row in result['prompts']:
            aid=row['asset_id'];asset=by_id[aid];parent=by_id.get(asset.get('parent_asset_id'))
            prompt=row['image_prompt']
            p.setdefault('asset_prompts',{})[aid]={'text':prompt,'design_suggestions':copy.deepcopy(row['design_suggestions']),
                'origin':'api','job_id':j['id'],'input_sha256':fingerprints.fingerprint(aid),'updated_at':now(),
                'style_snapshot':visual_style.snapshot(snapshot),
                'assembled_prompt':visual_style.image_prompt(snapshot,prompt,asset_library.render_rules(asset,parent,project=snapshot),
                    asset_library.definition(asset).get('setting_context'),asset=asset)}
            if aid in choices:
                p['asset_prompts'][aid]['api_casting_gender']=choices[aid]
