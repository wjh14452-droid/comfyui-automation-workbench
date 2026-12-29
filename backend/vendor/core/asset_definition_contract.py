"""Versioned, compact model instructions for character and outfit definitions.

The template is a JSON shape example, not a source interpretation. Every angle
bracket placeholder must be replaced from supplied evidence or an explicitly
labelled model design suggestion. This module never selects identities, genders,
outfit counts, plot phases or special occasions.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence


ASSET_DEFINITION_CONTRACT_VERSION = 2


def validate_asset_definition_contract(value):
    """Reject unknown versions and coercion; absence is handled by the caller."""
    if type(value) is not int or value != ASSET_DEFINITION_CONTRACT_VERSION:
        raise ValueError('Invalid asset_definition_contract; supported version is 2')
    return value


def _character_inputs(plan, candidate_id, role_tier, required_slots,
                      look_candidate_ids,*,allow_empty=False):
    if not isinstance(plan, Mapping):
        raise ValueError('Character contract requires an approved character plan')
    if not isinstance(candidate_id, str) or not candidate_id.strip():
        raise ValueError('Character contract requires the supplied candidate_id')
    if role_tier not in {'LEAD', 'IMPORTANT', 'ORDINARY'}:
        raise ValueError('Character contract requires an approved role_tier')
    name = plan.get('name')
    groups = plan.get('source_groups')
    if (not isinstance(name, str) or not name.strip()
            or not isinstance(groups, list) or not groups
            or any(not isinstance(group, str) or not group.strip() for group in groups)):
        raise ValueError('Character contract requires name and source_groups from the plan')
    if (not isinstance(required_slots, Sequence) or isinstance(required_slots, (str, bytes))
            or (not required_slots and not allow_empty)
            or any(not isinstance(slot, str) or not slot.strip() for slot in required_slots)):
        raise ValueError('Character contract requires the supplied required_slots')
    slots = list(required_slots)
    if len(set(slots)) != len(slots):
        raise ValueError('Character contract required_slots must be unique')
    if not isinstance(look_candidate_ids, Mapping) or set(look_candidate_ids) != set(slots):
        raise ValueError('Character contract LOOK IDs must match the supplied required_slots')
    look_ids = [look_candidate_ids[slot] for slot in slots]
    if (any(not isinstance(key, str) or not key.strip() for key in look_ids)
            or len(set([candidate_id, *look_ids])) != len(look_ids) + 1):
        raise ValueError('Character contract supplied candidate IDs must be non-empty and unique')
    if plan.get('role_tier', role_tier) != role_tier:
        raise ValueError('Character contract role_tier must match the approved plan')
    return name, groups, slots


def character_definition_template(plan, candidate_id, role_tier, required_slots,
                                  look_candidate_ids, *, job=None):
    """Return one CHARACTER and one LOOK shape using exact supplied identifiers."""
    from asset_cast_visual_scope import plan_scope
    voice_only=plan_scope(plan,job)=='VOICE_ONLY' if job is not None else False
    name, groups, slots = _character_inputs(
        plan, candidate_id, role_tier, required_slots, look_candidate_ids,allow_empty=voice_only)
    evidence = '<real paragraph ID supplied in this request>'
    character = {
        'scope': 'GLOBAL', 'asset_type': 'CHARACTER',
        'candidate_id': candidate_id, 'name': name,
        'description': '<English identity description grounded in supplied source>',
        'description_origin': 'source_fact', 'evidence': [evidence],
        'role_tier': role_tier, 'source_name': groups[0],
        'face_description': (None if role_tier == 'ORDINARY' else
                             '<English stable face, hair and age from source or labelled design>'),
        'stable_visual_attributes': [],
    }
    if plan.get('wardrobe_look_count') is not None:
        character['wardrobe_look_count'] = plan['wardrobe_look_count']
    if role_tier == 'LEAD' and plan.get('lead_role') is not None:
        # Copy an explicit AI-approved field; do not infer gender from the name.
        if plan['lead_role'] not in {'male_lead', 'female_lead'}:
            raise ValueError('Character contract lead_role must be supplied by the approved plan')
        character['lead_role'] = plan['lead_role']
    if voice_only:
        if slots or plan.get('wardrobe_look_count')!=0 or plan.get('wardrobe_plan')!=[]:
            raise ValueError('Native voice-only template cannot include wardrobe slots')
        character['face_description']=None
        character['description']='<中文原稿身份、声音及发声方式说明；不设计未出现的人脸或身体>'
        return {'assets':[character]}
    slot = slots[0]
    look = {
        'scope': 'GLOBAL', 'asset_type': 'LOOK',
        'candidate_id': look_candidate_ids[slot],
        'name': '<concise concrete outfit name from source or the selected outfit>',
        'description': '<English full-person outfit instruction with concrete garments and visible details>',
        'description_origin': 'design_suggestion', 'evidence': [evidence],
        'parent_candidate_id': candidate_id, 'character_name': name,
        'look_slot': slot, 'wardrobe_base': '<distinct selected concrete outfit>',
        'color': '<visible color from source or labelled design>',
        'condition': '<source-grounded current condition>',
        'stable_visual_attributes': [],
        'phase_usage': ['<actual story phase: early|middle|late|special>'],
        'usage_rules': {
            'phases': ['<same actual story phase>'],
            'episode_ids': ['<real supplied episode ID when established>'],
            'start_event': '', 'end_event': '', 'special_trigger': '',
            'evidence_paragraph_ids': [evidence],
        },
    }
    from asset_chinese_display_policy import enabled as chinese_display_enabled, readable_chinese
    if chinese_display_enabled(job or {}):
        character['description'] = '<中文人物身份与外观说明，忠于已提供原稿>'
        if character['face_description'] is not None:
            character['face_description'] = '<中文稳定五官、发型及年龄说明，区分原稿事实与设计建议>'
        look['name'] = '<中文具体服装名称，来自原稿或已批准造型>'
        look['description'] = '<中文全身服装视觉展示说明，包含具体服装和可见细节>'
        if not readable_chinese(name, field='name'):
            character['display_name_zh'] = '<中文显示别名，可括注原始专名；canonical name与归属不变>'
    return {'assets': [character, look]}


def character_definition_contract(plan, candidate_id, role_tier, required_slots,
                                  look_candidate_ids, *, job=None):
    """Compact required-field instructions, with no repeated plan/evidence dump."""
    template = character_definition_template(
        plan, candidate_id, role_tier, required_slots, look_candidate_ids, job=job)
    if len(template['assets'])==1:
        return ('NATIVE WHOLE-DRAMA VOICE-ONLY CHARACTER SHAPE v1: Return exactly one CHARACTER, no LOOK. '
            'Keep candidate_id/name/source_name/role_tier/lead_role and original identity/species from the saved plan. '
            'Every CHARACTER requires scope GLOBAL, nonempty Chinese name and description, source_fact or design_suggestion '
            'origin and actual supplied evidence references. Describe only the source identity/voice/manner, not an invented '
            'face/body/garment. face_description:null, wardrobe_look_count:0, stable_visual_attributes:[]. '
            'No picture/image prompt is required. Replace placeholders; return JSON only:\n'+
            json.dumps(template,ensure_ascii=False,separators=(',',':')))
    ordinary = ('ORDINARY CHARACTER description is still REQUIRED as identity metadata; '
                'face_description must be null. Do not use its description as a face-base prompt. '
                'Its LOOK is a full-person instruction.\n'
                if role_tier == 'ORDINARY' else
                'CHARACTER face_description is REQUIRED non-empty English text, <=1000 characters.\n')
    text = (
        'ASSET DEFINITION REQUIRED-FIELD CONTRACT v2 (takes precedence for output shape):\n'
        'Return one CHARACTER and exactly one LOOK for EACH supplied required_slots entry; '
        'the two-object template shows the first LOOK only. Copy candidate_id, parent_candidate_id, '
        'look_slot and look_candidate_ids exactly; never create extra slots or special events.\n'
        'EVERY CHARACTER and LOOK requires its OWN non-empty name AND description (English, '
        '<=1800 characters), scope="GLOBAL", asset_type, candidate_id, description_origin '
        '(exactly source_fact or design_suggestion), and non-empty evidence of real paragraph IDs '
        'supplied in this request. character_name does NOT replace LOOK.name. Name the LOOK from '
        'the source or its selected concrete garments; preserve approved identity and outfit choices.\n'
        'CHARACTER additionally requires role_tier and source_name from the approved plan; copy '
        'lead_role when supplied. stable_visual_attributes is a string list, or [] when absent.\n'
        + ordinary +
        'LOOK additionally requires character_name, wardrobe_base, color, condition, '
        'stable_visual_attributes (string list), phase_usage (string list), and usage_rules with '
        'phases, episode_ids, evidence_paragraph_ids (string lists), start_event, end_event, '
        'special_trigger (strings). Actual phases are early|middle|late|special; choose from source '
        'events, not equal episode thirds. Usage evidence must also be in LOOK.evidence. Unknown '
        'event boundaries/episode IDs stay empty; special_trigger is empty unless a real occurred '
        'event is supported. Never invent an event or evidence to complete this template.\n'
        'Descriptions are concrete visual instructions. Garment details not specified by source '
        'must use description_origin="design_suggestion"; source_fact is for source-supported '
        'description. Do not put evidence disclaimers in visual descriptions. Distinguish outfits '
        'by actual garments; damage/dirt/removing layers are states of the same outfit.\n'
        'JSON SHAPE EXAMPLE: replace ALL <...> placeholders; origin values are examples, '
        'choose the correct allowed value. Repeat the LOOK shape for the remaining supplied '
        'slots/IDs. Do not copy placeholder text as production content.\n'
        + json.dumps(template, ensure_ascii=False, separators=(',', ':'))
    )
    from asset_chinese_display_policy import enabled as chinese_display_enabled
    if chinese_display_enabled(job or {}):
        text=text.replace('name AND description (English,','name AND description (Chinese,')
        text=text.replace('face_description is REQUIRED non-empty English text',
            'face_description is REQUIRED non-empty Chinese text')
    return text
