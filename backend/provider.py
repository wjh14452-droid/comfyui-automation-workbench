"""One dispatch, no redirects/retries. Credentials exist only in the executing worker."""
import copy,json,re,time,traceback,urllib.request,urllib.error,socket
from . import text_provider_state as provider_state

def redact(value):
    if isinstance(value,dict):return {k:redact(v) for k,v in value.items() if not re.search(r'api.?key|authorization|password|secret|^token$|access_token|control_token|key_path|key_file|^key$',k,re.I)}
    if isinstance(value,list):return [redact(x) for x in value]
    if isinstance(value,str):return re.sub(r'(?i)Bearer\s+\S+|sk-[A-Za-z0-9_-]{8,}','[REDACTED]',value)
    return value

def _diagnostic_stack(exc):
    """Show frame locations (including exception chains) without source, locals or messages."""
    def chain(error, seen):
        if id(error) in seen:return
        seen.add(id(error))
        if error.__cause__ is not None and id(error.__cause__) not in seen:
            yield from chain(error.__cause__,seen)
            yield '\nThe above exception was the direct cause of the following exception:\n\n'
        elif not error.__suppress_context__ and error.__context__ is not None and id(error.__context__) not in seen:
            yield from chain(error.__context__,seen)
            yield '\nDuring handling of the above exception, another exception occurred:\n\n'
        yield 'Traceback (most recent call last):\n'
        yield from traceback.format_list([
            traceback.FrameSummary(frame.f_code.co_filename,line,frame.f_code.co_name,line='')
            for frame,line in traceback.walk_tb(error.__traceback__)])
        yield f'{type(error).__name__}\n'
    return ''.join(chain(exc,set()))

def explicit_content_restriction(value):
    return bool(isinstance(value,dict) and value.get('error')
                and provider_state.classify_error(value)==provider_state.CONTENT)

class ProviderFailure(Exception):
    def __init__(self,message,unknown=False,raw='',usage=None,artifacts=None,needs_action=False):
        super().__init__(message);self.unknown=unknown;self.raw=raw;self.usage=usage or {};self.artifacts=artifacts or {};self.needs_action=needs_action

class FixtureProvider:
    def __init__(self,delay=0):self.delay=delay;self.calls=0
    def profile(self):return {'configured':True,'model':'R52_FIXTURE_NO_NETWORK','mode':'fixture','profile_id':'fixture','configuration_sha256':'fixture-v1','offline_fake':True}
    def dispatch(self,request,event_sink=None):
        emit=event_sink or (lambda *a:None);emit('dispatch_started',{'physical':False,'provider':'fixture'});self.calls+=1
        if self.delay:time.sleep(self.delay)
        p=request.get('payload',{});task=p.get('task')
        if p.get('task') in ('plan_catalog_patch_repair','source_polish','arrange','dialogue_independent_review','dialogue_scoped_repair','translate_dialogue','plan_catalog','plan_relationship_batch','plan_props','plan_prop_evidence','video_prompts'):task=p['task']
        elif 'source_text' in p:task='arrange'
        elif isinstance(p.get('confirmed_sources'),list):task='plan'
        elif isinstance(p.get('assets'),list):task='asset_prompts'
        else:task='storyboard'
        if request.get('catalog_wardrobe_finalize'):
            from .fixture_wardrobe import response as wardrobe_response
            task='wardrobe_review_fixture'
            answer=wardrobe_response(request)
        elif task=='source_polish':answer={'edits':[],'unresolved':[]}
        elif task=='arrange':
            if p.get('source_lines'):
                span={'source_end_id':p['source_lines'][-1]['id'],'section':'story','episode_heading':''}
                if p.get('source_contract')=='R52_SOURCE_SPAN_DRAFT_V3':span['dialogue_refs']=[]
                answer={'source_spans':[span]}
                if p.get('prior_unpaired_dialogue'):answer['prior_pair_candidates']=[]
            else:answer={'production_text':p['source_text'],'analysis_materials':'R52 FIXTURE ONLY — no external request','non_story_only':False}
        elif task=='translate_dialogue':
            answer={'results':{row['id']:{'parts':[{'original':row['original'],'kind':'dialogue','translation':'Offline translation.' if p['target_language']=='en' else '离线翻译。'}]} for row in p['units']}}
        elif task=='dialogue_independent_review':answer={'review_end_id':(p['review_line_ids'][-1] if p.get('review_line_ids') else p['source_lines'][-1]['id']),'issues':[]}
        elif task=='dialogue_scoped_repair':
            answer=({'patches':[{'source_line_id':source_id,'unchanged':True} for source_id in p['allowed_ids']]}
                    if p.get('repair_contract')=='R52_DIALOGUE_SPARSE_REPAIR_V1' else {'source_spans':copy.deepcopy(p['candidate_spans'])})
        elif task=='plan_catalog_patch_repair' and request.get('catalog_coverage_repair'):
            from .catalog_contract import pack_asset
            issued=p.get('catalog_index',{}).get('people',[])
            used={a['asset_id'] for a in issued}
            additions=[]
            for gap in p.get('technical_issues',[]):
                if gap.get('code')!='UNLINKED_SOURCE_SPEAKER':continue
                name=gap['source_name'];index=1
                while 'CHR_FIX_'+str(index) in used:index+=1
                aid='CHR_FIX_'+str(index);used.add(aid)
                fields={'source_name':name,'role_tier':'ORDINARY','visual_reference_required':True,
                        'description':'FIXTURE ONLY'}
                if name.startswith('Q版'):
                    fields['representation']='chibi'
                    parent=next((a for a in issued if a.get('name')==name[2:]),None)
                    if parent:fields['source_character_ref']=parent['asset_id']
                common={'scope':'GLOBAL','definition_status':'LOCKED','evidence':list(gap['source_evidence_ids'])}
                additions.extend([{**common,'asset_id':aid,'asset_type':'CHARACTER','name':name,'definition':fields},
                    {**common,'asset_id':aid+'_LOOK1','asset_type':'LOOK','parent_asset_id':aid,'name':name+'固定造型',
                     'definition':{'wardrobe_base':'离线测试服装','usage_rules':{'episode_ids':gap['episode_ids']}}}])
            answer={'asset_changes':[pack_asset(a) for a in additions],'location_scope_updates':[],'look_scope_updates':[]}
            if p.get('existing_speaker_scope_targets'):
                answer['character_scope_updates']=[]
        elif task=='plan':answer=self._plan(p)
        elif task=='plan_prop_evidence':
            answer={'facts':[{'asset_id':a['asset_id'],'facts':'离线事实测试'} for a in p['candidates']]}
            from .prop_ranking_input import SPARSE_FACTS
            if p.get('evidence_mode')==SPARSE_FACTS:
                answer.update(checked_episode_ids=p['batch_episode_ids'],no_other_evidence=True)
        elif task=='plan_props':
            from .text_stage_schema import PROP_REGULAR_LIMIT, PROP_SELECTION_SCHEMA
            selection={'selected':[{'asset_id':a['asset_id'],'reason':'离线测试候选'} for a in p['candidates'][:PROP_REGULAR_LIMIT]],'exception_reason':''}
            schema_name=(request.get('response_format') or {}).get('json_schema',{}).get('name')
            answer={'selection':selection} if schema_name==PROP_SELECTION_SCHEMA else selection
        elif task=='plan_catalog':
            existing=copy.deepcopy(p.get('existing_assets') or [])
            prior_ids={a['asset_id'] for a in existing}|set(p.get('reserved_asset_ids') or ())
            # Match the requested base-look contract even in offline runs.
            # Final stage assignments are handled after the catalog is complete.
            base_only = (request.get('catalog_task_contract') and not request.get('catalog_wardrobe_finalize')
                         and not request.get('catalog_gap_contract'))
            generated=self._plan({**p, '_fixture_base_only':bool(base_only)})['assets']
            names={a['name']:a['asset_id'] for a in existing if a.get('asset_type')=='CHARACTER'}
            used=set(prior_ids);mapping={}
            for asset in generated:
                if asset.get('asset_type')!='CHARACTER':continue
                old=asset['asset_id'];name=asset['name']
                if name in names:mapping[old]=names[name];continue
                i=1
                while 'CHR_FIX_'+str(i) in used:i+=1
                mapping[old]='CHR_FIX_'+str(i);asset['asset_id']=mapping[old];used.add(asset['asset_id']);existing.append(asset)
            for asset in generated:
                if asset.get('asset_type')=='CHARACTER':continue
                if asset.get('asset_type')=='LOOK':
                    oldparent=asset['parent_asset_id'];parent=mapping[oldparent];asset['parent_asset_id']=parent
                    asset['asset_id']=parent+asset['asset_id'][len(oldparent):]
                if asset['asset_id'] not in used:existing.append(asset);used.add(asset['asset_id'])
                elif asset.get('asset_type') in ('LOOK','LOCATION'):
                    old=next((a for a in existing if a['asset_id']==asset['asset_id']),None)
                    if old is None:continue
                    scope=old.get('definition',{}).get('usage_rules',{}).get('episode_ids',[])
                    for eid in asset.get('definition',{}).get('usage_rules',{}).get('episode_ids',[]):
                        if eid not in scope:scope.append(eid)
            answer={'new_assets':[a for a in existing if a['asset_id'] not in prior_ids],
                'existing_updates':[{'asset_id':a['asset_id'],'episode_ids':a.get('definition',{}).get('usage_rules',{}).get('episode_ids',[])} for a in existing if a['asset_id'] in prior_ids]}
            if request.get('catalog_review_only'):
                answer['new_assets']=self._catalog_review_additions(request,answer['new_assets'],existing)
                existing=[a for a in existing if a['asset_id'] in prior_ids]+answer['new_assets']
        elif task=='plan_relationship_batch':
            catalog=p['catalog'];people={a['name']:a['asset_id'] for a in catalog if a.get('asset_type')=='CHARACTER'}
            episodes={}
            for source in p['confirmed_sources']:
                eid=source['episode_id']
                episodes[eid] = self._fixture_scenes(source, catalog)
                if request.get('relationship_location_evidence_contract'):
                    for scene in episodes[eid]['scenes']:
                        scene['location_evidence']=[]
            answer={'relationships':{'episodes':episodes}}
        elif task=='video_prompts':
            answer={'episode_id':p['episode_id'],'segments':[{'segment_id':r['segment_id'],'shots':[{'shot_index':i+1,'video_direction':'FIXTURE ONLY: locked planned action.'} for i,_ in enumerate(r['plan'].get('shots',[]))], 'summary':'FIXTURE ONLY', 'retention_analysis':'FIXTURE ONLY', 'overall_soundscape':'FIXTURE ONLY'} for r in p['segments']]}
            if request.get('response_contract') in ('R52_VIDEO_PROMPT_RESPONSE_V2','R52_VIDEO_PROMPT_RESPONSE_V3'):
                for row in answer['segments']: row.pop('retention_analysis')
            if request.get('response_contract') == 'R52_VIDEO_PROMPT_RESPONSE_V3':
                for row,source in zip(answer['segments'],p['segments']):
                    source_shots=source['plan'].get('shots',[])
                    shot_items=list(source_shots.items()) if isinstance(source_shots,dict) else [(str(i+1),shot) for i,shot in enumerate(source_shots)]
                    row['shots']={key:'FIXTURE ONLY: planned visual action for '+', '.join(v['binding_ref'] for v in shot.get('visible_characters',[]) if v.get('binding_ref'))+'.' for key,shot in shot_items}
                    for key,shot in shot_items:
                        if request.get('expansion_time_prefix'):
                            scopes=source['shot_identity_scope'];scope=scopes[key] if isinstance(scopes,dict) else scopes[int(key)-1]
                            timing=scope.get('locked_time_of_day')
                            if timing:row['shots'][key]=timing.capitalize()+', '+row['shots'][key]
                        markers = re.findall(r'OFFSCREEN\([^)]+\)',shot.get('director_plan',''))
                        if markers:row['shots'][key] += ' Remain off camera: ' + ', '.join(markers) + '.'
                    if source.get('text_shot_candidates') and not source.get('_locked_text_shot_choices'):
                        row['text_shot_choices']={key:options[0] for key,options in source['text_shot_candidates'].items()}
                    if source.get('cross_text_candidates') and not source.get('_locked_cross_text_choices'):
                        row['cross_text_choices']={key:options[0] for key,options in source['cross_text_candidates'].items()}
                    if source.get('repair_shot_keys'):
                        row['shots']={k:row['shots'][k] for k in source['repair_shot_keys']}
                        row.pop('summary');row.pop('overall_soundscape')
        elif task=='asset_prompts':
            answer={'prompts':[{'asset_id':r['asset']['asset_id'],
                                'image_prompt':'FIXTURE ONLY, no image generated; '+r['asset'].get('name',r['asset']['asset_id'])}
                               for r in p['assets']]}
            schema=(request.get('response_format') or {}).get('json_schema',{}).get('schema',{})
            items=schema.get('properties',{}).get('prompts',{}).get('items',{})
            if 'design_suggestions' in items.get('properties',{}):
                for row in answer['prompts']:row['design_suggestions']=['离线模拟文本']
        else:
            from storyboard_schema_guide import _sample
            schema=request['response_format']['json_schema']['schema']
            schema_fields = json.dumps(request['response_format'], ensure_ascii=False)
            answer=_sample(schema);answer['episode_id']=p['episode_id'];answer['done']=True
            template=copy.deepcopy(answer['segments'][0]);segments=[]
            shot_min=schema['properties']['segments']['items']['properties']['segment']['properties']['shots'].get('minItems',1)
            from .storyboard_cut_points import ORDERED_SPEECH
            ordered_speech=request.get(ORDERED_SPEECH)
            units=p.get('source_units',[]);turns=p.get('required_dialogue',[])
            relation=(p.get('formal_scene_relationships') or {}).get('episode') or {}
            scenes_by_paragraph={}
            for scene in relation.get('scenes',[]):
                for paragraph in scene.get('source_paragraph_ids',[]):
                    scenes_by_paragraph.setdefault(paragraph,[]).append(scene)
            from .catalog_system_screen import is_system_screen, panel_visible
            props={a['asset_id']:a for a in p.get('asset_roster',[]) if a.get('asset_type')=='PROP'}
            binding_for_person={}
            binding_for_look={}
            for binding in p.get('visual_binding_directory',[]):
                if binding.get('eligible',True):
                    binding_for_person.setdefault(binding['person_ref'],binding['binding_ref'])
                    binding_for_look[(binding['person_ref'],binding.get('look_ref'))]=binding['binding_ref']
            for unit in units:
                row=copy.deepcopy(template);shots=row.get('segment',row).get('shots',[])
                if shots:
                    shot=shots[0];shot['source_paragraph_ids']=[unit['paragraph_id']];shot['dialogue']=[]
                    unit_scene=scenes_by_paragraph.get(unit['paragraph_id'],[])
                    if 'prop_refs' in shot and len(unit_scene)==1:
                        # The schema's example enum describes the episode, not this shot.
                        body=unit.get('text','')
                        shot['prop_refs']=[ref for ref in unit_scene[0].get('prop_refs',[])
                            if unit.get('kind') in ('action','narration') and ref in props
                            and (panel_visible(body) if is_system_screen(props[ref]) else
                                 (props[ref].get('name') and props[ref]['name'] in body))]
                    available_bindings=binding_for_person
                    if len(unit_scene)==1 and binding_for_look and 'visible_characters' in shot:
                        available_bindings={}
                        for person in unit_scene[0].get('people',[]):
                            if person.get('presence_type') in ('offscreen','mentioned'):continue
                            person_ref=person['person_ref']
                            for look_ref in person.get('look_refs',[]):
                                ref=binding_for_look.get((person_ref,look_ref))
                                if ref:
                                    available_bindings.setdefault(person_ref,ref)
                        shot['visible_characters']=[]
                        if unit.get('kind') not in ('episode','scene','blank','context') and not unit.get('analysis_only'):
                            group=(p.get('scene_group_action_refs') or {}).get(unit['paragraph_id'])
                            ref=available_bindings.get(group) or next(iter(available_bindings.values()),None)
                            if ref:shot['visible_characters']=[{'binding_ref':ref}]
                    for scene in p.get('source_scene_roster',[]):
                        if (unit['paragraph_id'] in scene.get('source_paragraph_ids',[])
                            and scene.get('scene_ref') in scene.get('location_asset_ids',[])):
                            shot['scene_ref']=scene['scene_ref'];shot['scene_image_required']=True;break
                    for t in turns:
                        if t.get('source_paragraph_id')==unit['paragraph_id']:
                            line={'turn_ref':t['turn_ref'],'part_start':0,'part_end':t['char_length'],'delivery':(t.get('allowed_delivery') or ['source'])[0]}
                            if not ordered_speech:
                                line.update(start=0,end=9.5 if shot_min==2 else 10)
                            if t.get('voice_mode')=='spoken' and line['delivery']=='source':
                                ref=available_bindings.get(t.get('speaker_ref'))
                                if ref:
                                    shot['visible_characters']=[{'binding_ref':ref}]
                            if 'speaker_choice' in schema_fields:line['speaker_choice']=None
                            if 'addressee_ref' in schema_fields:line['addressee_ref']=None
                            if 'voice_stage' in schema_fields:
                                line.update(voice_stage='unknown',voice_gender='unknown',voice_evidence_ref='')
                            shot['dialogue'].append(line)
                    # Silent action and reaction shots also need visible subject evidence.
                    if 'director_plan' in shot and shot.get('visible_characters'):
                        shot['director_plan']='演示镜头 '+', '.join(v['binding_ref'] for v in shot['visible_characters'])
                    if shot_min==2:
                        shot.update(start=0,end=9.5)
                        reaction=copy.deepcopy(shot)
                        reaction.update(start=9.5,end=10,dialogue=[])
                        shots[:]=[shot,reaction]
                    clauses = p.get('required_action_clauses', {}).get(unit['paragraph_id'], ())
                    if clauses and 'director_plan' in shot:
                        shot['director_plan'] += ' ' + ''.join(clauses)
                # _sample uses the first enum from the full schema. Restrict the
                # synthetic continuity state to what the fixture actually filmed.
                state=row.get('segment',row).get('end_state') or {}
                onscreen={v.get('binding_ref') for sh in shots for v in sh.get('visible_characters',[])}
                cast={owner for (owner,look),binding in binding_for_look.items() if binding in onscreen}
                objects={ref for sh in shots for ref in sh.get('prop_refs',[])}
                for key,ref,allowed in (('person_states','person_ref',cast),('prop_states','prop_ref',objects)):
                    if isinstance(state.get(key),list):
                        state[key]=[v for v in state[key] if v.get(ref) in allowed]
                segments.append(row)
            if segments:answer['segments']=segments
            if request.get('scene_time_prefix_contract'):
                from .scene_reference_integrity import _time_by_paragraph,EVIDENCE_KEY
                times=_time_by_paragraph(p.get(EVIDENCE_KEY,{}),units)
                for item in answer['segments']:
                    for shot in item.get('segment',item).get('shots',[]):
                        values={times.get(pid) for pid in shot.get('source_paragraph_ids',[])}
                        if len(values)==1 and None not in values:
                            shot['director_plan']=('白天，' if 'day' in values else '夜晚，')+shot.get('director_plan','FIXTURE ONLY')
        if task=='plan_catalog' and request.get('catalog_wire_contract'):
            from .catalog_contract import COMPACT_CONTRACT, encode_catalog
            from .catalog_task_contract import BATCH_DELIVERY
            cast_evidence={row['asset_id']:row.get('evidence') for row in generated
                           if row.get('asset_type')=='CHARACTER'}
            for asset in answer['new_assets']:
                asset['definition_status']='LOCKED'
                if (request.get('catalog_batch_delivery')==BATCH_DELIVERY
                        and asset['asset_type']=='LOOK' and not asset.get('evidence')):
                    asset['evidence']=cast_evidence.get(asset.get('parent_asset_id'))
            answer=encode_catalog(answer,request['catalog_wire_contract'])
            if request.get('catalog_location_authority_contract') and request['catalog_wire_contract']==COMPACT_CONTRACT:
                from .catalog_scope_evidence import LOCATION_SCOPE_REFS
                known_locations={asset['asset_id'] for asset in existing
                                 if asset['asset_type']=='LOCATION' and asset['asset_id'] in prior_ids}
                authority=p.get('location_write_evidence') or {}
                updates=[row for row in answer['existing_updates'] if row['asset_id'] not in known_locations]
                for asset in generated:
                    aid=asset['asset_id']
                    if asset['asset_type']!='LOCATION' or aid not in known_locations:continue
                    # Scope can only come from a heading seen by this fixture
                    # and authorized for the same frozen location in the request.
                    allowed=set(authority.get(aid) or ())
                    refs=list(dict.fromkeys(ref for ref in asset.get('evidence',()) if ref in allowed))
                    if refs:updates.append({'asset_id':aid,LOCATION_SCOPE_REFS:refs})
                answer['existing_updates']=updates
        if task=='plan_catalog' and 'coverage_decisions' in request.get('response_format',{}).get('json_schema',{}).get('schema',{}).get('properties',{}):
            answer['coverage_decisions']=self._catalog_review_decisions(request,existing)
        raw=json.dumps(answer,ensure_ascii=False);usage={'offline_fake':True};emit('content_chunk',{'text':raw});emit('usage',{'usage':usage})
        result={'raw':raw,'usage':usage,'artifacts':{'offline_fake':True,'network_calls':0,'fixture_task':task}}
        emit('terminal',result);return result
    def _catalog_review_additions(self,request,new_assets,catalog):
        from .catalog_scope_evidence import _person_names
        from .missing_look import _name_key
        questions=request.get('catalog_review_items',[])
        by_id={asset['asset_id']:asset for asset in catalog}
        additions=[]
        for asset in new_assets:
            kind=asset.get('asset_type')
            if kind=='LOCATION':
                matching=[q for q in questions if q['code']=='SCENE_LOCATION_REVIEW'
                          and asset['asset_id'] in {'LOC_FIX_'+eid for eid in q['episode_ids']}]
            elif kind in ('CHARACTER','LOOK'):
                person=asset if kind=='CHARACTER' else by_id.get(asset.get('parent_asset_id'),{})
                names=_person_names(person)
                matching=[q for q in questions if q['code']=='UNLINKED_SOURCE_SPEAKER'
                          and _name_key(q['source_name']) in names]
            else:
                continue
            if not matching:
                continue
            asset['evidence']=sorted({ref for q in matching for ref in q['source_evidence_ids']})
            usage=asset.setdefault('definition',{}).setdefault('usage_rules',{})
            usage['episode_ids']=sorted({eid for q in matching for eid in q['episode_ids']})
            additions.append(asset)
        return additions

    def _catalog_review_decisions(self,request,catalog):
        from .catalog_scope_evidence import _person_names
        from .catalog_review import _available_looks
        from .missing_look import _evidence,_name_key,_source_blocks,definition
        identities=[asset for asset in catalog if asset.get('asset_type')=='CHARACTER']
        locations={asset['asset_id'] for asset in catalog if asset.get('asset_type')=='LOCATION'}
        blocks=_source_blocks(request.get('payload',{}).get('confirmed_sources',[]))
        decisions=[]
        for item in request.get('catalog_review_items',[]):
            asset_ids=[]
            resolution='unresolved'
            if item['code']=='SCENE_LOCATION_REVIEW':
                fixture_locations=('LOC_FIX_'+eid for eid in item['episode_ids'])
                location=next((aid for aid in fixture_locations if aid in locations),None)
                if location:
                    resolution='location'
                    asset_ids=[location]
            else:
                matches=[asset for asset in identities if _name_key(item['source_name']) in _person_names(asset)]
                if len(matches)>1:
                    refs=set(item['source_evidence_ids'])
                    matches=[asset for asset in matches if refs.intersection(_evidence(asset,blocks))]
                if len(matches)==1:
                    person=matches[0]
                    aid=person['asset_id']
                    looks=_available_looks(item,aid,catalog)
                    if definition(person).get('visual_reference_required') is False:
                        resolution='voice_only'
                        asset_ids=[aid]
                    elif looks:
                        resolution='visual_person'
                        asset_ids=[aid,looks[0]]
            decisions.append({'review_id':item['review_id'],'resolution':resolution,'asset_ids':asset_ids,
                              'source_evidence_ids':item['source_evidence_ids'],
                              'reason':'离线样例原文和现有资产编号核对。'})
        return decisions

    def _plan(self,p):
        assets=[];eps={};names={}
        from .catalog_scope_evidence import _heading_places, _place_key
        import hashlib
        from source_chibi_form import chibi_name
        from source_voice_syntax_v4 import OFF_CAMERA_PERSON, block_voice_source
        from .source_content import spoken_name, stated_role, physical_key
        locations = {}
        visible_q = set()
        for row in p['confirmed_sources']:
            ep=row['episode_id'];blocks=row['draft']['blocks']
            for block in blocks:
                name = block.get('speaker')
                if name:
                    name=spoken_name(name)
                    names.setdefault(name,'CHR_FIX_'+str(len(names)+1))
                    if chibi_name(name) and block_voice_source(block)!=OFF_CAMERA_PERSON:
                        visible_q.add(name)
                form=block.get('source_chibi_form') or {}
                if form.get('presence')=='visible':visible_q.add(form['name'])
            places = [(place, block['id']) for block in blocks if block.get('kind') == 'scene'
                      for place in _heading_places(block,blocks)]
            for place, pid in places or [('离线测试环境 '+ep, blocks[0]['id'])]:
                key = physical_key(place)
                if key not in locations:
                    aid = 'LOC_FIX_'+hashlib.sha256(key.encode()).hexdigest()[:16]
                    locations[key] = {'asset_id':aid,'asset_type':'LOCATION','name':place,'scope':'GLOBAL',
                        'parent_asset_id':None,'evidence':[],'definition':{'description':'FIXTURE ONLY',
                        'source_name':place,'usage_rules':{'episode_ids':[]}}}
                asset = locations[key]
                asset['evidence'].append(ep+':'+pid)
                episodes = asset['definition']['usage_rules']['episode_ids']
                if ep not in episodes:episodes.append(ep)
            eps[ep] = {}
        assets.extend(locations.values())
        for i,(name,aid) in enumerate(names.items()):
            evidence=[row['episode_id']+':'+b['id'] for row in p['confirmed_sources'] for b in row['draft']['blocks'] if spoken_name(b.get('speaker') or '')==name]
            assets.append({'asset_id':aid,'asset_type':'CHARACTER','name':name,'scope':'GLOBAL','parent_asset_id':None,
                'evidence':evidence,'definition':{'description':'FIXTURE ONLY','source_name':name,'visual_reference_required':True}})
            role,lead=stated_role(name,p.get('analysis_materials')) or ('ORDINARY',None)
            assets[-1]['definition']['role_tier']=role
            if lead:assets[-1]['definition']['lead_role']=lead
            if chibi_name(name):
                assets[-1]['definition']['representation']='chibi'
                if name not in visible_q:
                    assets[-1]['definition']['visual_reference_required']=False
                    continue
            base_only=p.get('_fixture_base_only')
            for slot in range(1,(3 if role=='LEAD' and not base_only else 1)+1):
                assets.append({'asset_id':aid+'_LOOK'+str(slot),'asset_type':'LOOK','name':name+'离线造型'+str(slot),'scope':'GLOBAL','parent_asset_id':aid,'definition':{'character_name':name,'look_slot':'LOOK_A' if base_only else str(slot),'wardrobe_base':'离线测试服装','phase_usage':'FIXTURE ONLY','usage_rules':{'episode_ids':list(eps)}}})
        for row in p['confirmed_sources']:
            eps[row['episode_id']] = self._fixture_scenes(row, assets)
        return {'assets':assets,'relationships':{'episodes':eps}}

    @staticmethod
    def _fixture_scenes(source, catalog):
        from .catalog_scope_evidence import _heading_places, _location_names, _place_key
        blocks=source['draft']['blocks']
        if not blocks:return {'scenes':[],'unresolved':[]}
        from source_chibi_form import chibi_name
        from source_voice_syntax_v4 import OFF_CAMERA_PERSON, block_voice_source
        from .source_content import spoken_name, physical_key
        people={spoken_name(a['name']):a['asset_id'] for a in catalog if a.get('asset_type')=='CHARACTER'}
        locations={physical_key(name):a['asset_id'] for a in catalog if a.get('asset_type')=='LOCATION' for name in _location_names(a)}
        headings=[(i,places) for i,b in enumerate(blocks) if b.get('kind')=='scene' and (places:=_heading_places(b,blocks))]
        if not headings:headings=[(0,['离线测试环境 '+source['episode_id']])]
        scenes=[]
        for n,(idx,places) in enumerate(headings):
            place=' / '.join(places)
            rows=blocks[idx if n else 0:headings[n+1][0] if n+1<len(headings) else len(blocks)]
            refs=list(dict.fromkeys(locations.get(physical_key(label),'LOC_FIX_'+source['episode_id']) for label in places))
            loc=refs[0]
            visible_names={spoken_name(b['speaker']) for b in rows if b.get('speaker')
                       and block_voice_source(b)!=OFF_CAMERA_PERSON}
            visible_names.update(form['name'] for b in rows if (form:=b.get('source_chibi_form') or {}).get('presence')=='visible')
            cast=[]
            for name in dict.fromkeys(spoken_name(b.get('speaker') or '') for b in rows):
                if name not in people:continue
                ref=people[name]
                # Off-camera dialogue is not evidence of a second visible performer.
                visible_action=not chibi_name(name) and any(
                    b.get('kind')=='action' and name in b.get('text','') for b in rows)
                offscreen=name not in visible_names and not visible_action
                presence='offscreen' if offscreen else 'visible'
                cast.append({'person_ref':ref,'look_refs':[] if offscreen else [ref+'_LOOK1'],
                             'location_refs':[] if offscreen else [loc],
                             'presence_type':presence,'presence_rule':presence})
            scenes.append({'scene_id':'FIX_'+source['episode_id']+'_'+str(n+1),'place':place,'time_layer':'PRESENT',
                'return_to':None,'source_end_id':rows[-1]['id'],'source_evidence_ids':[blocks[idx]['id']],
                'location_refs':refs,'prop_refs':[],'people':cast})
        return {'scenes':scenes,'unresolved':[]}

def _initial_tls_eof(reason):
    # The first connection is opened for this POST only (redirects disabled).
    # Check the actual stdlib frame, never the exception text. EOF in a read,
    # write or while waiting for headers can follow a billable submission.
    import http.client
    import ssl
    if not isinstance(reason, ssl.SSLEOFError):
        return False
    connect = getattr(http.client.HTTPSConnection.connect, '__code__', None)
    return any(frame.f_code is connect for frame, _ in traceback.walk_tb(reason.__traceback__))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

class StreamBatch:
    """Coalesce transport lines without changing their order or content.

    Flush first content immediately, then on the next line after two seconds or
    128 KiB. Normal completion and exceptions explicitly flush remaining data.
    """
    def __init__(self, emit, interval=2.0, limit=131072, clock=None):
        self.emit=emit;self.interval=interval;self.limit=limit;self.clock=clock or time.monotonic
        self.wire=[];self.content=[];self.size=0;self.last=self.clock();self.first=True
        self.lines=0;self.batches=0;self.persistence_seconds=0.0
    def append(self, wire, content):
        self.wire.append(wire);self.content.append(content);self.size+=len(wire.encode('utf-8'));self.lines+=1
        if (self.first and content) or self.size>=self.limit or self.clock()-self.last>=self.interval:self.flush()
    def flush(self):
        if not self.wire:return
        started=self.clock()
        self.emit('stream_chunk',{'wire':''.join(self.wire),'content':''.join(self.content),'transport_lines':len(self.wire)})
        self.persistence_seconds+=self.clock()-started;self.batches+=1
        self.wire.clear();self.content.clear();self.size=0;self.last=self.clock();self.first=False

def _transport_response_format(response_format):
    """Project local validation onto the text endpoint without mutating stored jobs.

    Array uniqueness is checked locally. Never remove a property, a definition
    name, an enum value or a literal just because it is named like a keyword.
    """
    if not isinstance(response_format,dict) or response_format.get('type')!='json_schema':
        return response_format
    spec=response_format.get('json_schema')
    if not isinstance(spec,dict) or not isinstance(spec.get('schema'),dict):
        return response_format

    def project(node):
        if not isinstance(node,dict):
            return node
        result=node
        for key,value in node.items():
            if key=='uniqueItems':
                if result is node:result=node.copy()
                del result[key]
                continue
            if key in ('properties','$defs','definitions','patternProperties','dependentSchemas') and isinstance(value,dict):
                child={name:project(schema) for name,schema in value.items()}
                if all(child[name] is schema for name,schema in value.items()):continue
            elif key in ('anyOf','oneOf','allOf','prefixItems','items') and isinstance(value,list):
                child=[project(schema) for schema in value]
                if all(a is b for a,b in zip(child,value)):continue
            elif key in ('items','additionalProperties','contains','not','if','then','else','propertyNames'):
                child=project(value)
                if child is value:continue
            else:
                continue
            if result is node:result=node.copy()
            result[key]=child
        return result

    schema=project(spec['schema'])
    # Persisted jobs sort object keys. Restore the catalog's declared field
    # order on the wire only. Do not change required fields or saved jobs.
    if spec.get('name')=='r52_catalog_compact_v2':
        props=schema.get('properties') or {}
        order=schema.get('required') or []
        if order==['new_assets','existing_updates'] and set(props)==set(order) and list(props)!=order:
            schema={**schema,'properties':{name:props[name] for name in order}}
    if schema is spec['schema']:return response_format
    return {**response_format,'json_schema':{**spec,'schema':schema}}


def _schema_rejection(status,decoded):
    if status not in (400,422) or not isinstance(decoded,dict):
        return False
    detail=decoded.get('error')
    if not isinstance(detail,dict):
        return False
    param=str(detail.get('param') or '')
    return (param=='response_format' or param.startswith('response_format.')
            or 'invalid schema for response_format' in str(detail.get('message') or '').lower())


class RealProvider:
    execution_policy='configured'
    # Long inputs can take longer than two minutes to produce response headers.
    # This is a socket idle timeout, not an overall generation time limit.
    socket_idle_timeout_seconds=300
    def __init__(self,profile_loader=None,public_profile_loader=None):self.profile_loader=profile_loader;self.public_profile_loader=public_profile_loader;self.identity_matcher=None
    def profile(self):
        if not self.public_profile_loader:return {'configured':False,'mode':'real','model':None}
        p=self.public_profile_loader();return {k:p[k] for k in ('configured','mode','model','profile_id','configuration_sha256','config_revision','endpoint','transport_output_limit') if k in p}
    def matches_frozen_identity(self,frozen,current):
        return isinstance(frozen,dict) and isinstance(current,dict) and (
            frozen==current or bool(self.identity_matcher
            and frozen.get('mode')==current.get('mode')=='real' and self.identity_matcher(frozen,current)))
    def dispatch(self,request,event_sink=None):
        frozen_request=request
        emit=event_sink or (lambda *a:None);raw=[];wire=[];usage={};started=False;key='';phase='prepare';response_ids=[];header_request_id=None;refusals=[];response_status=None
        prepare_stage=None;loading_configuration=False;secrets=();restore=None
        batch=StreamBatch(emit);began=time.monotonic();first_content_at=None
        def clean(s):
            value=str(s)
            for secret in secrets:value=value.replace(secret,'[REDACTED]')
            return redact(value)
        def clean_value(value):
            value=redact(value)
            if isinstance(value,dict):return {clean(k):clean_value(v) for k,v in value.items()}
            if isinstance(value,list):return [clean_value(x) for x in value]
            return clean(value) if isinstance(value,str) else value
        try:
            from .storyboard_binding_codec import outgoing, restore
            from .storyboard_cut_points import outgoing as outgoing_cut_points
            from .storyboard_expansion import outgoing as outgoing_expansion
            from .catalog_update_slots import outgoing as slot_request, canonical as slot_result, LoopDetector
            from . import wardrobe_scene_slots
            from . import receipt_delta, catalog_sparse, scheduled_shots, keyed_prompts
            from . import gap_choices
            if gap_choices.KEY in request or gap_choices.HELD in request:
                request=gap_choices.outgoing(request)
            elif receipt_delta.KEY in request:
                request=receipt_delta.outgoing(request)
                frozen_request=request
            else:
                from . import text_delivery_pages as pages
                request=outgoing_cut_points(outgoing(outgoing_expansion(pages.context(request))))
                request=catalog_sparse.outgoing(wardrobe_scene_slots.outgoing(slot_request(request)))
                request=pages.issue_ledger(pages.outgoing(scheduled_shots.outgoing(keyed_prompts.outgoing(request))))
            if (request.get('catalog_gap_contract') and 'location_write_evidence' in request['payload']
                    and not any(t['kind']=='MISSING_LOCATION' for t in request['payload'].get('gap_targets',()))):
                request={**request,'payload':{k:v for k,v in request['payload'].items() if k!='location_write_evidence'}}
            loop_detector=LoopDetector() if request.get('catalog_update_slots') else None
            prepare_stage='encode'
            if not self.profile_loader:raise ProviderFailure('本机尚未配置独立R52文本服务。',needs_action=True)
            identity=request.get('_provider_identity',{})
            loading_configuration=True
            cfg=self.profile_loader(identity)
            prepare_stage='load_config'
            secrets=sorted({value for value in (cfg.get('key'),cfg.get('api_key')) if isinstance(value,str) and value},key=len,reverse=True)
            key=cfg.get('key') or cfg.get('api_key') or ''
            loading_configuration=False
            if cfg.get('configuration_mismatch'):
                raise ProviderFailure('排队任务配置已变化，请创建新任务。',needs_action=True)
            for field,alias in (('profile_id','profile_id'),('model','model'),('endpoint','endpoint'),('configuration_sha256','config_revision')):
                expected=identity.get(field) or (identity.get(alias) if alias!=field else None)
                actual=cfg.get(field) or cfg.get(alias)
                if expected is not None and actual!=expected:raise ProviderFailure('排队任务配置已变化，请创建新任务。',needs_action=True)
            if not key or not cfg.get('endpoint') or not cfg.get('model'):raise ProviderFailure('本机文本配置不完整。',needs_action=True)
            prepare_stage='identity_check'
            options=request.get('_transport_options',{});stream=options.get('stream',True)
            body={'model':cfg['model'],'messages':[{'role':'system','content':request['system']},{'role':'user','content':json.dumps(request['payload'],ensure_ascii=False,separators=(',',':'))}],'stream':stream}
            if stream:body['stream_options']={'include_usage':True}
            if request.get('response_format') is not None:
                body['response_format']=_transport_response_format(request['response_format'])
            # Use the enqueue-time output limit; legacy frozen hashes receive
            # their prior limit from the validated configuration alias.
            limit=options.get('frozen_output_limit',cfg.get('transport_output_limit'))
            if isinstance(limit,dict):
                configured_output=limit.get('tokens');output_source=limit.get('source','unknown')
            else:
                configured_output=cfg.get('capacity',{}).get('output_tokens')
                output_source=cfg.get('capacity_source',{}).get('output_tokens','unknown')
            max_tokens=options.get('max_tokens') or configured_output
            if type(configured_output) is int and type(max_tokens) is int:max_tokens=min(configured_output,max_tokens)
            if type(max_tokens) is int and max_tokens>0:body['max_tokens']=max_tokens
            prepare_stage='build_body'
            url=cfg['endpoint'].rstrip('/');url=url if url.endswith('/chat/completions') else url+'/chat/completions'
            req=urllib.request.Request(url,data=json.dumps(body,ensure_ascii=False,separators=(',',':')).encode(),headers={'Authorization':'Bearer '+key,'Content-Type':'application/json','Accept':'text/event-stream'})
            prepare_stage='build_request'
            opener=urllib.request.build_opener(NoRedirect());emit('dispatch_started',{'physical':True});started=True
            phase='connect_or_wait_headers'
            with opener.open(req,timeout=self.socket_idle_timeout_seconds) as response:
                phase='read_response'
                response_status=getattr(response,'status',None)
                header_request_id=clean(response.headers.get('x-request-id') or response.headers.get('request-id') or '')[:256] or None
                content_type=response.headers.get('Content-Type','');finish=None;done=False
                if 'text/event-stream' in content_type:
                    # SSE keepalives can keep a socket open indefinitely even
                    # after the upstream stops sending content. Apply the same
                    # inactivity budget to meaningful text. A long reply with
                    # steady output has no total duration cap.
                    def stream_lines():
                        last_content=time.monotonic()
                        for frame in response:
                            before=len(raw)
                            yield frame
                            if any(text.strip() for text in raw[before:]):
                                last_content=time.monotonic()
                            elif time.monotonic()-last_content>=self.socket_idle_timeout_seconds:
                                if finish or refusals:return
                                raise TimeoutError('等待有效流式正文超时。')
                    for line in stream_lines():
                        s=line.decode('utf-8',errors='replace');wire.append(s);contents=[]
                        try:
                            # A blank line terminates the event. Retain that
                            # separator in the evidence before releasing it.
                            if done and not s.strip():break
                            if not s.startswith('data:'):continue
                            data=s[5:].strip()
                            if data=='[DONE]':done=True;continue
                            if not data:continue
                            obj=json.loads(data)
                            response_id=obj.get('id')
                            if isinstance(response_id,str) and response_id and response_id not in response_ids and len(response_ids)<16:response_ids.append(clean(response_id)[:256])
                            if obj.get('usage'):usage=clean_value(obj['usage']);emit('usage',{'usage':usage})
                            if obj.get('error'):
                                failure=ProviderFailure('模型表示不能按原文处理，已保留回执。' if explicit_content_restriction(obj) else '上游返回错误，原始回执已保留。')
                                upstream=obj.get('error') if isinstance(obj.get('error'),dict) else {}
                                failure.artifacts={'diagnostic':{'upstream_error':clean_value({k:upstream[k] for k in ('type','code','message','param') if k in upstream})}}
                                tag=provider_state.classify_error(obj)
                                if tag:failure.artifacts['diagnostic']['category']=tag
                                elif 'the upstream stream ended before the response was complete' in str(upstream.get('message','')).lower():
                                    failure.unknown=True
                                    failure.args=('上游流未完整结束；结果待确认，已保留回执。',)
                                    failure.artifacts['diagnostic']['category']='incomplete_stream'
                                raise failure
                            choices=obj.get('choices')
                            # Several compatible gateways send null on a heartbeat or usage frame.
                            if choices is None:continue
                            if not isinstance(choices,list) or any(not isinstance(choice,dict) for choice in choices):
                                raise ProviderFailure('接口返回了无效的流式选择列表；原回执已保留。',unknown=True)
                            for choice in choices:
                                delta=choice.get('delta')
                                if delta is None:delta={}
                                if not isinstance(delta,dict):
                                    raise ProviderFailure('接口返回了无效的流式内容；原回执已保留。',unknown=True)
                                refusal=delta.get('refusal')
                                if isinstance(refusal,str) and refusal:refusals.append(refusal)
                                text=delta.get('content') or ''
                                if text:
                                    raw.append(text);contents.append(text)
                                    if loop_detector and loop_detector.feed(text):
                                        failure=ProviderFailure('上游重复输出同一地点范围，已结束本次接收并保留回执。')
                                        failure.artifacts={'diagnostic':{'category':'catalog_repetition'}}
                                        raise failure
                                    if first_content_at is None:first_content_at=time.monotonic()
                                if choice.get('finish_reason'):finish=choice['finish_reason']
                        finally:
                            batch.append(clean(s),clean(''.join(contents)))
                    batch.flush()
                    if finish=='content_filter' or refusals:
                        failure=ProviderFailure('模型表示不能按原文处理，已保留回执。')
                        failure.artifacts={'diagnostic':{'category':'content_restriction','finish_reason':finish,'refusal':clean(''.join(refusals))}}
                        raise failure
                    if finish=='length':
                        failure=ProviderFailure('上游输出被截断：length')
                        failure.artifacts={'diagnostic':{'category':'output_truncated','finish_reason':'length'}}
                        raise failure
                    if not(done or finish=='stop'):
                        failure=ProviderFailure('连接结束但流未收到完成标记，结果待确认。',unknown=True)
                        failure.artifacts={'diagnostic':{'category':'incomplete_stream','phase':phase}}
                        raise failure
                else:
                    s=response.read().decode('utf-8');wire.append(s);emit('wire_chunk',{'text':clean(s)});obj=json.loads(s)
                    usage=clean_value(obj.get('usage') or {});emit('usage',{'usage':usage})
                    if obj.get('error'):
                        failure=ProviderFailure('模型表示不能按原文处理，已保留回执。' if explicit_content_restriction(obj) else '上游返回错误。',raw=s,usage=usage)
                        tag=provider_state.classify_error(obj)
                        upstream=obj.get('error') if isinstance(obj.get('error'),dict) else {}
                        diagnostic={'upstream_error':clean_value({k:upstream[k] for k in ('type','code','message','param') if k in upstream})}
                        if tag:diagnostic['category']=tag
                        failure.artifacts={'diagnostic':diagnostic}
                        raise failure
                    choice=obj['choices'][0];message=choice.get('message') or {};refusal=message.get('refusal')
                    if choice.get('finish_reason')=='content_filter' or (isinstance(refusal,str) and refusal):
                        failure=ProviderFailure('模型表示不能按原文处理，已保留回执。')
                        failure.artifacts={'diagnostic':{'category':'content_restriction','finish_reason':choice.get('finish_reason'),'refusal':clean(refusal or '')}}
                        raise failure
                    raw.append(message.get('content') or '');emit('content_chunk',{'text':clean(raw[-1])})
                    usage=clean_value(obj.get('usage') or {});emit('usage',{'usage':usage})
                    if choice.get('finish_reason')=='length':
                        failure=ProviderFailure('上游输出被截断：length')
                        failure.artifacts={'diagnostic':{'category':'output_truncated','finish_reason':'length'}}
                        raise failure
                    if choice.get('finish_reason') not in (None,'stop'):raise ProviderFailure('上游输出未完整完成。')
            raw_content=''.join(raw)
            wardrobe_problem={}
            restored_content=wardrobe_scene_slots.restore(request,slot_result(request,clean(raw_content)),problem=wardrobe_problem)
            restored_content=catalog_sparse.canonical(frozen_request,restored_content)
            result={'raw':restore(frozen_request,restored_content),'usage':redact(usage),'artifacts':{'transport_raw':clean(''.join(wire)),'provider':'configured','streamed':'text/event-stream' in content_type,'output_limit':max_tokens,'output_limit_source':'manual_test' if options.get('max_tokens') else output_source,
                'response_ids':response_ids,'header_request_id':header_request_id,
                'stream_metrics':{'transport_lines':batch.lines,'journal_batches':batch.batches,'journal_seconds':round(batch.persistence_seconds,4),'elapsed_seconds':round(time.monotonic()-began,4),'first_content_seconds':round(first_content_at-began,4) if first_content_at is not None else None}}}
            if wardrobe_problem:result['artifacts']['wardrobe_wire_issue']=wardrobe_problem
            from .catalog_wire_audit import audit
            # Report the actual wire contract separately from local business checks.
            observation=audit(body.get('response_format'),raw_content)
            if observation:
                result['artifacts']['wire_schema_audit']=observation
                local=request.get('response_format')
                if local is not body.get('response_format'):
                    result['artifacts']['local_schema_audit']=audit(local,raw_content)
            emit('terminal',result);return result
        except Exception as exc:
            stack=clean(_diagnostic_stack(exc))[-8192:]
            batch.flush()
            original=exc;http_status=None;decoded=None
            if isinstance(exc,urllib.error.HTTPError):
                http_status=exc.code
                restriction=False
                try:
                    s=exc.read().decode('utf-8',errors='replace');wire.append(s);emit('wire_chunk',{'text':clean(s)})
                    try:
                        decoded=json.loads(s);usage=clean_value(decoded.get('usage') or {});restriction=explicit_content_restriction(decoded);emit('usage',{'usage':usage})
                    except Exception:pass
                except Exception:pass
                exc=ProviderFailure('上游返回HTTP错误，回执已保留；没有自动重试。',raw=clean(''.join(wire)),usage=usage)
                if restriction:
                    exc.args=('模型表示不能按原文处理，已保留回执。',)
                    exc.artifacts={'diagnostic':{'category':'content_restriction','http_status':http_status}}
            failure=exc if isinstance(exc,ProviderFailure) else ProviderFailure('请求结果不确定；没有自动重试。',unknown=started)
            reason=original.reason if isinstance(original,urllib.error.URLError) and http_status is None else original
            account=provider_state.classify_error(decoded if decoded is not None else ''.join(wire),http_status) if http_status is not None else None
            if account:
                category=account
                failure.artifacts.setdefault('diagnostic',{})['category']=category
            elif _schema_rejection(http_status,decoded):category='response_schema_rejected'
            elif http_status is not None:category='http_error'
            elif isinstance(reason,(TimeoutError,socket.timeout)):category='timeout'
            elif isinstance(original,json.JSONDecodeError):category='invalid_json'
            elif isinstance(reason,(ConnectionError,EOFError,OSError)):category='connection_error'
            elif isinstance(original,ProviderFailure):category='provider_error'
            else:category='unexpected_error'
            # Before the loader returns there is no key to match against its
            # exception text. A loader can include arbitrary unlabelled secrets.
            message='[REDACTED: configuration loader exception detail]' if loading_configuration else clean(str(reason))[:512]
            diagnostic={'category':category,'phase':phase,'exception_type':type(reason).__name__,'exception_message':message, 'http_status':http_status if http_status is not None else response_status,'dispatch_started':started,'request_sent':started,'partial_content_chars':sum(map(len,raw)),'response_ids':response_ids,'header_request_id':header_request_id,'socket_idle_timeout_seconds':self.socket_idle_timeout_seconds,'elapsed_seconds':round(time.monotonic()-began,3)}
            if (phase == 'connect_or_wait_headers' and started and not raw and not wire and
                    response_status is None and http_status is None and _initial_tls_eof(reason)):
                diagnostic.update(phase='tls_handshake', request_sent=False)
                failure.unknown=False
            prior=failure.artifacts.get('diagnostic') or {};diagnostic.update(prior)
            if diagnostic['category'] in (provider_state.QUOTA,provider_state.AUTH):
                category=diagnostic['category']
                failure.unknown=False
            diagnostic['traceback']=stack
            if phase=='prepare':diagnostic['prepare_stage']=prepare_stage
            from .transient_retry import temporary_service_error
            if temporary_service_error(diagnostic):
                diagnostic['category']='upstream_unavailable'
                failure.args=('上游模型服务暂时不可用；原回执已保留。',)
                category='provider_error'
            labels={'content_restriction':'模型表示不能按原文处理','timeout':'接口等待超时','invalid_json':'接口返回了无法解析的数据','connection_error':'接口连接中断','http_error':'接口返回 HTTP 错误','incomplete_stream':'接口流未完整结束','unexpected_error':'接口处理异常','quota_exhausted':'接口额度已耗尽，请补充额度后继续','authentication_or_permission':'接口鉴权或权限失败，请检查配置后继续'}
            if diagnostic['category']=='response_schema_rejected':
                field='（uniqueItems）' if 'uniqueItems' in str(decoded['error'].get('message')) else ''
                failure.args=(f"接口拒绝了工作台的输出格式{field}，HTTP {http_status}。原回执已保留，未自动重发。",)
            elif diagnostic.get('phase')=='tls_handshake' and diagnostic.get('request_sent') is False:
                failure.args=('建立加密连接时被断开，文本请求尚未发出。',)
            elif category=='unexpected_error' and diagnostic.get('phase')=='prepare' and not started:
                failure.args=(f"本地请求组装异常（{diagnostic['exception_type']}），未发送API；已保留诊断。",)
            elif category!='provider_error':failure.args=(labels.get(diagnostic['category'],'接口处理异常')+'；已保留回执，请查看任务状态。',)
            if diagnostic['category']=='content_restriction':
                from .content_review import filter_hits, notice
                diagnostic['filter_hits']=filter_hits(''.join(wire))
                failure.args=(notice(diagnostic),)
            retained=clean(''.join(raw)) or clean(failure.raw)
            # The same malformed request that broke encoding must not mask its
            # original diagnostic when there is no response yet to decode.
            failure.raw=restore(frozen_request,retained) if restore and retained else retained
            failure.usage=clean_value(usage or failure.usage);failure.artifacts={'transport_raw':clean(''.join(wire)),**clean_value(failure.artifacts)}
            failure.artifacts['diagnostic']=diagnostic
            raise failure from None

class ManagedProvider(RealProvider):
    execution_policy='managed'
    def __init__(self,profile_loader=None,public_profile_loader=None,fixture_delay=0):
        super().__init__(profile_loader,public_profile_loader)
    def profile(self):
        if not self.public_profile_loader:return {'configured':False,'mode':'real','model':None}
        return self.public_profile_loader()
    def dispatch(self,request,event_sink=None):
        mode=request.get('_provider_identity',{}).get('mode')
        if mode=='fixture':raise ProviderFailure('正式后台不执行历史模拟任务；未发送，也未转换为收费请求。',needs_action=True)
        if mode!='real':raise ProviderFailure('冻结的执行模式或配置无效；未发送。',needs_action=True)
        return super().dispatch(request,event_sink)

def make_provider(mode='fixture',loader=None,public_loader=None,fixture_delay=0):
    if mode=='fixture':return FixtureProvider(fixture_delay)
    if mode in ('configured','real'):return RealProvider(loader,public_loader)
    if mode=='managed':return ManagedProvider(loader,public_loader,fixture_delay)
    raise ValueError('Unknown provider mode')
