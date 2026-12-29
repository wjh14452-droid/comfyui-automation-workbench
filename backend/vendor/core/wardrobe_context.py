"""Compact locked wardrobe metadata; semantic choices belong to the model."""
import json
import re

RULES = """Choose wardrobe automatically: explicit current scene costume first; otherwise preserve the previous segment's LOOK while scene/time continuity holds; otherwise use the plot-phase LOOK. Determine phases from plot events/identity/lifestyle, never equal episode thirds. Flashbacks use their story time. Wetness, blood, damage, dirt and removing an outer layer are states of the SAME LOOK ID. Describe a source-grounded clothing action or transient visible change only in the English shot.video_direction where it happens; never add a separate clothing-description step to the continuity prose or repeat a static outfit description. Bind the chosen LOOK ID in asset_bindings when that person is visible in a shot. Keep off-screen wardrobe continuity in end_state.wardrobe_bindings without adding an unused image binding; visible_asset_ids must accurately list every visible locked reference. In end_state.wardrobe_bindings, look_id must resolve to a supplied LOOK asset; never use LOCATION or PROP IDs as wardrobe. Never use a different outfit as fallback. Save end_state.wardrobe_bindings as [{look_id,state,reason}] for internal next-segment LOOK selection; do not create end_state.wardrobe free text. The caller fills internal character_id from the LOOK relationship. Only use supplied locked LOOK, LOC and PROP IDs. For legacy LOOKs without usage metadata, decide from the supplied current window and prior wardrobe state; do not invent a global phase boundary or request the entire script."""

USAGE_RULES = """For every LOOK also return usage_rules: {phases:[early|middle|late|special],episode_ids:[],start_event:"",end_event:"",special_trigger:"",evidence_paragraph_ids:[]}. Use concise plot-event boundaries from supplied summaries/evidence, not equal thirds. Only real supplied paragraph IDs. Unknown boundaries stay empty; never invent evidence. Keep phase_usage as a list of strings for compatibility."""


def look_reference_only_enabled(context):
    """Derive the new policy from the frozen Skill, never from model output."""
    from v2_shot_prompt import H3_LOOK_REFERENCE_ONLY_TOKEN, H3_LOOK_REFERENCE_ONLY_VERSION
    key = 'look_reference_only_version'
    if key in context:
        if type(context[key]) is not int or context[key] != H3_LOOK_REFERENCE_ONLY_VERSION:
            raise ValueError('Unsupported caller LOOK-reference-only version')
        return True
    skill = context.get('storyboard_skill') or context.get('skill') or ''
    if isinstance(skill, dict):
        skill = skill.get('content', '')
    return isinstance(skill, str) and H3_LOOK_REFERENCE_ONLY_TOKEN in skill


def look_reference_only_request(system, payload, context):
    """Append one versioned rule after all prompt/codec adapters; legacy is exact."""
    if not look_reference_only_enabled(context):
        return system, payload
    from v2_shot_prompt import H3_LOOK_REFERENCE_ONLY_RULE, H3_LOOK_REFERENCE_ONLY_VERSION
    system += ('\nCALLER-FROZEN LOOK REFERENCE ONLY CONTRACT v1 takes precedence over older '
               'blanket wardrobe prose rules and conflicting Skill examples.\n'
               + H3_LOOK_REFERENCE_ONLY_RULE
               + '\nApply this to ALL fields: Chinese shot.description, English shot.video_direction, '
               'scene_base_description, summary, all continuity/end-state visual prose, '
               'end_state.h3_director.summary and wardrobe_bindings.state/reason. '
               'A clothing reference bound to a visible person supplies that person\'s static '
               'garment type, color, style, fabric, cut, pattern, shoes and accessories; '
               'do not re-describe them anywhere. Pending image generation or approval never '
               'permits static clothing prose for any person assigned a LOOK ID. '
               'For an unbound person, source-grounded '
               'clothing prose is permitted where needed; do not fabricate a LOOK or outfit fact. '
               'Do not classify a source-required clothing action or transient condition as a '
               'static appearance violation. Preserve its source-grounded action/state in the '
               'shot where it occurs, and use concise continuity state tags as needed. '
               'Keep exact source dialogue and required physical in-world writing unchanged '
               'even when their words refer to clothing. During audit, identify actual violations '
               'without rewriting the segment; during repair, remove only unsupported/static '
               'appearance prose for bound people and preserve valid unbound details, source '
               'actions, dialogue, timing, identities and LOOK IDs. The version marker is '
               'caller metadata; do not invent it as an AI content decision.\n')
    return system, {**payload, 'look_reference_only_version': H3_LOOK_REFERENCE_ONLY_VERSION}


def bind_look_reference_only(segment, context):
    """Attach caller policy to a derived copy; preserve the original response."""
    if not isinstance(segment, dict) or not isinstance(segment.get('end_state'), dict):
        return segment
    key = '_look_reference_only_version'
    state = segment['end_state']
    if look_reference_only_enabled(context):
        from v2_shot_prompt import H3_LOOK_REFERENCE_ONLY_VERSION
        return {**segment, 'end_state': {**state, key: H3_LOOK_REFERENCE_ONLY_VERSION}}
    if key not in state:
        return segment
    # A model cannot self-enable a new video compiler contract for an old Skill.
    state = dict(state)
    state.pop(key)
    return {**segment, 'end_state': state}

# These checks reject unusable image instructions and provenance contradictions.
# They do not decide whether a costume is faithful to the story; that remains
# the model's job, with description_origin recording its source judgment.
_GARMENT = re.compile(
    r'(?:连体衣|衬衫|T恤|卫衣|毛衣|针织衫|外套|大衣|风衣|夹克|西装|马甲|背心|连衣裙|半身裙|长裙|短裙|'
    r'裤|牛仔|短裤|长袍|袍|礼服|婚纱|制服|斗篷|披风|鞋|靴|上衣|旗袍|汉服|长衫|短衫|袄|盔甲|铠甲|'
    r'\b(?:shirt|tee|t-shirt|hoodie|sweater|cardigan|coat|jacket|blazer|suit|vest|waistcoat|'
    r'dress|gown|skirt|trousers|pants|jeans|shorts|robe|uniform|cape|cloak|shoes?|boots?|'
    r'blouse|tunic|qipao|cheongsam|changpao|changshan|kimono|hanfu|tuxedo|sari|kurta|'
    r'mantle|armou?r|onesies?|bodysuits?|rompers?|sleepsuits?)\b)', re.I)
_VISUAL_DETAIL = re.compile(
    r'(?:红|橙|黄|绿|蓝|紫|黑|白|灰|棕|褐|金|银|米色|卡其|藏青|深色|浅色|'
    r'棉|麻|丝|绸|羊毛|皮革|牛仔|绒|纱|蕾丝|格纹|条纹|印花|刺绣|'
    r'宽松|修身|收腰|高领|翻领|短袖|长袖|无袖|双排扣|单排扣|破洞|褶皱|'
    r'婚礼|婚纱|三件套|校服|军装|'
    r'\b(?:red|orange|yellow|green|blue|purple|black|white|gray|grey|brown|navy|beige|'
    r'cream|gold|silver|charcoal|ivory|olive|burgundy|tan|rust|dark|light|pale|muted|'
    r'cotton|linen|silk|wool|leather|denim|velvet|lace|'
    r'plaid|striped?|floral|embroider\w*|fitted|tailored|loose|oversized|high-neck|'
    r'sleeveless|short-sleeved|long-sleeved|double-breasted|single-breasted|pleated|'
    r'wedding|school|military|three-piece|two-piece)\b)', re.I)
_SOURCE_CAVEAT = re.compile(
    r'(?:未.{0,18}(?:提供|写明|说明|描述|确定|证实|明确)|没有.{0,18}(?:服装|衣着|造型|细节|设定)|'
    r'无.{0,10}(?:具体|明确).{0,10}(?:服装|衣着|造型|细节)|'
    r'不(?:可|能|应).{0,16}(?:当作|视为).{0,10}(?:既定|原始)|'
    r'\b(?:unspecified|unknown|undocumented|not specified|not provided|not described|'
    r'not established|not confirmed|no (?:specific |concrete )?(?:clothing|wardrobe|costume|outfit|garment) '
    r'(?:detail|description|information|evidence)|source (?:does not|doesn\'t) (?:specify|describe))\b)', re.I)

_GARMENT_NEGATION = re.compile(
    r"(?:\b(?:no|without|not\s+(?:a|an)|not\s+wearing|not\s+dressed\s+in|"
    r"(?:does|do|did)\s+not\s+wear|(?:doesn|don|didn)['’]t\s+wear)\s+"
    r'(?:(?!(?:changing|change|altering|alter|modifying|modify|keeping|keep|retaining|retain|'
    r'preserving|preserve|removing|remove|wear|wearing|wears|worn|dressed|but|and|with|instead)\b)'
    r'[a-z][a-z-]*\s+){0,8}|'
    r'(?:没有\s*穿(?:着)?|没有|未穿|没穿|不穿|无)\s*'
    r'(?:(?!改变|更换|变化|调整|修改|但|穿着|身着)[^。；，;,.！？\n]){0,16})$', re.I)

_INFANT_COVERING = re.compile(r'(?<![\w-])(?:swaddles?|receiving[ -]cloths?)(?![\w-])', re.I)
_INFANT_IMAGE_INSTRUCTION = re.compile(
    r'^\s*full[ -]person image instruction for\s+(?:an?\s+)?(?:infant|newborn|baby)'
    r'[^:\n]{0,80}[:—]\s*', re.I)
_INFANT_WEARER = re.compile(
    r'^(?:full[ -]body (?:image|portrait) of |(?:image|portrait) of )?'
    r'(?:a |an |the )?(?:newborn(?: baby)?|infant|baby)(?![\w\x27\u2019-])'
    r'(?:\s+(?:girl|boy))?'
    r'(?:\s+(?:[\u3400-\u9fff]{1,20}|(?-i:[A-Z][a-z]{1,30}(?: [A-Z][a-z]{1,30})?)))?'
    r'\s+(?:wearing|dressed in|wrapped (?:snugly )?in|swaddled in|in)\s+'
    r'(?:(?:a|an|the|plain|simple|soft|snug|clean|intact|colored|newborn|infant|baby|'
    + _VISUAL_DETAIL.pattern + r')[ -]+){0,12}$', re.I)
_INFANT_WRAPPED_SUBJECT = re.compile(
    r'\b(?:newborn(?: baby)?|infant|baby)\b.{0,100}\b(?:wrapped|swaddled)\b', re.I)
_INFANT_NEGATED_WRAPPING = re.compile(
    r'\b(?:not|never|without|no longer)\s+(?:being\s+)?(?:wrapped|swaddled)\b', re.I)


def _positive_garment(description):
    """Recognize an explicit garment unless a direct bounded negation governs it."""
    ordinary = any(not _GARMENT_NEGATION.search(description[max(0, match.start() - 120):match.start()])
                   for match in _GARMENT.finditer(description))
    if ordinary:
        return True
    # These covering nouns count only for an explicitly stated infant wearer.
    # A baby mentioned as an object, a background cloth or generic wrap is not
    # a concrete outfit for the LOOK's subject. Source/form checks stay separate.
    for match in _INFANT_COVERING.finditer(description):
        prefix = description[:match.start()]
        if _GARMENT_NEGATION.search(prefix[max(0, len(prefix) - 120):]):
            continue
        if _INFANT_WEARER.fullmatch(prefix.strip() + ' '):
            return True
        instruction = _INFANT_IMAGE_INSTRUCTION.match(description)
        if instruction and match.start() > instruction.end():
            subject_state = description[instruction.end():match.start()]
            if (_INFANT_WRAPPED_SUBJECT.search(subject_state)
                    and not _INFANT_NEGATED_WRAPPING.search(subject_state)):
                return True
    return False


def compact_registry(assets):
    from identity_age_form_policy import is_inactive_definition,infant_form_reference
    rows=[]
    for asset in assets:
        if is_inactive_definition(asset):continue
        definition=asset.get('definition') or {}
        if isinstance(definition,str): definition=json.loads(definition)
        row={k:asset.get(k) for k in ('asset_id','asset_type','name','parent_asset_id')}
        row['aliases']=definition.get('aliases',[])
        if asset['asset_type']=='LOOK':
            row.update(wardrobe_base=definition.get('wardrobe_base',''),
                       look_slot=definition.get('look_slot',''),
                       phase_usage=definition.get('phase_usage',[]),
                       usage_rules=definition.get('usage_rules',{}))
            row['legacy_description']=definition.get('description','')
            form=infant_form_reference(asset)
            if form:row['age_form_reference']=dict(form)
            # Image-generation instructions are internal; storyboard receives
            # stable LOOK metadata and its eventual approved whole-person image.
        if asset['asset_type']=='LOCATION':
            row['description']=definition.get('description',asset.get('description',''))
        rows.append(row)
    return rows


def unassigned_design(asset):
    """Read only the new caller-derived availability tag; legacy empty use is unchanged."""
    if not isinstance(asset,dict) or asset.get('asset_type')!='LOOK':return False
    value=asset.get('definition') or {}
    if isinstance(value,str):
        try:value=json.loads(value)
        except (ValueError,TypeError):return False
    if not isinstance(value,dict):return False
    usage=value.get('usage_rules')
    if not isinstance(usage,dict) or usage.get('asset_quantity_policy') not in {'PHASED_DAILY_AND_SOURCE_SPECIAL_V1','EPISODE_THIRDS_DAILY_AND_SOURCE_SPECIAL_V1'}:return False
    if usage.get('assignment_status') not in {'ASSIGNED','UNASSIGNED_DESIGN'}:
        raise ValueError('Frozen wardrobe design availability is invalid')
    if not re.fullmatch('[0-9a-f]{64}',str(usage.get('asset_quantity_snapshot_sha256') or '')):
        raise ValueError('Frozen wardrobe design source identity is missing')
    if usage.get('planned_look_slot')!=value.get('look_slot'):
        raise ValueError('Frozen wardrobe design slot identity differs')
    return usage['assignment_status']=='UNASSIGNED_DESIGN'


def unassigned_design_ids(assets):
    return [a['asset_id'] for a in assets if unassigned_design(a)]

def storyboard_registry(assets, *, identity_contract=False):
    """Only renderable references and scheduling metadata may enter storyboard AI."""
    rows=[]
    from identity_age_form_policy import is_inactive_definition,infant_form_reference
    names={a.get('asset_id'):a.get('name','') for a in assets if a.get('asset_type')=='CHARACTER'}
    for asset in assets:
        if unassigned_design(asset):continue
        if is_inactive_definition(asset):continue
        kind=asset.get('asset_type')
        if kind not in {'LOOK','LOCATION','PROP','VEHICLE'}:
            continue
        definition=asset.get('definition') or {}
        if isinstance(definition,str): definition=json.loads(definition)
        row={'asset_id':asset['asset_id'],'asset_type':kind,'name':asset.get('name',''),
             'aliases':definition.get('aliases',[])}
        if kind=='LOOK':
            row.update(character_name=names.get(asset.get('parent_asset_id'),'') or definition.get('character_name',''),
                       wardrobe_base=definition.get('wardrobe_base',''),
                       look_slot=definition.get('look_slot',''),
                       phase_usage=definition.get('phase_usage',[]),
                       usage_rules=definition.get('usage_rules',{}))
            form=infant_form_reference(asset)
            if form:row['age_form_reference']=dict(form)
        elif kind=='LOCATION':
            row['description']=definition.get('description',asset.get('description',''))
        rows.append(row)
    if identity_contract:
        from storyboard_visible_identity_contract import project_registry
        return project_registry(assets, rows)
    return rows

def storyboard_context(context):
    """Filter full registry and face-only continuity IDs before an AI request."""
    result=dict(context)
    if 'global_asset_registry' in result:
        from storyboard_visible_identity_contract import enabled as identity_enabled
        result['global_asset_registry']=storyboard_registry(result['global_asset_registry'],
                                                           identity_contract=identity_enabled(context))
        forms=[row for row in result['global_asset_registry'] if row.get('age_form_reference')]
        if forms:
            result['identity_age_form_contract']=1
            result['age_form_rules']='A canonical person may have an infant flashback form. Its supplied infant LOOK is the only infant swaddle; use its own pictured newborn face, never the adult face or adult WAV. Infant sound is non-speech crying/breathing only. Choose the source age form for this scene, and never carry an infant LOOK into later adult scenes as a wardrobe fallback. Inactive aliases and retained designs cannot be bound.'
    for key in ('previous_end_state','video_segment'):
        value=result.get(key)
        if isinstance(value,dict):
            value=dict(value)
            if key=='video_segment':
                state=value.get('end_state')
                if isinstance(state,dict):value['end_state']=storyboard_end_state(state)
            else:value=storyboard_end_state(value)
            result[key]=value
    return result

def storyboard_end_state(state):
    state=dict(state)
    state.pop('wardrobe',None)
    bindings=state.get('wardrobe_bindings')
    if isinstance(bindings,list):
        state['wardrobe_bindings']=[{k:v for k,v in item.items() if k!='character_id'} if isinstance(item,dict) else item for item in bindings]
    return state

def validate_usage(usage, evidence):
    if usage is None: return  # Legacy saved definitions remain usable.
    if not isinstance(usage,dict): raise ValueError('LOOK usage_rules must be an object')
    for key in ('phases','episode_ids','evidence_paragraph_ids'):
        values=usage.get(key,[])
        if not isinstance(values,list) or any(not isinstance(x,str) for x in values):
            raise ValueError('LOOK usage_rules list invalid: '+key)
    if set(usage.get('evidence_paragraph_ids',[]))-set(evidence):
        raise ValueError('LOOK usage evidence references unknown paragraphs')
    for key in ('start_event','end_event','special_trigger'):
        if not isinstance(usage.get(key,''),str): raise ValueError('LOOK usage event must be text')


VIDEO_SUBJECT_RULES = """These reference-binding and setting requirements take precedence over conflicting Skill wording. A LOOK is a complete dressed PERSON reference, including face, hair, body and costume, never a clothing-only subject. Bind only the chosen LOOK for that person; never bind its face portrait. In canonical_video_prompt use the LOOK ID as the acting person. Every segment must bind 1 to 6 applicable locked image assets; six is only the maximum, so never add unrelated assets to fill slots. If no applicable asset exists, do not fabricate a binding; the segment must remain blocked until a suitable reference is supplied. Every segment must explicitly establish its setting in canonical_video_prompt: location/interior-or-exterior, relevant environment, time/lighting when supported, and character spatial relationships. Bind the matching LOCATION ID for every location, including one-off settings; if missing, report it for catalog completion. When the caller supplies scene_location_bindings, it maps source-local scene_instance_key values to exact evidence-matched LOCATION IDs: include every mapped ID in visible_asset_ids for every shot in that scene and in the segment asset_bindings union. Keep those IDs during repairs; do not replace them with prose or a different location ID. Never rely only on 'same as previous shot'. Keep scene changes explicit at their shot boundary; do not apply the final scene to the whole segment. Save the ending setting in end_state.scene_context for continuity. Use only current script evidence, relevant location descriptions and previous end state; do not invent plot-significant geography or request the whole script."""
RULES += '\n' + VIDEO_SUBJECT_RULES


def video_bindings(bindings, assets):
    """Return renderable video references, preferring a dressed LOOK over its face base.

    CHARACTER is an upstream identity source used to create LOOK images.  Once a
    segment binds any LOOK for that character, the face portrait must never be
    sent to the video provider as another picture.  A single LOOK also provides
    an unambiguous replacement for legacy CHARACTER tokens in prompt text.
    """
    by_id={a['asset_id']:a for a in assets}; choices={}
    for key in bindings:
        asset=by_id.get(key,{})
        if asset.get('asset_type')=='LOOK' and asset.get('parent_asset_id'):
            choices.setdefault(asset['parent_asset_id'],[]).append(key)
    aliases={parent:ids[0] for parent,ids in choices.items() if len(ids)==1 and parent in bindings}
    dressed_parents=set(choices)
    return [key for key in bindings if key not in dressed_parents], aliases


def episode_wardrobe_schedule(context):
    '''Project saved new-policy assignments; never infer phases or edit assets.'''
    assets=context.get('global_asset_registry',[])
    episode=context.get('episode_id')
    def definition(asset):
        value=asset.get('definition') or {}
        if isinstance(value,str):value=json.loads(value)
        return value if isinstance(value,dict) else {}
    parents={a.get('asset_id'):definition(a) for a in assets if a.get('asset_type')=='CHARACTER'}
    defaults=[];specials=[];continuities=[];support=[];new_policy=False
    from storyboard_cast_image_planning import marker as cast_plan_marker
    support_enabled=cast_plan_marker(context)
    for asset in assets:
        if asset.get('asset_type')!='LOOK':continue
        value=definition(asset);usage=value.get('usage_rules') or {}
        if not isinstance(usage,dict) or usage.get('asset_quantity_policy')!='EPISODE_THIRDS_DAILY_AND_SOURCE_SPECIAL_V1':continue
        mode=usage.get('wardrobe_quantity_mode')
        if mode=='EXPLICIT_PROJECT_COUNTS':continue
        if mode!='PHASED_DAILY_SOURCE_SPECIAL':raise ValueError('Saved wardrobe schedule is missing its frozen quantity mode')
        new_policy=True
        claim=usage.get('source_continuity_claim')
        if unassigned_design(asset):
            if claim is not None:raise ValueError('An unassigned design cannot acquire source continuity usage')
            continue
        episodes=usage.get('episode_ids')
        if not isinstance(episodes,list) or any(not isinstance(x,str) for x in episodes):
            raise ValueError('Saved wardrobe schedule has invalid episode assignments')
        row={'character_id':asset.get('parent_asset_id'),'look_id':asset['asset_id'],
             'phase':usage.get('wardrobe_plan_phase')}
        kind=usage.get('wardrobe_plan_reason_kind')
        if claim is not None:
            if (kind!='USER_PHASE_DESIGN' or not episodes
                    or parents.get(asset.get('parent_asset_id'),{}).get('role_tier')!='LEAD'
                    or not isinstance(claim,dict)
                    or claim.get('policy')!='APPROVED_SOURCE_CONTINUITY_V1'
                    or claim.get('asset_quantity_snapshot_sha256')!=usage.get('asset_quantity_snapshot_sha256')
                    or claim.get('planned_look_slot')!=usage.get('planned_look_slot')):
                raise ValueError('Saved source continuity is outside its approved daily design')
            def ids(key):
                values=claim.get(key)
                if (not isinstance(values,list) or not values
                        or any(not isinstance(x,str) or not x for x in values)
                        or len(values)!=len(set(values))):
                    raise ValueError('Saved source continuity has invalid '+key)
                return values
            additional=ids('additional_episode_ids');refs=ids('source_paragraph_ids');events=ids('event_ids')
            reported=ids('reported_episode_ids')
            if (set(additional)&set(episodes) or set(reported)!=set(episodes)|set(additional)
                    or {x.split(':',1)[0] for x in refs}!=set(additional)
                    or any(':' not in x or not x.split(':',1)[1] for x in refs)):
                raise ValueError('Saved source continuity differs from its exact additional source episodes')
            if episode in additional:
                continuities.append({**row,'source_paragraph_ids':[x for x in refs if x.split(':',1)[0]==episode],
                                     'event_ids':events})
        if episode not in episodes:continue
        if kind=='SPECIAL_OCCASION':
            specials.append({**row,'source_paragraph_ids':usage.get('wardrobe_event_source_paragraph_ids',[]),
                             'event_ids':usage.get('wardrobe_event_ids',[]),
                             'start_event':usage.get('start_event',''),'end_event':usage.get('end_event',''),
                             'special_trigger':usage.get('special_trigger','')})
        elif kind=='USER_PHASE_DESIGN' and parents.get(asset.get('parent_asset_id'),{}).get('role_tier')=='LEAD':
            defaults.append(row)
        elif support_enabled and kind in ('BASE','USER_DESIGN','USER_PHASE_DESIGN') and parents.get(asset.get('parent_asset_id'),{}).get('role_tier') in ('ORDINARY','IMPORTANT'):
            support.append({**row,'episode_ids':list(episodes),'source_paragraph_ids':list(usage.get('evidence_paragraph_ids',[])),
                'start_event':usage.get('start_event',''),'end_event':usage.get('end_event',''),'special_trigger':usage.get('special_trigger','')})
    if not new_policy:return None
    if not isinstance(episode,str) or not episode:raise ValueError('Current episode is required for saved wardrobe assignments')
    ids=[x['character_id'] for x in defaults]
    if len(ids)!=len(set(ids)):raise ValueError('A lead has conflicting daily wardrobe assignments for this episode')
    result={'episode_id':episode,'daily_defaults':defaults,'special_candidates':specials}
    if continuities:result['source_continuity_candidates']=continuities
    if support:result['support_assignments']=support
    return result


EPISODE_WARDROBE_RULE='''CALLER-FROZEN EPISODE WARDROBE SCHEDULE v1: for these new-policy LOOKs,
the saved episode_wardrobe_schedule overrides older instructions to infer default phase
boundaries from plot events. Daily designs use the user's balanced ordered-episode thirds
(30 episodes: 1-10 EARLY, 11-20 MIDDLE, 21-30 LATE). Use the exact daily default LOOK for
this episode. A special LOOK is only an actual source-supported occasion override within
its cited episode/scene/paragraph interval, never for an entire episode merely because
that episode contains one special event. After that occasion return to the matching daily
default. Keep a source-explicit same-clothing continuous scene consistent at an episode
boundary; do not invent an on-screen change just to meet a design boundary. Only source
events authorize changing clothes within a scene. Preserve the supplied LOOK IDs and
owners, including existing non-lead/explicit project settings. These are wardrobe use
assignments, not new actions or dialogue.'''


EPISODE_WARDROBE_CONTINUITY_RULE="""APPROVED SOURCE CONTINUITY CANDIDATES v1: the optional
source_continuity_candidates retain a previously worn LOOK only for its exact cited original
paragraphs/continuous scene. They do not extend its default episode-third assignment or
replace this episode's daily default throughout the episode. Match the actual source and
saved previous end state; never invent a change at an episode boundary. A source-explicit
new outfit/change ends that earlier continuity. Special-occasion candidates remain bounded
to their own actual source event. Keep the same person and the exact supplied LOOK owner;
do not turn these metadata into actions, spoken dialogue or on-screen text."""
