"""New frozen opt-in recovery of a neutral JSON wrapper, never content repair.

Original provider raw bytes and native request identity remain authoritative.
Only finite exact prefixes and a complete single JSON fence may be removed.
"""
import hashlib
import re

KEY = 'storyboard_output_normalization_policy'
POLICY = 'NEUTRAL_JSON_WRAPPER_V1'
MAX_RAW_BYTES = 8 * 1024 * 1024
NEUTRAL_PREFIXES = frozenset((
    '以下是JSON：', '以下是 JSON：', '以下是JSON结果：', '以下是 JSON 结果：',
    '以下是结果：', '下面是JSON：', '下面是 JSON：', '以下是所需的 JSON：',
    'Here is the JSON:', 'Here is the requested JSON:', 'JSON:',
    '我会按所提供的分镜 Skill 处理固定区间，保留递册动作和两句完整对白，生成一个 10 秒片段。',
))
_FENCE = re.compile(r'```(?:json)?[ \t]*\r?\n(?P<body>.*?)\r?\n```', re.S)


class OutputNormalizationError(ValueError):
    pass


def validate_marker(value):
    if KEY in value and value[KEY] != POLICY:
        raise OutputNormalizationError('Unsupported frozen output normalization policy')
    return value.get(KEY) == POLICY


def _sha(value):
    return hashlib.sha256(value.encode('utf8')).hexdigest()


