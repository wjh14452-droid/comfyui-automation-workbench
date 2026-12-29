"""Shot ownership for physical action. Speech and source paragraph IDs stay immutable."""
from collections import Counter
import re

CUE_RULE = ('required_action_clauses 按原文顺序列出可分配的动作。一次动作只在执行它的镜头落实，后续镜头承接结果。'
            '同一原文段落跨镜时，在各自 director_plan 用 [ACTION P000005.1] 形式标明本镜实际发生的项，点后从1编号，'
            '按发放的顺序编号，不能自编编号。同一项可跨相邻镜头或段落完成，起镜标一次，下一镜引用同一 paragraph_id，'
            '写清从上一镜哪一步接到什么结果，不重领编号、不重演。独占一镜的段落只需引用 paragraph_id。'
            '逗号拆出的短语可以同镜连续完成，保持原主体和因果关系，提示词中不念动作。')

# An addressable unit is a source span, not a required cut. Keep the original
# punctuation, quote, names, numbers and directions intact. Existing receipts
# keep the numbered list they were sent.
_PAIRS = dict(zip('“‘「『《【（(［["', '”’」』》】）)］]"'))
_BREAK = re.compile(
    r'^(?:随后|接着|随即|紧接|下一秒|这时|与此同时|此时|忽然|突然|转而|继而|然后|'
    r'两人|二人|另一|人群|众人|对方|[他她]|而[另其她他]|'
    r'扬起|抬起|一把|放下|伸手|起身|转身|接过|退开|扑向|冲向|走向|跑向|停下|松开)'
    r'|^(?:meanwhile|then|suddenly|he|she|they|as soon as)\b', re.I)
_SHORT_BEAT = re.compile(r'^(?:抬手|扭头|转头|回头|低头|抬头|起身|转身|伸手|松手|跪下|坐下|站起)(?:$|[向冲朝去把将一看对望就再])')


def action_clauses(text):
    """Split long chains selectively, never split parentheticals or screen text."""
    units, stack, start = [], [], 0
    for i,c in enumerate(text):
        if stack and c == stack[-1]:
            stack.pop()
        elif c in _PAIRS:
            stack.append(_PAIRS[c])
        elif not stack:
            if c in ',，':
                left = text[start:i].strip()
                right = re.split(r'[，,。！？；!?;]',text[i+1:],maxsplit=1)[0].strip()
                if not (len(left)>=4 and _SHORT_BEAT.match(right)) and (len(left)<4 or len(right)<4 or
                        (left[-1].isdigit() and right[0].isdigit()) or
                        not (_BREAK.match(right) or (len(left)>=7 and len(right)>=7 and
                             re.search(r'[\u3400-\u9fff]',right)))):
                    continue
            elif c=='.':
                if (i+1<len(text) and not text[i+1].isspace()) or re.search(
                        r'(?:\b(?:Mr|Ms|Mrs|Dr|Prof|St|Jr|Sr)|\b[A-Z]|(?:\b[A-Za-z]\.)+[A-Za-z])$',text[start:i]):
                    continue
            elif c not in '。！？；!?;':
                continue
            if i+1<len(text) and text[i+1] in '。！？.!?':
                continue
            chunk=text[start:i+1].strip()
            if re.search(r'\w',chunk):
                units.append(chunk)
                start=i+1
    tail=text[start:].strip()
    if tail:
        if units and not re.search(r'\w',tail):
            units[-1]+=tail
        else:
            units.append(tail)
    return units


# Overlapping paragraphs refer to a window, not permission to play everything
# on its first frame. Use the director's explicit cues first. In unmarked
# historical plans, weight the distinctive wording of the authored action,
# ignoring asset IDs, end states, and camera metadata.
_META=re.compile(r'\[ACTION [^]]+\]|(?:OFFSCREEN|PERSON)\([^()]*\)|\b(?:BIND|CHR|LOOK|PROP|LOC)_[A-Za-z0-9_]+',re.ASCII)
_WORD=re.compile(r'[\u3400-\u9fff]+|[a-zA-Z]{3,}')
_HOLD=re.compile(r'已经|仍然|依旧|维持|保持|(?:仍|已)在|不再|接前|延续|继续|承接|\b(?:already|remains?|still|continues?|keeps?)\b',re.I)
_CONTINUE=re.compile(r'承接|紧接|接续|接上|接前|接起|延续|继续|顺势|从刚|接PERSON\(|\b(?:continu\w*|pick[s]? up|mid-motion|follow[s]? through)\b',re.I)
_REPEAT=re.compile(r'再次|再来一次|重新|第二次|又一次|(?<!不)(?<!勿)重[拍演做]|\b(?:again|repeats?|replays?)\b',re.I)


def continues(before, after):
    """Only adjacent views of an already identified performance can share a cue."""
    if not before.get('scene_ref') or before['scene_ref']!=after.get('scene_ref'):
        return False
    a,b = (s.get('director_plan') or '' for s in (before,after))
    if not _CONTINUE.search(b) or _REPEAT.search(b):
        return False
    actors = [set(re.findall(r'PERSON\(([^()]+)\)',s)) for s in (a,b)]
    if all(actors) and actors[0].isdisjoint(actors[1]):
        return False
    def performed(s):
        return re.sub(r'[\W_]+','',_CONTINUE.sub('',_META.sub('',s))).casefold()
    return bool(performed(a) and performed(b) and performed(a)!=performed(b))


def split_performance(clause, before, after, extra):
    """Return verbatim slices only when the cut has a source-supported boundary."""
    plan=after['director_plan']
    # A turn toward someone can finish before the line starts. Keep the vocal
    # verb with the speaking shot, preserving the words of the issued clause.
    if (not before.get('dialogue') and after.get('dialogue')
            and re.search(r'开口|喊出|说完|吼出|怒斥|质问|发声',plan)):
        match=re.search(r'(?:扭头|转头|转身|回头|抬头|低头)(?=(?:冲|朝|对|向)[^，。；！？]{0,12}(?:喊|吼|说|问|叫|骂))',clause)
        turn=('扭头','转头','回头')
        if match and (match[0] in before['director_plan'] or
                      (match[0] in turn and any(t in before['director_plan'] for t in turn))):
            return [clause[:match.end()],clause[match.end():]]
    parts=action_clauses(clause)
    if not extra and len(parts)==2:
        tail=parts[1].strip('，,。！？；!?; ')
        if len(tail)>=2 and tail[:2] in plan:
            return parts
    return None


def _terms(s):
    result=set()
    for word in _WORD.findall(_META.sub(' ',s)):
        if word.isascii():
            if word.lower() not in {'the','with','from','and','same','shot','camera','frame'}:
                result.add(word.lower())
        else:
            result.update(word[i:i+2] for i in range(len(word)-1))
    return result


def _evidence(shot):
    action, held = set(), set()
    for part in re.split(r'[，,。；;.!？\n]',shot.get('director_plan') or ''):
        (held if _HOLD.search(part) else action).update(_terms(part))
    return action, held, _terms(shot.get('description') or '')

def shot_targets(clauses, targets, explicit, shots):
    """Prefer the named performance. Fit remaining cues in narrative order.

    Only when equivalent candidates have no positive evidence, spread the
    ordered clauses over the available window. This is not an acceptance gate.
    A deliberately non-linear author cue always wins over inferred order.
    """
    size=len(targets)
    if size==1:
        return [targets[0]]*len(clauses)
    if len(explicit)==len(clauses):
        return [explicit[i] for i in range(len(clauses))]
    evidence=[_evidence(shots[t]) for t in targets]
    freq=Counter(w for a,h,d in evidence for w in (a|h|d))
    def score(words,j):
        a,h,d=evidence[j]
        return sum((3*(w in a)+2*(w in d)+.35*(w in h))/freq[w]
                   for w in sorted(words & (a|d|h)))
    # Ordered dynamic programme. Store the best predecessor for each option.
    previous={0:0.}
    parents=[]
    for i,clause in enumerate(clauses):
        preferred=round(i*(size-1)/max(1,len(clauses)-1))
        words=_terms(clause)
        current={}
        links={}
        best=None
        for j,t in enumerate(targets):
            if j in previous and (best is None or previous[j]>previous[best]):
                best=j
            if best is None or (i in explicit and explicit[i]!=t):
                continue
            current[j]=previous[best]+score(words,j)-.02*abs(preferred-j)/size
            links[j]=best
        if not current:
            # A deliberately reordered cue: preserve its ownership, never
            # silently move a locked action to a different shot.
            return [explicit.get(k, targets[max(range(size),key=lambda j:score(_terms(c),j))])
                    for k,c in enumerate(clauses)]
        parents.append(links)
        previous=current
    point=max(previous,key=previous.get)
    order=[]
    for links in reversed(parents):
        order.append(targets[point])
        point=links[point]
    return order[::-1]
