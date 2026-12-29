"""New frozen all-music-silent rule. Old tasks keep exact prior request identity."""
from copy import deepcopy

KEY = 'storyboard_source_audio_policy'
POLICY = 'NO_MUSIC_OR_SINGING_V1'
RULE = ("CALLER-FROZEN NO MUSIC OR SINGING v1: Do not retain or add any background score, "
        "singing, humming, instrumental music or musical playback from radios, television, phones "
        "or any other in-scene device, even when explicitly present in the source. Preserve the "
        "original singing/performance/device actions visually but mute all their musical audio. "
        "Do not convert lyrics into spoken dialogue, OS, VO, narration or another voice mode. "
        "Keep ordinary source dialogue, OS/VO and necessary non-musical synchronized action/scene "
        "sounds with their original words, owners and timing. non_diegetic_music is N/A. "
        "This new frozen instruction overrides conflicting source-required-music Skill examples; "
        "the source/raw itself remains unchanged.")


def marker(value):
    if KEY in value and value[KEY] != POLICY:
        raise ValueError('Unsupported frozen source audio policy')
    return value.get(KEY) == POLICY


def check_job(job, context=None):
    parts = (job.get('payload', {}), job.get('versions', {}))
    if not any(KEY in part for part in parts):
        if context is not None and KEY in context:
            raise ValueError('Old task cannot gain source audio policy')
        return False
    if not all(marker(part) for part in parts):
        raise ValueError('Source audio policy requires both frozen job fields')
    if job.get('job_type') not in ('STORYBOARD_EPISODE', 'STORYBOARD_QUALITY'):
        raise ValueError('Source audio policy requires native storyboard ownership')
    if context is not None and not marker(context):
        raise ValueError('Source audio stage lost its frozen policy')
    return True


def request_system(system, context):
    if not marker(context):
        return system
    if RULE not in system:
        system += '\n' + RULE
    return system


def bind(segment, context):
    state = segment.get('end_state') or {}
    if not marker(context):
        if KEY in state:
            raise ValueError('Old segment cannot gain source audio policy')
        return segment
    if KEY in state and not marker(state):
        raise ValueError('Returned source audio policy differs from caller')
    result = deepcopy(segment)
    result['end_state'] = {**state, KEY: POLICY}
    return result
