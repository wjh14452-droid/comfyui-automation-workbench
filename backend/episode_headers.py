"""Recognise episode headings without treating closing markers as new episodes."""
import re

_NUMERALS='0-9零〇一二两三四五六七八九十百千'
_HEADER=re.compile(r'(?m)^[^\S\r\n]*第[^\S\r\n]*(?P<number>['+_NUMERALS+r']+)[^\S\r\n]*(?:集|话(?=$|[^\S\r\n]|[:：.\-—（(]))(?P<suffix>[^\r\n]*)')
_EP_HEADER=re.compile(r'(?im)^[^\S\r\n]*EP(?:ISODE)?[^\S\r\n]*[._-]?[^\S\r\n]*(?P<number>[0-9]+)(?=$|[^\S\r\n]|[:：.\-—（(])(?P<suffix>[^\r\n]*)')
_CLOSING=re.compile(r'^[\s：:—\-]*(?:[（(\[]?[\s]*(?:本集)?(?:结束|完结|完毕|完|终)[\s]*[）)\]]?)[\s。.!！…·]*$')
_EN_CLOSING=re.compile(r'^[\s：:—\-]*(?:[（(\[]?\s*(?:end|the end|finished)\s*[）)\]]?)[\s。.!！…·]*$',re.I)


def is_closing(match):
    return bool(_CLOSING.fullmatch(match.group('suffix')) or _EN_CLOSING.fullmatch(match.group('suffix')))


def headings(text):
    return sorted((m for regex in (_HEADER,_EP_HEADER) for m in regex.finditer(text) if not is_closing(m)),key=lambda m:m.start())


def is_heading(text):
    match=_HEADER.match(text) or _EP_HEADER.match(text)
    return bool(match and not is_closing(match))


def number(value, fallback):
    if value.isdecimal():return int(value)
    digits={'零':0,'〇':0,'一':1,'二':2,'两':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'九':9}
    units={'十':10,'百':100,'千':1000}
    if all(c in digits for c in value):
        return int(''.join(str(digits[c]) for c in value))
    total=0;current=0
    for char in value:
        if char in digits:current=digits[char]
        elif char in units:total+=(current or 1)*units[char];current=0
        else:return fallback
    return total+current
