"""Render speech solely from locked dialogue; remove redundant speech-mouth prose."""
import re

# Match only positive, explicit speech-like movement directives. Do not
# remove general facial expressions, a scream, eating, crying, or plot actions.
_QUOTED = re.compile(r'("[^"\n]*"|“[^”]*”|「[^」]*」|<d>.*?</d>)', re.S)
_EN_COMBINED = re.compile(r'\b(?P<open>opens?|opened|opening)\s+(?P<owner>his|her|their|the|its)\s+mouth\s+(?:and|then)\s+(?:moves?|moved|moving)\s+(?:his|her|their|the|its)\s+lips\s+as\s+if\s+(?:speaking|talking)\b',re.I)
_EN_MIMIC = re.compile(r'\b(?:moves?|moved|moving)\s+(?:his|her|their|the|its)\s+lips\s+as\s+if\s+(?:speaking|talking)\b',re.I)
_ZH_MIMIC = re.compile(r'(?<![不未无别勿])(?:张嘴|张口|嘴唇翕动|嘴唇动了动)(?:\s*并)?(?:像在|仿佛在|好像在|似乎在)(?:说话|讲话)')
_NONVERBAL_EVIDENCE = re.compile(r'张[大开]?(?:嘴|口)|嘴巴张开|欲言又止|无声地张口|\b(?:gasps?|opens? (?:his|her|their|the) mouth)\b', re.I)
_NEGATED = re.compile(r'\b(?:not|never|without|avoid|no)\s+(?:[a-z]+\s+){0,2}$', re.I)

# Match explicit continuation cues, not reactions to a previous statement.
_EN_CONTINUATION = re.compile(
    r'\b(?P<verb>continues?|resumes?|finishes|finish|completes?)\s+'
    r'(?:speaking\b|talking\b|to\s+(?:speak|talk)\b|'
    r'(?:his|her|their|the|this|that)\s+(?:(?:remaining|unfinished|original|spoken)\s+)?'
    r'(?:statement|line|sentence|speech|reply|answer|question|rebuttal|accusation|explanation|announcement)\b'
    r'(?!\s+(?:of|drawing|sketch)\b))'
    r'(?P<toward>\s+towards?\s+)?', re.I
)
_EN_OFFSCREEN_CONTINUATION = re.compile(
    r"(?P<actor><Subject \d+>)[’']s\s+(?:turn|voice|speech)\s+"
    r'(?:continues|carries on)\s+(?:from\s+)?(?:off[- ]screen|off[- ]camera)\b', re.I
)
_EN_SPEAKING_MOTION = re.compile(
    r'\b(?P<owner>his|her|their)\s+(?:[a-z-]+\s+){0,2}(?:lips|mouth|jaw|beard)\s+'
    r'(?:moves?|keeps? moving)\s+(?:noticeably\s+)?with\s+(?:his|her|their)\s+'
    r'(?:ongoing\s+)?(?:speaking|talking)\s+(?:motions?|movements?)\b', re.I
)
_EN_STATEMENT_TOPIC = re.compile(
    r'(\b(?:continues?|resumes?|finishes?|completes?)\s+(?:his|her|their|the)\s+'
    r'(?:statement|speech|line|explanation))\s+about\s+[^.,;!?\n]+?'
    r'(?=\s+(?:in|from)\s+(?:an?|the)\s+(?:(?:frontal|tight|fixed)\s+)?'
    r'(?:medium|close|wide)\b|[.,;!?\n]|$)', re.I
)
_PRIOR_SPEECH = re.compile(
    r'\b(?:after|once|before)\s+(?:he|she|they|<Subject \d+>)\s+(?:[a-z]+ly\s+)?$', re.I
)


def _silent_prose(value):
    def replace(match, replacement):
        prefix = match.string[max(0, match.start()-65):match.start()]
        if _PRIOR_SPEECH.search(prefix) or _NEGATED.search(prefix):
            return match[0]
        if match[0][0].isupper():
            return replacement[0].upper() + replacement[1:]
        return replacement

    def continuation(match):
        singular = match['verb'].lower().endswith('s')
        if match['toward']:
            return replace(match, 'faces ' if singular else 'face ')
        return replace(match, 'remains silent' if singular else 'remain silent')

    def speaking_motion(match):
        subject = {'his': 'he remains silent', 'her': 'she remains silent',
                   'their': 'they remain silent'}[match['owner'].lower()]
        return replace(match, subject)

    value = _EN_STATEMENT_TOPIC.sub(lambda m: replace(m, m[1]), value)
    value = _EN_CONTINUATION.sub(continuation, value)
    value = _EN_OFFSCREEN_CONTINUATION.sub(lambda m: replace(m, m['actor'] + ' remains off camera'), value)
    return _EN_SPEAKING_MOTION.sub(speaking_motion, value)


def clean_motion_prose(text, source_actions=(), *, silent_shot=False):
    """Drop clear redundant imitation-of-speech directions, never source words.

    Normal dialogue will be rendered separately with the exact speaker. A
    source-established nonverbal opening remains visually available. In a
    silent shot, stale directions to say an unassigned line yield to the
    locked speech track. Quoted writing and dialogue stay unchanged.
    """
    raw = str(text or '')
    if not raw:return raw
    source_open = any(_NONVERBAL_EVIDENCE.search(str(a)) for a in source_actions)
    parts = _QUOTED.split(raw)
    for i in range(0,len(parts),2):
        value=parts[i]
        def positive(m,replacement):
            prefix=m.string[max(0,m.start()-35):m.start()]
            if _NEGATED.search(prefix):
                return m.group()
            return replacement
        value=_EN_COMBINED.sub(lambda m: positive(m,m['open']+' '+m['owner']+' mouth in a nonverbal reaction' if source_open else 'reacts visually'),value)
        value=_EN_MIMIC.sub(lambda m: positive(m,'reacts visually'),value)
        value=_ZH_MIMIC.sub('张口作非发声反应' if source_open else '无声反应',value)
        parts[i] = _silent_prose(value) if silent_shot else value
    return ''.join(parts)
