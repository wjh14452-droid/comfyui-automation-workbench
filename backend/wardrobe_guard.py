"""Conservative prompt-only handling of directly attributed clothing state."""
import re

_GARMENT = r'(?:dress|gown|robe|coat|jacket|shirt|blouse|skirt|trousers|pants|uniform|suit|outfit|garment|clothes)'
_ADJECTIVE = r'(?:red|blue|white|black|green|yellow|pink|gold|golden|silver|brown|grey|gray|purple|long|short|silk|silken|cotton|wool|lace|formal|casual|embroidered|patterned|floral|velvet|traditional|wedding)'
_DETAIL = r'(?:an?\s+|the\s+)?(?:' + _ADJECTIVE + r'\s+){0,5}' + _GARMENT + r'\b'
_SPEECH = re.compile(r'(<\s*d(?=[\s/>])[^>]*>.*?<\s*/\s*d\s*>)', re.I | re.S)


def pictured_subjects(definitions, images):
    pictured = {str(i) for i, row in enumerate(images, 1) if row.get('asset_type') == 'LOOK'}
    result = set()
    for row in str(definitions or '').splitlines():
        match = re.match(r'\s*(<Subject\s+\d+>)\s+is\s+.*?\bin\s+<Picture\s+(\d+)>', row, re.I)
        if match and match.group(2) in pictured:
            result.add(match.group(1))
    return result


def clean_visual(text, labels):
    """Only rewrite a directly attributed, unambiguous state; never touch <d> speech."""
    if not isinstance(text, str) or not labels:
        return text
    chunks = _SPEECH.split(text)
    for index in range(0, len(chunks), 2):
        for label in sorted(labels, key=len, reverse=True):
            owner = re.escape(label)
            english = re.compile(r'(' + owner + r')\s+(?:is\s+wearing|wears|is\s+dressed\s+in|is\s+clad\s+in)\s+' + _DETAIL, re.I)
            chunks[index] = english.sub(lambda m: m.group(1) + ' matches the reference appearance', chunks[index])
            # Only a simple standing/sitting pose followed by a possessive
            # bath towel is unambiguously a worn appearance here. Do not
            # remove arbitrary "in a coat" phrases: those may describe an action.
            towel = re.compile(r'(' + owner + r'\s+(?:is\s+)?(?:standing|sitting)(?:\s+(?:on\s+the\s+(?:left|right)|at\s+the\s+(?:left|right)))?)\s+in\s+(?:his|her|their)\s+bath\s+towel\b', re.I)
            chunks[index] = towel.sub(lambda m: m.group(1), chunks[index])
            chinese = re.compile(r'(' + owner + r')\s*(?:身穿|穿着)(?:红色|蓝色|白色|黑色|绿色|黄色|粉色|金色|紫色|红|蓝|白|黑|绿|黄|粉|金|紫|长款|短款|丝质|棉质|绣花|华丽|古代){0,3}(?:长裙|裙子|礼服|婚纱|外套|制服|衣服|衣裳|长袍|袍子|衬衫|西装|裤子)')
            chunks[index] = chinese.sub(lambda m: m.group(1) + '保持参考图造型', chunks[index])
    return ''.join(chunks)


def clean_group_description(text):
    """Strip clear clothing state only when another member-identifying cue remains."""
    if not isinstance(text, str) or not text.strip():
        return text
    chinese = bool(re.match(r'^(?:身穿|穿着)', text.strip()))
    prefixed = '<Subject 999>' + ('' if chinese else ' is ') + text.strip()
    cleaned = clean_visual(prefixed, {'<Subject 999>'})
    if cleaned == prefixed:
        return text
    marker = '<Subject 999>保持参考图造型' if chinese else '<Subject 999> matches the reference appearance'
    remainder = cleaned[len(marker):].strip(' ;；,.，。')
    if not remainder:
        raise ValueError('共享群像成员仅靠服装区分，去除服装描述后无法可靠绑定人物；请补充画面位置等非服装识别信息。')
    return ('保持参考图造型；' if chinese else 'matches the reference appearance; ') + remainder
