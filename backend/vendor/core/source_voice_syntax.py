"""Explicit screenplay voice syntax. Pure; never changes source body or guesses identity."""
import re
PERSON=re.compile(r"(?:[\u3400-\u9fff·]{1,24}|[A-Za-z][A-Za-z'’.-]*(?:[ \t]+[A-Za-z][A-Za-z'’.-]*){0,4})\Z")
PREFIX=re.compile(r'^\s*([^：:\r\n]{1,120})[：:](.*)$')
ANNOTATION=re.compile(r'[ \t]*[（(]([^（）()\r\n]{1,30})[）)][ \t]*')
VOICE={'os':'internal','内心':'internal','内心os':'internal','内心独白':'internal','心声':'internal','internal':'internal','thought':'internal','thoughts':'internal','innermonologue':'internal',
       'o.s.':'offscreen','o.s':'offscreen','vo':'offscreen','v.o.':'offscreen','v.o':'offscreen','画外':'offscreen','画外音':'offscreen','画外对白':'offscreen','电话':'offscreen','电话中':'offscreen','voiceover':'offscreen','offscreen':'offscreen','offscreenvoice':'offscreen','onphone':'offscreen'}

# A bounded performance grammar; no arbitrary annotation becomes a voice mode.
# Keep the exact annotation in the source view and equivalence proof.
PERFORMANCE=re.compile(r'惊喜|惊|疑惑|不屑|焦急|担忧|宠溺|急|叹息|摇头|拍|伸懒腰|笑|哭|怒|愁|皱眉|点头|叹气|喘气|哽咽|咬牙|低头|抬头|转身|起身|坐|蹲|躺|挥手|招手|攥|握|抚摸|拥抱|推开|跑|走|望|看|瞪|闭眼|睁眼|停顿|犹豫|沉默|轻声|小声|大声|喊|吼|冷冷|温柔|认真|坚定|无奈|害羞|紧张|害怕|欣慰|激动|平静|吃惊|疲惫|虚弱|开心|伤心|悲伤|失望|恼|愤|疼|痛|轻蔑|得意|嘲讽|低沉|颤抖|颤声|沙哑')
VOICE_AMBIGUITY=re.compile(r'声源|画外|旁白|配音|内心|心声|独白|电话|声音|[A-Za-z]',re.I)
PERFORMANCE_TEXT=re.compile(r'[\u3400-\u9fff·，、,。！!？?\s]{1,30}\Z')

def performance(value):
    return bool(PERFORMANCE_TEXT.fullmatch(value) and not VOICE_AMBIGUITY.search(value) and PERFORMANCE.search(value))

def parse_label(label,*,allow_plain=True):
    if not isinstance(label,str):return None
    original=label;label=label.strip();first=re.search('[（(]',label)
    voice=None;directions=[]
    if first:
        name=label[:first.start()].strip();suffix=label[first.start():];annotations=[];end=0
        for match in ANNOTATION.finditer(suffix):
            if match.start()!=end:raise ValueError('UNSUPPORTED_SOURCE_VOICE_LABEL')
            key=re.sub(r'[ \t_\-]+','',match[1]).casefold();mode=VOICE.get(key)
            if mode is None:
                if not performance(match[1]):raise ValueError('UNSUPPORTED_SOURCE_VOICE_LABEL')
                directions.append(match[1])
            else:annotations.append(mode)
            end=match.end()
        if end!=len(suffix) or len(set(annotations))>1:raise ValueError('CONFLICTING_SOURCE_VOICE_LABELS')
        voice=annotations[0] if annotations else None
    else:
        found=re.fullmatch(r'(.+?)[ \t]+(V\.?O\.?|O\.?S\.?)',label,re.I) or re.fullmatch(r'([\u3400-\u9fff·]{1,24})(V\.?O\.?|O\.?S\.?)',label,re.I)
        if found:name=found[1].strip();voice=VOICE.get(found[2].casefold())
        else:name=label
    if not PERSON.fullmatch(name) or (voice is None and not allow_plain):return None
    return {'name':name,'voice_mode':voice,'label':original,'directions':directions,'speaker':name+('（OS）' if voice=='internal' else '（VO）' if voice=='offscreen' else '')}

def line(text):
    match=PREFIX.match(text) if isinstance(text,str) else None
    if not match:return None
    parsed=parse_label(match[1])
    if parsed is None:return None
    return {**parsed,'body':match[2].strip()}

def units(text):
    if not isinstance(text,str):raise ValueError('SOURCE_TEXT_NOT_STRING')
    rows=[]
    for index,value in enumerate(text.splitlines()):
        if not value.strip():continue
        parsed=line(value)
        if parsed is None:raise ValueError('MULTILINE_SOURCE_STRUCTURE_UNRESOLVED')
        rows.append({**parsed,'line_index':index})
    return rows

def equivalent(raw,effective):
    """Only label aliases, duplicate equal voice tags and delimiter-edge space.

    Every utterance body, punctuation, speaker and line order must match. Do not
    strip arbitrary internal whitespace, translate, merge lines or remove actions.
    """
    a,b=units(raw),units(effective)
    return bool(a) and len(a)==len(b) and all((x['name'],x['voice_mode'],x['directions'],x['body'])==(y['name'],y['voice_mode'],y['directions'],y['body']) for x,y in zip(a,b))
