"""Convert editorial transition cues in visual directions; retain diegetic events and dialogue."""
import re

RULE = ('Use direct cuts only between shots and segments, including scripted editorial transitions. '
        'Keep the picture continuous inside a shot. Preserve actual in-scene changes of lighting, '
        'power failures and darkness at their scripted times.')

# Keep quoted inscriptions and frozen spoken text intact even inside a manual prompt.
_PROTECTED = re.compile(r'(<d(?:\s[^>]*)?>.*?</d>|“[^”\n]*”|「[^」\n]*」|"[^"\n]*")',re.I|re.S)
_CUES = re.compile(
    r'(?:(?:镜头|画面|全屏|屏幕)\s*)?(?:闪黑|闪白转场|叠化(?:转场)?|交叉溶解|划像转场|淡入淡出|淡出至黑|淡出到黑|渐隐至黑)'
    r'|(?:镜头|画面)\s*(?:淡入|淡出|渐隐|渐显|切黑|切入黑场)'
    r'|(?<!\w)(?:cross[- ]?dissolv(?:e|es|ing)|(?:cut|fade|flash)(?:es|s|ting)?\s+(?:out\s+)?to\s+(?:a\s+)?black(?:\s+frame)?'
    r'|dip\s+to\s+(?:black|white)|(?:fade|flash)[- ]to[- ](?:black|white)|(?:black|white)[- ]flash\s+transition|(?:iris|star|graphic)\s+wipe'
    r'|(?:the\s+)?(?:shot|frame|image)\s+(?:fades?\s+(?:in|out)|dissolves?\s+(?:into|to))|dissolve\s+to)\b'
    r'|(?:(?<=^)|(?<=[。；：;:\n]))[ \t]*(?:淡入|淡出|黑场转场|闪白|fade[- ](?:in|out)|dissolve|wipe)(?=[ \t]*[：:。,.，；;\n]|[ \t]*$)',
    re.I|re.M)

def direct_cuts(text):
    parts = _PROTECTED.split(text)
    for i in range(0,len(parts),2):
        parts[i] = _CUES.sub(' direct cut ',parts[i])
    return ''.join(parts)


_TO = r'\b(?:(?:the\s+)?camera\s+)?(?:hard[- ]cut|direct cut|cut(?:s|ting)?)\s+(?:(?:directly|straight|back)\s+)*to\s+'
_REACTION_EDIT = re.compile(
    r'(?P<after>\bafter\s+(?:she|he|they)\s+(?:finish(?:es)?|stops? speaking)\s*,\s*)?'
    + _TO + r'(?P<group>[^.!?;:\n]{1,100}?)\s+reacting\s+as\s+(?:a|one)\s+group\b',
    re.I,
)
_REACTION_TARGET = re.compile(
    _TO + r'(?P<target>(?:a|an|the)\s+[^.!?;:,\n]{0,80}?\breaction)(?=[.,;:\n]|$)', re.I,
)
_GROUP_TARGET = re.compile(
    _TO + r'(?P<target>(?:the\s+)?(?:[a-z-]+\s+){0,4}?'
    r'(?:crowd|audience|group|spectators|onlookers|executives|guests|attendees|committee))\b',
    re.I,
)
_FRAMING_EDIT = re.compile(
    _TO + r'(?:an?\s+|the\s+)?(?:extreme\s+)?(?:medium[- ]close(?:[- ]up)?|close[- ]up|'
    r'(?:medium|wide|over[- ]the[- ]shoulder|reverse|insert|establishing|detail|reaction)\s+(?:shot|angle|view))\b'
    r'(?:\s+framing)?(?P<of>\s+(?:of|on)\s+)?',
    re.I,
)
_SUBJECT_EDIT = re.compile(_TO + r'(?=<(?:Subject|Picture) \d+>|BIND_[a-z0-9]+)', re.I)
_NEGATED_CUT = re.compile(r'\b(?:no|not|never|without|avoid)\s+(?:\w+\s+){0,2}$', re.I)


def preserve_shot(text):
    """Use the existing shot for an explicitly described reaction or framing."""
    parts = _PROTECTED.split(text)
    for index in range(0,len(parts),2):
        def write(match, replacement):
            prior = match.string[max(0,match.start()-45):match.start()]
            if _NEGATED_CUT.search(prior):
                return match[0]
            return replacement[:1].upper() + replacement[1:] if match[0][0].isupper() else replacement

        def reaction(match):
            after = 'with the line complete, ' if match['after'] else ''
            return write(match, after + 'keep the existing framing as ' + match['group'] + ' react as a group')

        value = _REACTION_EDIT.sub(reaction, parts[index])
        value = _REACTION_TARGET.sub(lambda m: write(m, 'show ' + m['target'] + ' within the existing framing'), value)
        value = _GROUP_TARGET.sub(lambda m: write(m, 'keep ' + m['target'] + ' within the existing framing'), value)
        value = _FRAMING_EDIT.sub(lambda m: write(m, 'keep the established framing on ' if m['of']
                                                  else 'hold the established framing'), value)
        parts[index] = _SUBJECT_EDIT.sub(lambda m: write(m, 'keep the established framing on '), value)
    return ''.join(parts)
