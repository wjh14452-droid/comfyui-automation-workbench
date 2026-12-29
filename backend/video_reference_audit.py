"""Advisory comparison of original shot references and effective video images."""
def audit(segment, bindings, references, text_people, assets=None, mapping=None, projection_error=None, input_count=None):
    assets=assets or {}; mapping=mapping or {}
    selected={r.get('asset_id') for r in references if isinstance(r,dict)}
    picture_numbers={r.get('asset_id'):i for i,r in enumerate(references,1) if isinstance(r,dict)}
    text={(p.get('person_ref'),p.get('look_ref')) for p in text_people}
    items=[]
    def name(ref):
        row=assets.get(ref) or {}
        return row.get('name') or row.get('display_name') or ref
    def add(shot_id,kind,source,resolved,status,message,source_name=None):
        items.append({'shot_id':shot_id,'type':kind,'source_ref':source,'resolved_ref':resolved,'status':status,
                      'message':message,'source_name':source_name or name(source),'resolved_name':name(resolved),
                      'picture_number':picture_numbers.get(resolved) if status=='图片' else None})
    for index,shot in enumerate(segment.get('shots') or []):
        if not isinstance(shot,dict): continue
        sid=shot.get('shot_id') or str(index+1)
        for person in shot.get('visible_characters') or []:
            ref=person.get('binding_ref') if isinstance(person,dict) else None
            binding=bindings.get(ref)
            if not binding: add(sid,'person',ref,None,'unknown','人物绑定无法追溯'); continue
            look=binding.get('look_ref'); identity=(binding.get('person_ref'),look)
            if identity in text: status,message='文字替代','该人物使用已确认的文字描述'
            elif not look: status,message='未解决','人物没有可用图片造型或已确认的文字替代'
            elif look in selected: status,message='图片','该绑定的造型图片已解析；多人可共用同一图片'
            else: status,message='未解决','该绑定的造型不在最终已解析图片中'
            add(sid,'person',ref,look,status,message,binding.get('name') or binding.get('person_ref'))
        scene=shot.get('scene_ref')
        if not scene: add(sid,'scene',None,None,'未解决','原分镜缺少场景引用，请核对')
        if scene:
            if not shot.get('scene_image_required') and scene in selected: add(sid,'scene',scene,scene,'图片','场景图已随本段发送；此镜头原标记为不需要场景图')
            elif not shot.get('scene_image_required'): add(sid,'scene',scene,None,'未解决','此镜头标记为不需要场景图，且本段未发送该场景图，请核对')
            else: add(sid,'scene',scene,scene,'图片' if scene in selected else '未解决','场景图已解析' if scene in selected else '场景图未在最终已解析图片中')
        for ref in shot.get('prop_refs',[]) or []:
            if ref in mapping.get('text_only_prop_refs',[]):
                add(sid,'prop',ref,ref,'文字替代','为满足图数上限使用锁定描述，道具及动作仍保留')
            else:
                add(sid,'prop',ref,ref,'图片' if ref in selected else '未解决','道具图已解析' if ref in selected else '道具图未在最终已解析图片中')
    candidates=mapping.get('candidate_image_union')
    if projection_error: explanation='本段暂无最终参考图清单。'+projection_error
    elif mapping.get('selection')=='budget_props_then_support': explanation='超限先将可准确描述的道具改为文字，再处理能安全使用文字的重要配角。'
    elif mapping.get('selection')=='required_shot_images_first': explanation='优先保留分镜必需的人物造型、场景和道具，其余可替代的人物使用文字'
    elif mapping.get('selection')=='protected_then_current_speaker_then_source_order': explanation='原始图片超过上限，按受保护人物、当前说话者和来源顺序选择，其余人物以文字替代'
    elif mapping.get('selection')=='protected_then_current_speaker_then_continuity_then_source_order': explanation='原始图片超过上限，先保留必要参考图和说话人，再优先保留反复出镜人物的图片，其余按来源顺序选择'
    elif input_count is not None and input_count>6: explanation='图片超过上限，但没有可用的投影映射，请核对'
    else: explanation='按分镜引用核对实际已解析图片'
    return {'items':items,'status':'available','candidate_count':len(candidates) if isinstance(candidates,list) else input_count,
            'selected_count':len(selected),'image_limit':mapping.get('image_limit',6),
            'selection':mapping.get('selection'),
            'message':explanation}


def safe_audit(*args, **kwargs):
    """Keep advisory display failures separate from generation validation."""
    try:
        return audit(*args, **kwargs)
    except (TypeError, AttributeError, KeyError, IndexError):
        return {'items': [], 'status': 'unknown', 'message': '参考图对照数据格式无法识别，请核对原始分镜和参考图'}
