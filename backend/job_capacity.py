"""Keep media execution capacity independent of text, preserving shared-input ordering."""
import re

from .store import FlowError

# Bound the pool, and honor smaller per-endpoint limits at admission.
TEXT_SLOTS = 64


def known_episode(episode_id):
    return isinstance(episode_id, str) and bool(re.fullmatch(r'EP[0-9]{3,}', episode_id))


def independent_media(text, media):
    if not media['kind'].startswith('media_') or text['kind'].startswith('media_'):
        return False
    if text['project_id'] != media['project_id']:
        return True
    # An episode's storyboard and prompt expansion can coexist with another episode's frozen video.
    return (text['kind'] in ('storyboard', 'video_prompts')
            and media['kind'] in ('media_video', 'media_poll', 'media_export')
            and known_episode(text.get('episode_id')) and known_episode(media.get('episode_id'))
            and text['episode_id'] != media['episode_id'])


def storyboard_save_conflict(project_id, episode_id, job, *, segment_id=None, next_segment_id=None):
    """A full save replaces this episode's board. A scoped save proves other segments unchanged."""
    kind = job['kind']
    other_episode = job.get('episode_id')
    if kind.startswith('media_'):
        if independent_media({'kind':'storyboard', 'project_id':project_id, 'episode_id':episode_id}, job):
            return False
        if segment_id and kind == 'media_image':
            return False   # A local shot edit cannot change the asset's image prompt.
        if segment_id and other_episode == episode_id and kind in ('media_video', 'media_poll'):
            other_segment = job.get('segment_id')
            if not isinstance(other_segment, str) or not re.fullmatch(r'SEG[0-9]{4,}', other_segment):
                return True
            frame = (job.get('request') or {}).get('continuity_first_frame')
            if frame and (not isinstance(frame, dict) or frame.get('source_segment_id') in (None, segment_id)):
                return True
            return other_segment == segment_id or (other_segment == next_segment_id and bool(job.get('automatic_tail_frame')))
        return True
    episode_local = kind in ('storyboard', 'video_prompts', 'restricted_rewrite') or (
        kind == 'dialogue_translate' and job.get('storyboard_after_translation'))
    if not episode_local or not known_episode(other_episode):
        return True
    if other_episode != episode_id:
        return False
    if segment_id and kind == 'video_prompts':
        ids = job.get('segment_ids')
        return (not isinstance(ids, list) or not ids or segment_id in ids
                or any(not isinstance(sid, str) or not re.fullmatch(r'SEG[0-9]{4,}', sid) for sid in ids))
    return True


def storyboard_busy(job):
    scope = ' '.join(value for value in (job.get('episode_id'), job.get('segment_id')) if isinstance(value, str))
    return FlowError('JOB_IN_PROGRESS', '分镜修改与现有任务范围重叠，请等待该任务结束。' + (' ' + scope if scope else ''),
                     409, {key:job.get(key) for key in ('id','kind','episode_id','segment_id')})
