"""Project video composition, with a backwards-compatible landscape default."""
from .store import FlowError

SIZES={'16:9':(1280,736),'9:16':(736,1280)}
NEW_PROJECT_ASPECT='9:16'

def checked(value):
    if not isinstance(value,str) or value not in SIZES:raise FlowError('VIDEO_ASPECT_INVALID','请选择 16:9 或 9:16。',422)
    return value

def aspect(project):return checked(project.get('video_aspect','16:9'))


def director_frame(value=None):
    orientation=checked(value if value is not None else NEW_PROJECT_ASPECT)
    return '按'+orientation+('竖屏' if orientation=='9:16' else '横屏')+'取景，保持主体与关键物件清晰。'
