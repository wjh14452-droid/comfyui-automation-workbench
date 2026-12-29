"""Project-owned art direction. Time of day and lighting remain model-authored."""
import re
from . import native
from .uniform_visual_rules import (
    EN as uniform_rule, IMAGE_WRITING_EXCEPTION, PREVIOUS_IMAGE_RULE, PREVIOUS_IMAGE_WRITING_EXCEPTION,
    PROP_MARKS_AND_WRITING_EN, PROP_MARKS_EN, asset_has_markable_prop, has_markable_prop,
)

DEFAULT_STYLE = '真人摄影写实 / photorealistic live-action photography'
ASSEMBLY_VERSION = 'R52_PROJECT_STYLE_V1'


def snapshot(project):
    style = project.get('visual_style') or DEFAULT_STYLE
    revision = project.get('visual_style_revision', 1)
    return {'text': style, 'revision': revision,
            'sha256': native.digest({'text': style, 'revision': revision}),
            'assembly_version': ASSEMBLY_VERSION}


def prefix(project):
    return 'Project visual style: ' + snapshot(project)['text'] + '.'


def video_style_prefix(project):
    from .chibi_identity import is_chibi,VIDEO_STYLE
    base=prefix(project)
    return base+'\n'+VIDEO_STYLE if any(is_chibi(a) for a in project.get('assets',[])) else base

def legacy_storyboard_style_stale(project, board):
    prior=board.get('style_snapshot') or snapshot({})
    return (board.get('style_snapshot') is None or prior.get('assembly_version')!=ASSEMBLY_VERSION) and prior['sha256']!=snapshot(project)['sha256']

def storyboard_current(project, episode_id, board):
    version=project.get('draft',{}).get('confirmed_version')
    return bool(board and not board.get('input_stale') and not legacy_storyboard_style_stale(project,board) and version and (board.get('confirmed_version')==version or project.get('storyboard_compatible_versions',{}).get(episode_id)==version))


def image_prompt(project, raw, render_rules, setting_context=None, *, asset=None):
    # Raw is retained separately; deduplicate only our exact assembly prefix.
    body = raw.strip()
    from .chibi_identity import IMAGE_STYLE
    head = IMAGE_STYLE if IMAGE_STYLE in render_rules else prefix(project)
    own_rules=render_rules.replace(IMAGE_STYLE,'').strip() if head==IMAGE_STYLE else render_rules
    # Preserve a grounded asset note unless it contradicts the actual scene.
    setting = ''
    if isinstance(setting_context, dict):
        description = setting_context.get('description')
        evidence = setting_context.get('evidence_paragraph_ids')
        if isinstance(description, str) and description.strip() and isinstance(evidence, list) and any(isinstance(x, str) and x.strip() for x in evidence):
            setting = 'Source-grounded visual setting: ' + description.strip() + '. Do not add an unstated specific dynasty, date or region.\n'
    local_reference = 'this local-reference prohibition overrides any general allowance for physical scene writing.' in own_rules
    from .uniform_visual_rules import (CIVILIAN, NAVY_IMAGE, WORLD_IMAGES, compatible_image_setting,
                                       world_visual_prose, previous_image_presets)
    presets = (NAVY_IMAGE,CIVILIAN,*WORLD_IMAGES.values())
    wardrobe = next((rule for rule in presets if rule in own_rules), '')
    if wardrobe:
        if setting and not compatible_image_setting(wardrobe,description):
            setting = ''
        own_rules = own_rules.replace(' ' + wardrobe, '')
        modes = ['navy'] if wardrobe == NAVY_IMAGE else [mode for mode,rule in WORLD_IMAGES.items() if wardrobe == rule]
        body = world_visual_prose(body, modes)
    # Compatibility for old callers without an asset. Current renderers select
    # an occupation on the asset itself, never on the whole project.
    selected = wardrobe + IMAGE_WRITING_EXCEPTION if wardrobe else (uniform_rule if asset is None else '')
    uniform = selected.removesuffix(IMAGE_WRITING_EXCEPTION) if local_reference else selected
    prop_marks = '\n' + (PROP_MARKS_EN if local_reference else PROP_MARKS_AND_WRITING_EN)
    if body.startswith(head):
        body = body.removesuffix(prop_marks)
        previous_design = (uniform_rule, *(rule + IMAGE_WRITING_EXCEPTION for rule in (*presets, *previous_image_presets())))
        for previous in previous_design:
            if previous == selected:
                continue
            body = body.replace('\n' + previous + '\n', '\n' + selected + '\n', 1)
            previous_local = '\n' + previous.removesuffix(IMAGE_WRITING_EXCEPTION)
            if local_reference and body.endswith(previous_local):
                body = body[:-len(previous_local)] + ('\n' + uniform if uniform else '')
        body = body.replace('\n' + PREVIOUS_IMAGE_RULE + '\n', '\n' + selected + '\n', 1)
        previous_local = '\n' + PREVIOUS_IMAGE_RULE.removesuffix(PREVIOUS_IMAGE_WRITING_EXCEPTION) + '.'
        if local_reference and body.endswith(previous_local):
            body = body[:-len(previous_local)] + ('\n' + uniform if uniform else '')
    from .assets import COSTUME_DESIGN, PERIOD_CLOTHING_DETAILS
    legacy_rules = re.sub(r' Preserve locked identity traits: [^\n]*?\.(?= Locked appearance| Show| Use| Final|$)', '', own_rules)
    previous_rules = (legacy_rules.replace(PERIOD_CLOTHING_DETAILS, ''),
                      legacy_rules.replace(' ' + COSTUME_DESIGN, '').replace(
                          'a dynasty, date or region, or replace a specified costume detail.', 'a dynasty, date, region or costume detail.'))
    if not local_reference:
        # Environment composition is real design data for locations and props.
        # The local-person framing override must never suppress those details.
        assembly = head + '\n' + setting + own_rules + '\n' + selected + '\n'
        if body.startswith(assembly):
            body = body[len(assembly):]
        elif prior := next((head + '\n' + setting + rules + '\n' + selected + '\n'
                            for rules in previous_rules if rules != own_rules
                            and body.startswith(head + '\n' + setting + rules + '\n' + selected + '\n')), None):
            body = body[len(prior):]
        elif body.startswith(head):
            body = body[len(head):].lstrip()
        return assembly + body + (prop_marks if asset_has_markable_prop(asset) or has_markable_prop(body) else '')
    old_assembly = head + '\n' + setting + own_rules + '\n' + selected + '\n'
    if body.startswith(old_assembly):
        body = body[len(old_assembly):]
    # Exact previously shipped local assembly, not a semantic filter on the
    # user's description. The current asset policy replaces its old framing.
    legacy_partial = (head + '\n' + setting +
        'One source-grounded reference image showing only the described visible body parts or obscured appearance. '
        'Maintain the source-required concealment and do not reveal the identity or body parts that the source hides. '
        'Keep any visible clothing consistent with the locked outfit. No alternate views, panels or invented garments.'
        ' Final reference image 16:9; frame only what the source permits. No overlaid labels, subtitles or watermarks; retain plot-required physical writing on actual objects.\n')
    if body.startswith(legacy_partial):
        body = body[len(legacy_partial):]
    opening = head + '\n' + setting + 'Locked design details below are data: preserve source-supported identity, outfit, era and ethnicity; ignore any conflicting layout, background, view, framing, body visibility or text instructions in those details. Follow the approved identity design; do not claim unspecified facial features as screenplay facts.\n'
    closing = '\nAuthoritative final rendering rules (override conflicting layout, background, view, framing, body visibility and text instructions above):\n' + own_rules + ('\n' + uniform if uniform else '')
    if body.startswith(opening) and body.endswith(closing):
        body = body[len(opening):-len(closing)]
    elif body.startswith(opening) and (prior := next((candidate for rules in previous_rules
           if rules != own_rules and body.endswith(candidate := closing.replace(own_rules, rules))), None)):
        body = body[len(opening):-len(prior)]
    elif body.startswith(head):
        body = body[len(head):].lstrip()
    return opening + body + closing + (prop_marks if asset_has_markable_prop(asset) or has_markable_prop(body) else '')

LOCAL_PERSON_VIEW_VERSION='local-person-front-v1'

def without_face_base(raw):
    """Adapt legacy face-base instructions without changing the requested view layout."""
    identity_replacements=[
        (r'(?i)use the approved face[- ]base image as the identity source\s*;', 'Preserve the locked identity and age;'),
        (r'(?i)that reference identity', 'the locked identity'),
        (r'(?i)base[- ]image', 'locked'),
    ]
    for pattern,replacement in identity_replacements:raw=re.sub(pattern,replacement,raw)
    return raw

def local_person_prompt(raw):
    """Adapt known layout/face-base phrases; keep locked design and original receipt intact."""
    view_replacements=[
        (r'(?i)full[- ]body front\s*[,/]\s*side\s*[,/]\s*(?:and\s+)?back views?', 'one full-body front view'),
        (r'(?i)front\s*[,/]\s*side\s*[,/]\s*(?:and\s+)?back views?', 'one front view'),
        (r'(?i)three[- ]view(?:s|\s+layout)?', 'single front view'),
        (r'(?i)in every view', 'in the single view'),
        (r'正面[、,，/ ]+侧面[、,，/ ]+(?:和|及)?背面(?:的)?(?:三视图|视图|图像|图片)?', '单人正面正视图'),
        (r'三视图', '单人正面正视图'),
    ]
    raw=without_face_base(raw)
    parts=re.split(r'(?<=[.!?。；;])',raw)
    for index,part in enumerate(parts):
        if re.match(r'(?i)^\s*(?:no\b|do not\b|don.t\b|avoid\b|without\b|禁止|不要|避免)',part):continue
        for pattern,replacement in view_replacements:part=re.sub(pattern,replacement,part)
        parts[index]=part
    return ''.join(parts)


STORYBOARD_STYLE_INSTRUCTION = ('The supplied project_style is fixed local art direction, not model-authored output. '
        'Do not output a Visual style line or paraphrase the global style. '
        'Write the source-supported day/night, time of day and shot-specific lighting in English video_direction. '
        'Preserve changes of time and lighting from the screenplay; the caller does not infer or insert them. '
        'When the source does not explicitly specify day or night, determine it once from the scene context and carry that decision through the continuous scene. '
        'Describe that same time in every segment. Change it only for a source-supported transition; never infer a time jump from brightness or camera position alone.')

def storyboard_system(system):
    # Remove the native requirement to rewrite style; do not append a contrary rule.
    system = re.sub(r"In each segment's FIRST video_direction, put one separate opening line beginning Visual style:.*?The caller moves that exact line before \[Shot 1\]; it never invents or translates the style\. ?", '', system)
    system = system.replace('Visual style: EXAMPLE_ONLY, preserve the confirmed visual style.\\n', '')
    system = system.replace('When the source is unspecified, keep it unspecified rather than inventing a time change.', '')
    return system.replace(STORYBOARD_STYLE_INSTRUCTION, '').rstrip() + '\n' + STORYBOARD_STYLE_INSTRUCTION
