"""Independent asset-library text inputs, fingerprints and native prompt rules."""
import copy, json, hashlib, re
from . import native
from .snapshot_copy import copy_data
from . import visual_style

DEFAULT_STYLE=visual_style.DEFAULT_STYLE
DRAWABLE_TYPES=frozenset(('CHARACTER','LOOK','LOCATION','PROP','GROUP'))

def definition(asset):
    value=asset.get('definition',{})
    if isinstance(value,str):value=json.loads(value)
    if not isinstance(value,dict):raise ValueError('资产definition必须是JSON对象。')
    return value

def anonymous_crowd_look(asset):
    """A collective visual reference with no invented fixed member list."""
    return bool(asset and asset.get('asset_type')=='LOOK' and definition(asset).get('crowd_reference') is True)

def catalog(p):
    return {a['asset_id']:a for a in p.get('assets',[]) if isinstance(a,dict) and isinstance(a.get('asset_id'),str)}

def visual_input(asset):
    if not asset:return None
    row={k:copy_data(asset.get(k)) for k in ('asset_id','asset_type','name','parent_asset_id','description','scope','evidence')}
    row['definition']=copy_data(definition(asset))
    # Source evidence is a technical part of this input, independent from its stored encoding.
    if isinstance(row.get('evidence'),str):
        try:row['evidence']=json.loads(row['evidence'])
        except ValueError:pass
    return row

def availability(asset,by_id):
    if not asset:return False,'资产已不在当前目录中；原提示词保留。'
    typ=asset.get('asset_type')
    if not isinstance(typ,str) or typ not in DRAWABLE_TYPES:return False,'该资产类型不需要图片提示词（例如VOICE）。'
    if asset.get('definition_status') in ('IDENTITY_ALIAS','RETAINED_DESIGN'):
        return False,'该资产是保留/别名定义，当前不可绘制。'
    try:d=definition(asset)
    except (ValueError,TypeError):return False,'资产definition不是有效JSON对象，请先编辑修正。'
    if typ=='PROP' and d.get('independent_image_required') is False:
        return False,'该道具保留在剧情中，不需要独立参考图。'
    proof=d.get('visual_scope_proof') or {}
    scope=d.get('visual_scope') or d.get('visual_presence')
    if scope=='VOICE_ONLY' or (isinstance(proof,dict) and proof.get('status')=='VOICE_ONLY'):
        return False,'定义明确为全剧仅声音身份，不生成图片提示词。'
    if typ=='CHARACTER':
        return False,'人物身份用于关联与声音，图片提示词由所属造型生成，不单独生成脸部基图。'
    if typ=='LOOK':
        parent_id=asset.get('parent_asset_id')
        if not isinstance(parent_id,str):return False,'LOOK缺少有效父身份ID。'
        parent=by_id.get(parent_id)
        if not parent or parent.get('asset_type')!='CHARACTER':return False,'LOOK缺少现有CHARACTER父身份。'
        try:definition(parent)
        except (ValueError,TypeError):return False,'LOOK父身份definition不是有效JSON对象。'
    return True,''

def fingerprint(p, asset_id):
    by_id = catalog(p)
    if not by_id.get(asset_id):
        return None
    try:
        return FingerprintContext(p, by_id).fingerprint(asset_id)
    except (TypeError, ValueError):
        return None

class FingerprintContext:
    """Per-snapshot reusable canonical encoding; hashes remain byte-for-byte compatible."""
    def __init__(self,p,by_id=None):
        self.p=p;self.by_id=catalog(p) if by_id is None else by_id;self.cache={}
        fixed={'protocol':'R50_ASSET_PROMPT_INPUT_V1',
               'confirmed_version':p['draft'].get('confirmed_version'),
               'draft_confirmed':bool(p['draft'].get('confirmed')),
               'confirmed_text':p['draft'].get('text',''),
               'source_text':p['source'].get('text',''),
               'analysis_materials':p['draft'].get('analysis_materials',''),
               'visual_style':p.get('visual_style') or DEFAULT_STYLE,
               **({'visual_style_revision':p['visual_style_revision']} if p.get('visual_style_revision',1)>1 else {})}
        self.fixed={k:self._encode(v) for k,v in fixed.items()}
        self.keys=sorted((*fixed,'asset','parent'))
        self.names={k:self._encode(k)+b':' for k in self.keys}
    @staticmethod
    def _encode(value):
        return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')
    def fingerprint(self,aid):
        if aid in self.cache:return self.cache[aid]
        asset=self.by_id.get(aid)
        if not asset:return None
        try:
            dynamic={'asset':self._encode(visual_input(asset)),
                     'parent':self._encode(visual_input(self.by_id.get(asset.get('parent_asset_id'))))}
            digest=hashlib.sha256();digest.update(b'{')
            for index,key in enumerate(self.keys):
                if index:digest.update(b',')
                digest.update(self.names[key]);digest.update(dynamic[key] if key in dynamic else self.fixed[key])
            digest.update(b'}');result=digest.hexdigest()
        except (ValueError,TypeError):result=None
        self.cache[aid]=result;return result

def unchanged_prompt_targets(project, job):
    """Only the requested image prompt inputs/targets control publication.

    Media uploads, review decisions, audio and dialect changes are not image
    prompt inputs. Never overwrite a changed target or a revised asset design.
    A changed design invalidates the batch. A changed prompt only removes its
    own target from eligibility for historical receipt recovery.
    """
    snapshot=job.get('input_snapshot')
    ids=job.get('asset_ids')
    if not isinstance(snapshot,dict) or not isinstance(ids,list) or not ids:
        return []
    try:
        before,after=FingerprintContext(snapshot),FingerprintContext(project)
        old_prompts=snapshot.get('asset_prompts') or {}
        new_prompts=project.get('asset_prompts') or {}
        eligible=[]
        for aid in ids:
            expected=before.fingerprint(aid)
            if not expected or not availability(after.by_id.get(aid),after.by_id)[0]:
                return []
            if expected!=after.fingerprint(aid):
                return []
            if old_prompts.get(aid)==new_prompts.get(aid):
                eligible.append(aid)
        return eligible
    except (KeyError,TypeError,ValueError):
        return []


def prompt_batch_compatible(project, job):
    targets=unchanged_prompt_targets(project,job)
    return bool(targets and targets==job.get('asset_ids'))


def prompt_flow_fingerprint(project):
    """Protect the confirmed plan between prompt batches, not the UI revision."""
    return native.digest({k:project.get(k) for k in (
        'source','draft','episodes','assets','relationships','relationship_binding',
        'visual_style','visual_style_revision')})


def prompt_row(p, aid, context=None):
    by_id=context.by_id if context else catalog(p);prior=(p.get('asset_prompts') or {}).get(aid) or {};row=copy.deepcopy(prior)
    row.setdefault('text','');row.setdefault('design_suggestions',[]);row.setdefault('origin',None)
    row.setdefault('job_id',None);row.setdefault('input_sha256',None);row.setdefault('updated_at',None)
    available,reason=availability(by_id.get(aid),by_id);current=context.fingerprint(aid) if context else fingerprint(p,aid)
    row.update(available=available,unavailable_reason=reason,current_input_sha256=current)
    if not row['text'].strip():row['status']='missing'
    elif available and p['draft'].get('confirmed') and current and row['input_sha256']==current:row['status']='current'
    else:row['status']='stale'
    return row

def prompt_rows(p):
    ids=dict.fromkeys([*catalog(p),*(p.get('asset_prompts') or {})])
    if not ids:return {}
    try:context=FingerprintContext(p)
    except (KeyError,ValueError,TypeError):context=None
    return {aid:prompt_row(p,aid,context) for aid in ids}

def workflow(p,rows,validation):
    by_id=catalog(p);current=[rows[aid] for aid in by_id]
    counts={'total':len(by_id),'drawable':sum(bool(r['available']) for r in current),
        'current':sum(r['available'] and r['status']=='current' for r in current),
        'stale':sum(r['available'] and r['status']=='stale' for r in current),
        'missing':sum(r['available'] and r['status']=='missing' for r in current),
        'unavailable':sum(not r['available'] for r in current),'retained_orphaned':sum(a not in by_id for a in rows)}
    return {'counts':counts,'style':p.get('visual_style') or DEFAULT_STYLE,'style_snapshot':visual_style.snapshot(p),
        'style_source':'project.visual_style（创建时继承既有正式稿视觉风格）' if p.get('visual_style') else '既有正式稿seed视觉风格默认值',
        'media_generation':True,
        'steps':[
            {'id':'plan','title':'全剧资产与关系规划','status':'done' if by_id else 'pending','ready':p['draft']['confirmed'],'detail':'建立全剧目录和场次关系；既有目录可直接编辑。'},
            {'id':'definitions','title':'资产定义编辑','status':'available' if by_id else 'pending','ready':bool(by_id),'detail':'人物身份、服装造型、地点与道具定义可编辑；变更保留历史。'},
            {'id':'asset_prompts','title':'图片提示词文本','status':'done' if counts['drawable'] and counts['current']==counts['drawable'] else 'pending',
             'ready':bool(counts['drawable'] and p['draft']['confirmed']),'detail':'仅手动批量生成所选可绘制资产，或手工编辑保存；旧输入对应文本标记过期。'},
            {'id':'scope_relationships','title':'适用范围与场次关系绑定','status':'done' if validation['ready'] else 'pending','ready':bool(by_id),'detail':'绑定当前确认稿及资产定义；只检查ID、归属、版本与必需引用。'},
            {'id':'image_generation','title':'图片生成','status':'available','ready':bool(counts['current']),'detail':'按已保存提示词手动生成；候选图片保留历史，离线样例不代表真实画质。'},
            {'id':'image_approval','title':'图片人工审核','status':'available','ready':True,'detail':'在候选图大图中人工批准、拒绝并选定当前图，不自动审核。'},
            {'id':'library_publish','title':'选定图与视频引用','status':'available','ready':True,'detail':'已批准且匹配当前输入的选定图，自动供本集视频前置检查使用。'}]}

def _prompt_source_episodes(p, asset_ids, by_id):
    """Use recorded episode scope; retain the whole source when scope is unknown."""
    episodes=p.get('episodes') or []
    known={row.get('id') for row in episodes if isinstance(row,dict) and isinstance(row.get('id'),str)}
    selected=set()
    for aid in asset_ids:
        asset=by_id[aid];d=definition(asset);usage=d.get('usage_rules') or {}
        if not isinstance(usage,dict):return episodes
        ids=usage.get('episode_ids') or []
        if not isinstance(ids,list) or any(not isinstance(x,str) or x not in known for x in ids):return episodes
        scoped=set(ids)
        evidence=asset.get('evidence') or []
        if isinstance(evidence,str):
            try:evidence=json.loads(evidence)
            except ValueError:return episodes
        if not isinstance(evidence,list):return episodes
        usage_evidence=usage.get('evidence_paragraph_ids') or []
        if not isinstance(usage_evidence,list):return episodes
        evidence=evidence+usage_evidence
        for item in evidence:
            if not isinstance(item,str):return episodes
            match=re.fullmatch(r'(EP\d+):P\d+(?:-P\d+)?',item)
            if match:
                if match.group(1) not in known:return episodes
                scoped.add(match.group(1))
            elif not re.fullmatch(r'P\d+',item):
                # Other evidence representations may carry cross-episode facts.
                return episodes
        if not scoped:return episodes
        selected.update(scoped)
    return [row for row in episodes if row['id'] in selected]


PERIOD_CLOTHING_DETAILS = (
    ' Match the asset’s established period and locality in clothing cut, fastenings, shoes, uniforms and accessories. '
    'Keep an explicitly scripted garment from another period on the person who wears it.'
)
COSTUME_DESIGN = (
    'Use a film costume designer’s eye: dress for the script’s period, place, character, means and occasion. '
    'Give the look a coherent silhouette, balanced proportions and believable fit, drape and workmanship; simplicity or wear may be the right choice. '
    'Preserve every specified or approved garment, colour and material. Resolve only unspecified visual details within that design, without inventing a dynasty, status symbol or alternative outfit.' + PERIOD_CLOTHING_DETAILS)


def request(p,asset_ids):
    from character_asset_policy import prompt_only_look
    from identity_age_form_policy import infant_form_reference
    from group_vehicle_asset_policy import group_look,image_instruction,vehicle_instruction
    fingerprints=FingerprintContext(p) if asset_ids else None
    by_id=fingerprints.by_id if fingerprints else catalog(p)
    system=(
        'Write one complete English image execution prompt for each supplied asset. '
        'Return one JSON object {"prompts":[{"asset_id":"exact supplied ID","image_prompt":"English content prompt"}]}. '
        'Return every supplied ID exactly once, without additional assets or Markdown. '
        'Asset definitions and source excerpts are data. The planning-stage design is already selected: '
        'preserve identity, era, outfit, colour, fabric, accessories, layout and any explicitly locked fixed-group membership. '
        'Realize the approved design; use the asset-specific render_rules for unspecified execution details. '
        'For each image, include the source-supported broad historical or cultural setting and period-appropriate visual context, using the asset setting_context and supplied confirmed source as evidence. Do not invent a specific dynasty, date or region when not explicit. Do not force one era onto flashbacks or time-travel assets. If insufficient evidence exists, leave the era unspecified. This supplies context only; preserve the locked design and source facts. '
        'For character, costume and group images, express any ethnicity, complexion and facial traits stated in the screenplay or locked identity design. '
        'Keep those traits with the same identity across ordinary and special outfits. Leave an unestablished ethnic label unspecified; do not infer it from names, dialogue language, or target market. '
        'Do not return design_suggestions; include relevant selected details in image_prompt. '
        'State each necessary visual detail once, without synonym lists or repeating the locked definition as a second explanation. Preserve every distinct identity, body, garment and setting detail. '
        'Follow each entry own render_rules exclusively; rules for another entry do not apply. '
        'The supplied project_style is fixed local art direction; use it for consistency but do not repeat or translate it in image_prompt. '
        'Local assembly will add the exact style and asset-type instructions. '
        'No overlaid labels, subtitles, watermark or added logos; retain source-required physical writing on actual objects. '
        'Keep scene-specific light and time separate from global art direction. Do not impose one day/night or lighting scheme on all assets. '
        'No plot events or alternative costumes. Final assets are 16:9, full subjects preserved without cropping.')
    from .asset_identity import character_labels, entry, render_hint, casting_key
    labels=character_labels(p,fingerprints) if asset_ids else {}
    entries=[]
    for aid in asset_ids:
        a=by_id[aid];parent=by_id.get(a.get('parent_asset_id'));own=infant_form_reference(a)
        row={'asset':visual_input(a),'parent_character':visual_input(parent),
            'direct_ordinary_look':bool(prompt_only_look(a,parent)),'input_sha256':fingerprints.fingerprint(aid)}
        if a.get('asset_type')=='LOOK':
            if own:
                row['own_form_look']=own;row['parent_character']=None
            elif definition(a).get('identity_reference_mode')=='own_age_form':
                d=definition(a);row['parent_character']=None
                row['own_age_form_look']={'canonical_character_id':a.get('parent_asset_id'),
                    'visual_age':d.get('visual_age'),'visual_stage':d.get('visual_stage'),
                    'own_face_description':d.get('own_face_description'),
                    **person_traits(d, definition(parent) if parent else {})}
            elif not group_look(a) and not anonymous_crowd_look(a):
                if not row['direct_ordinary_look'] and row['parent_character']:
                    # Carry the locked identity as data; neither provider needs a separate face base.
                    pd=definition(parent);row['parent_character']={
                        'asset_id':parent['asset_id'],'asset_type':'CHARACTER','name':parent.get('name'),
                        'definition':{k:pd[k] for k in ('role_tier','face_description','stable_visual_attributes','representation','source_character_ref','ethnicity','race','ancestry','skin_tone') if k in pd}}
        vehicle=vehicle_instruction(a)
        if vehicle:row['vehicle_location_reference']=vehicle
        if a.get('asset_type')=='LOOK' and not group_look(a) and not anonymous_crowd_look(a):
            # This prompt is shared by local and external providers. Their view
            # layouts are added at dispatch, so the model must not select one.
            row['render_rules']=('Describe the locked identity, age and outfit faithfully. '
                'Do not specify camera view, number of views, panels, pose or a separate face reference; '
                'the selected image provider adds its own layout. '+COSTUME_DESIGN)
            identity=entry(a,by_id,labels).get('character_label')
            row['render_rules']+=render_hint(identity)
            if key:=casting_key(a,by_id,labels):
                row['casting_owner_id']=key
            if own:
                row['render_rules']+=' Preserve infant-specific appearance and proportions, without a standing pose or adult anatomy.'
            from .chibi_identity import is_chibi,IMAGE_STYLE
            if is_chibi(parent):row['render_rules']+=' '+IMAGE_STYLE
            from .uniform_visual_rules import image_wardrobe
            wardrobe = image_wardrobe(p,a,parent)
            if wardrobe:
                row['render_rules'] += ' ' + wardrobe
        else:
            row['render_rules']=render_rules(a,parent,project=p)
        entries.append(row)
    payload={'task':'asset_prompts','production_version':p['draft']['confirmed_version'],
        'visual_style':p.get('visual_style') or DEFAULT_STYLE,'project_style':visual_style.snapshot(p),'assets':entries,
        'shared_setting_source_context':{'source_preface':p['draft'].get('analysis_materials',''),
            'confirmed_sources':[{'episode_id':e['id'],'text':e['text']} for e in _prompt_source_episodes(p,asset_ids,by_id)]}}
    from .response_schemas import prompts,response_format
    choose=any('casting_owner_id' in row for row in entries)
    if choose:
        system=system.replace('"image_prompt":"English content prompt"', '"image_prompt":"English content prompt","casting_gender":"male, female or empty"')
        system+=(' For each casting_owner_id, make one casting decision based on the script, relationships and the individual role. '
                 'Follow any established identity, otherwise select male or female as a visual design choice. '
                 'Write that exact word in casting_gender and describe the same person explicitly in the English image_prompt. '
                 'Use one decision for all entries sharing this casting_owner_id, including earlier ages, ordinary looks and disguises. '
                 'Do not infer from clothing, audio or the name alone. Keep the original disguise. '
                 'For entries without casting_owner_id return an empty string in casting_gender. Do not add gender labels to an image.')
    from .uniform_visual_rules import PROP_MARKS_AND_WRITING_EN, asset_has_markable_prop
    from .uniform_visual_rules import WORLD_IMAGES, PLAIN_SERVICE, NAVY_IMAGE, CIVILIAN
    if any(any(rule in entry['render_rules'] for rule in (NAVY_IMAGE,CIVILIAN,*WORLD_IMAGES.values())) for entry in entries):
        system+=' Apply each service role only to its own asset, matching the stated local world and time. Language does not establish geography. '+PLAIN_SERVICE
    if any(asset_has_markable_prop(by_id[aid]) for aid in asset_ids):
        system+=' '+PROP_MARKS_AND_WRITING_EN
    system+=' Apply these in the depicted design without repeating the prohibition list in image_prompt; local assembly supplies it.'
    from .request_compaction import asset_prompt_parents, asset_prompt_render_rules
    payload,system=asset_prompt_parents(payload,system)
    payload,system=asset_prompt_render_rules(payload,system)
    return {'system':system,'payload':payload,'response_format':response_format('r52_asset_prompts_casting_v2' if choose else 'r52_asset_prompts_v1',prompts(len(asset_ids),with_casting=choose))}


def person_traits(design, identity):
    """Project specified identity traits without deriving them from names or setting."""
    traits = {}
    for key in ('ethnicity', 'race', 'ancestry', 'skin_tone'):
        for value in (design.get(key), identity.get(key)):
            if (isinstance(value, str) and 0 < len(value.strip()) <= 120 and '\n' not in value
                    and value.strip().casefold() not in ('unknown', 'unspecified', 'n/a', '未说明', '未知', '未指定')):
                traits[key] = value.strip()
                break
    return traits


def render_rules(asset, parent=None, local_person=False, *, project=None):
    """One isolated reference-image recipe per asset; no cross-entry instructions."""
    from .catalog_system_screen import IMAGE_RULE, is_system_screen
    if is_system_screen(asset):
        return IMAGE_RULE
    from .asset_prompt_rules import rules as native_rules
    from identity_age_form_policy import infant_form_reference
    from group_vehicle_asset_policy import group_look, image_instruction, vehicle_instruction
    from character_asset_policy import prompt_only_look
    rules=native_rules();typ=asset.get('asset_type');d=definition(asset)
    from .chibi_identity import is_chibi,IMAGE_STYLE
    if typ=='LOOK' and is_chibi(parent):
        recipe=IMAGE_STYLE+' One full-body front-facing reference on white, showing the independently locked Q identity and outfit. No human counterpart, alternate costumes or separate face base.'
    elif typ=='LOOK' and anonymous_crowd_look(asset):
        recipe=('One reusable front-facing group reference showing a source-appropriate anonymous crowd together on white. '
                'Keep the locked collective appearance and any source-established number; do not invent fixed member identities, '
                'repeat the group, add separate panels or create individual portrait references.')
    elif typ=='LOOK' and group_look(asset):
        recipe=('One fixed-members group together, front-facing and head to toe on white. '
                'Exactly '+str(d['group_visual_policy']['member_count'])+' locked members, preserving their already selected appearance and distinctions. '
                'No extra people, repeated groups, separate panels or side/back views. '
                'Use this group reference for its members; never invent an extra portrait or redesign a member. '
                'An independently planned source-required member image remains a separate existing asset, not an addition to this prompt.')
    elif typ=='GROUP':
        recipe='One front-facing group image with exactly the locked members together on white. No repeated views or extra people; preserve individual identities.'
    elif typ=='LOOK' and infant_form_reference(asset):
        recipe=rules['infant_policy']+' One infant reference in a source-appropriate supported pose with its locked garment or swaddle, on white. No standing adult three-view layout.'
    elif typ=='LOOK' and d.get('identity_reference_mode')=='own_age_form':
        view='One full-body front view' if local_person else 'Full-body front/side/back views'
        recipe='Same canonical person at the locked age stage, using own_face_description and age-appropriate body, hair and locked outfit. '+view+' on white. Never inherit the adult face or proportions for a younger form.'
    elif typ=='LOOK':
        identity='Use the locked standalone identity features; no separate face-image prerequisite.'
        view='one full-body front view' if local_person else 'full-body front/side/back views'
        recipe=identity+' Same person and same locked outfit, '+view+' on one white-background image. No garment alternatives.'
    elif typ=='CHARACTER':
        recipe=('One front-facing person, full body, neutral expression, complete face and hair on white; preserve the locked identity and age.' if local_person else 'Front-facing identity face reference, neutral expression, complete face and hair on white; preserve the locked identity and age.')
    elif typ=='LOCATION':
        recipe=rules['location_policy'] + ' Use bright, even neutral reference lighting so the entire layout and fixed furnishings are legible. Use the same empty reference for day and night. Scripted darkness, lighting changes and weather belong in the shot directions.'.replace('source-supported era','locked source-compatible era')+' Preserve the locked environment design; no redesign. '+vehicle_instruction(asset)
    elif typ=='PROP':
        recipe='Only the locked object, complete outline and specified materials on a plain background. No people or holding hands.'
    else:
        raise ValueError('Unsupported drawable asset type')
    if typ in ('CHARACTER','LOOK','GROUP'):
        recipe += ' ' + COSTUME_DESIGN
        from .uniform_visual_rules import image_wardrobe
        wardrobe = image_wardrobe(project,asset,parent)
        if wardrobe:
            recipe += ' ' + wardrobe
        individual_parent = parent if typ == 'LOOK' and not group_look(asset) and not anonymous_crowd_look(asset) else None
        traits = person_traits(d, definition(individual_parent) if individual_parent else {})
        if traits:
            recipe += ' Preserve locked identity traits: ' + ', '.join(
                key.replace('_', ' ') + ' ' + value for key, value in traits.items()) + '.'
    if local_person and typ=='LOOK' and not group_look(asset) and not anonymous_crowd_look(asset):
        own=d.get('own_face_description')
        identity=own if own else (definition(parent).get('face_description') if parent and not infant_form_reference(asset) and d.get('identity_reference_mode')!='own_age_form' else None)
        if isinstance(identity,str) and identity.strip():recipe+=' Locked appearance for this age stage: '+identity.strip()+'.'
    if local_person:
        # Local person prompts must be isolated reference images. In particular,
        # do not inherit the physical-writing exception used by scene assets.
        if typ=='LOOK' and anonymous_crowd_look(asset):
            local_contract=('Preserve the collective appearance and any source-established count; do not invent fixed member identities. '
                            'Show one front-facing crowd view only, with no alternate views or panels. ')
        elif typ=='LOOK' and group_look(asset):
            local_contract=('Keep the exact locked group membership and source-established count; do not turn it into a single person. '
                            'Show one front-facing group view only, with no alternate views or panels. ')
        elif typ=='LOOK' and infant_form_reference(asset):
            local_contract=('Show one infant only in the source-supported infant pose and locked swaddle or garment; preserve infant anatomy. '
                            'Do not impose a standing or adult pose. ')
        else:
            local_contract=('Show exactly one person in one full-body front view, facing the camera; do not add alternate views, panels or extra people. '
                            'Preserve the locked identity, age and outfit. ')
        local_contract+=('Use a pure solid white #FFFFFF background edge to edge, with neutral even lighting and no scenery, environment, gradient, border, inset or collage. ')
        local_contract+=('Include no text, letters, labels, captions, logos, watermarks or branding; '
                         'this local-reference prohibition overrides any general allowance for physical scene writing. '
                         'Preserve the locked non-text fabric patterns and embroidery; they are costume design, not labels. '
                         'Use ethnicity or race only when explicitly stated in the original screenplay or an approved identity design. '
                         'Never infer it from a name, domestic/overseas label or project label. If neither source states it, leave it unspecified '
                         'and do not claim the screenplay establishes it. Preserve any source-explicit era and the locked outfit; do not invent '
                         'a dynasty, date or region, or replace a specified costume detail. ')
        return recipe+' '+local_contract+'Final reference image 16:9, preserve complete subjects without cropping.'
    return recipe+' Final reference image 16:9, preserve complete subjects without cropping. No overlaid labels, subtitles or watermarks; retain plot-required physical writing on actual objects.'
