"""New frozen request projection: one source plan, one set of output fields.

This changes instructions/input annotations only. It never edits saved source,
generates plot decisions, accepts a result, retries a request or grants budget.
"""
from copy import deepcopy

KEY = 'storyboard_first_response_policy'
POLICY = 'SOURCE_FIRST_SINGLE_REPRESENTATION_V1'


def validate_marker(value):
    if KEY in value and value[KEY] != POLICY:
        raise ValueError('Unsupported frozen first-response storyboard policy')
    return value.get(KEY) == POLICY


def check_job(job, context=None):
    p, v = job.get('payload', {}), job.get('versions', {})
    present = KEY in p or KEY in v
    if not present:
        if isinstance(context, dict) and KEY in context:
            raise ValueError('Cannot inject first-response policy into an old task')
        return False
    if not validate_marker(p) or not validate_marker(v) or p[KEY] != v[KEY]:
        raise ValueError('First-response policy differs from frozen task versions')
    if context is not None and context.get(KEY) != p[KEY]:
        raise ValueError('First-response stage lost its frozen policy')
    return True


OWNER_RULE = '''PERSON OWNERSHIP, within this same response:
Source actor, visible listener and voice owner may differ. Use exact names/aliases
from project_person_directory and each LOOK's real CHARACTER parent. For EVERY
visible registered person, return matching visible_characters{name,character_id,
look_id}, visible_asset_ids and asset_bindings. A CHARACTER-only portrait must
actually be visible; do not duplicate it beside its dressed LOOK. Unregistered
extras retain source role/count and null IDs. Every registered speaker requires
its actual LOOK or CHARACTER in speaker_asset_id, never a listener/location/prop.
Only visible spoken owners lip-sync; silent listeners and internal/OS owners do
not. Use exact source names or IDs for silent people, giver/receiver and ownership
in source_actions/camera/staging. Shared names or occupations do not prove identity;
never guess aliases, substitute people or assign Picture/Subject ordinals.
'''

SOURCE_RULE = '''SOURCE-FIRST INITIAL OUTPUT v1:
Start at current_cursor/start_offset; production_window and source ledgers are
LOOK-AHEAD. Consume only a contiguous natural prefix that fits normal speech AND
movement; choose an earlier supplied safe boundary rather than omit a plot beat,
speaker, silent participant or contact. source_kind/speaker/voice_mode are saved
annotations; bracketed emotion/action stays silent and is performed, not recited.
source_context_before_window establishes prior place/participants only: do not
replay it. Source actions/words remain authoritative over old Skill examples.
Output authority: source_actions=action once; camera_direction/staging=geometry;
dialogue=exact audio once; video_prompt_fields=five metadata fields once. Omit
description, video_direction, canonical_video_prompt and h3_director: caller
derives copies. No second plot plan, review or extra API call is requested.
'''


def request(system, payload, context, *, candidate=None):
    if not validate_marker(context):
        return system, payload
    from storyboard_source_action_ledger import validate_marker as action_enabled
    from storyboard_actor_binding import RULE, RULE_V2
    if not action_enabled(context):
        raise ValueError('First-response projection requires its frozen single-action output policy')
    if system.count(RULE) != 1 or system.count(RULE_V2) != 1:
        raise ValueError('First-response projection requires the exact frozen person rules')
    # Replace known runtime prose only, never text inside payload/Skill/source.
    # The old rule requested derived video_direction/canonical fields which the
    # already-frozen source-action response explicitly forbids.
    system = system.replace(RULE + RULE_V2, OWNER_RULE, 1)
    if candidate is not None:
        # Operational correction must not become a fresh scene planning call.
        return system, payload
    from storyboard_cursor import blocks_of, position
    blocks = blocks_of(context['production_script'])
    start, _ = position(context['source_cursor'], blocks)
    updated = deepcopy(payload)
    for row in updated.get('production_window', []):
        index = row.get('index')
        if type(index) is not int or not 0 <= index < len(blocks):
            raise ValueError('First-response window lost its original source coordinates')
        source = blocks[index]
        for key in ('kind', 'speaker', 'voice_mode'):
            if key in source:
                row['source_kind' if key == 'kind' else key] = deepcopy(source[key])
    # Only exact existing scene/participant context is copied. No pronoun or
    # free-text actor inference, no extra whole-episode dump or evidence claims.
    prior = next((b for b in reversed(blocks[:start]) if b.get('kind') == 'scene'), None)
    if prior is not None:
        updated['source_context_before_window'] = {
            'paragraph_id': prior['id'], 'original_text': prior['text'],
            'scope': 'PREVIOUS_SCENE_CONTEXT_ONLY_DO_NOT_REPLAY',
        }
    return system + '\n' + SOURCE_RULE, updated
