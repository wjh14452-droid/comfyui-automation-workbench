"""Adapt issued directing instructions without changing source data or locked shot topology."""
from copy import deepcopy

MIN_SHOTS = 2
MAX_SHOTS = 4
TARGET = 'Return two to four purposeful shots in each ten-second video segment. The shots together fill ten seconds.'
PREFERENCE = 'Plan each ten-second segment with a preference for two or three purposeful shots based on the source beat.'
REQUIRED_ZH = '每个10秒视频段必须包含2至4个有叙事作用的镜头，所有镜头合计10秒。'
OLD_DESCRIPTION = 'Usually 2–4 purposeful shots planned from the source beat. One continuous take remains valid when appropriate. No fixed local minimum beyond one shot.'

# Historical templates retain their signatures. Migrate only known instruction
# sentences after verification, including the derived schema guide.
_REPLACEMENTS = {
    PREFERENCE: TARGET,
    'Return exactly two or three purposeful shots in each ten-second video segment. The shots together fill ten seconds.': TARGET,
    OLD_DESCRIPTION: TARGET,
    'Usually use 2–4 purposeful shots per segment as a flexible preference; one continuous take is valid when it serves the action.': TARGET,
    'Usually use 2–4 purposeful shots within a ten-second segment as a flexible preference, not a hard minimum or quota.': TARGET,
    'Usually use 2–4 purposeful shots within those ten seconds; this is guidance, not a minimum.': TARGET,
    'Usually plan 2–4 purposeful shots within that total according to the actual dramatic beat; this is guidance, not a hard minimum.': TARGET,
    'Use one continuous take when a simple action or performance naturally benefits from it; do not default every segment to one take, impose meaningless cuts or cut mechanically on every utterance.': 'Cut on a meaningful action, reaction or detail.',
    'Use a single continuous take when a simple action or performance naturally benefits from it.': '',
    'Use a continuous take for a segment only when explicitly designated; retain its continuous camera trajectory and time through any natural occlusion.': 'Use continuous motion within each planned shot; preserve continuous action and screen direction across cuts.',
    'One continuous take remains suitable for a simple action/performance.': '',
    '镜头切换能更清楚表现这些信息且时间足够时，通常采用2至4个镜头作为弹性参考，不能把整集机械地默认成单镜头，也不能为凑数量增加无意义切镜。': REQUIRED_ZH,
    '每个10秒视频段优先安排2至3个有叙事作用的镜头。': REQUIRED_ZH,
    '每个10秒视频段优先安排2至3个有叙事作用的镜头，': REQUIRED_ZH,
    '单镜头确实能完整清楚呈现的片段允许保持单镜头。': '',
    '；如需单镜头，应将视角转换写成真实可连续完成的运镜。': '。',
}


def current_text(system):
    for old, new in _REPLACEMENTS.items():
        system = system.replace(old, new)
    return system


def current_format(response_format):
    result = deepcopy(response_format)

    def visit(node):
        if isinstance(node, dict):
            shots = node.get('properties', {}).get('shots')
            if isinstance(shots, dict) and shots.get('type') == 'array':
                shots.update(minItems=MIN_SHOTS, maxItems=MAX_SHOTS, description=TARGET)
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    visit(result)
    return result
