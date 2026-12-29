"""Frozen format/operability acceptance policy for new text tasks only."""
KEY='text_result_policy'
POLICY='FORMAT_USABLE_V1'
VIDEO_KEY='video_prompt_generation_policy'
VIDEO_POLICY='INTEGRATED_STORYBOARD_V1'

def enabled(job=None, context=None):
    # R52 passes an explicit job or the frozen input context.
    if not job:return bool(context and context.get(KEY)==POLICY)
    payload=job.get('payload') or {};versions=job.get('versions') or {}
    return payload.get(KEY)==POLICY and versions.get(KEY)==POLICY

def segment_enabled(segment):
    state=segment.get('end_state') or {}
    if isinstance(state,str):
        import json
        state=json.loads(state)
    return isinstance(state,dict) and state.get(KEY)==POLICY and state.get(VIDEO_KEY)==VIDEO_POLICY
