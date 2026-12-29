"""One role reference per participant. A role in a voice cue is never a second actor."""
import re

EXTRA_RULE = '原稿动作明确、本场未分配个人或群像编号且不发言的临时群演，写“无对白＋原称谓”、位置、动作和可见范围。原稿未定人数不硬定，不借别场编号、图或声源。'
ROLE_RULE = (
    '同名或同职时，导演描述用本场原稿动作或本句锁定发言人对应的 PERSON(person_ref)。'
    '同一指代只写一次编号，发言写动作即可，不重复姓名、职务或声源称谓。'
    '画外、内心与现场声都沿用本句身份，称谓不新增人物、造型或声音。'
    '其他动作、听者与受话人另按各自证据标明，不能沿用说话人的编号。' + EXTRA_RULE
)

# Only these syntactic joins identify *one* actor. The token must touch the
# descriptor and be outside quoted text. Never search the whole shot for a
# convenient ID, or treat "A hears B", "A looks at B" as a single person.
_VOICE_LINK = re.compile(
    r'PERSON\((?P<ref>[A-Za-z0-9_]+)\)\s*'
    r'(?:以|用|沿用|使用|采用|保持|按)\s*'
    r'(?:(?:已?锁定|原定|既定|原有|指定|对应|本句|原稿|本镜|画外|场外|现场|内心|旁白|电话)(?:的)?\s*)*$')
_VOICE_NOUN = re.compile(r'\s*(?:的\s*)?(?:声源|声音|音色|嗓音|人声|画外音|配音)')
_VOICE_ACTION = re.compile(
    r'\s*(?:(?:以|的|作为)?(?:画外音?|画外声|场外音|电话声|内心声|旁白|原声)(?:音|声)?|的?(?:声源|声音|嗓音))?'
    r'(?:开口|说话|说道|回答|回应|应声|喊道|问道|发问|报告|惊呼|喊出|出声|发声|呼喊|低语|低声说|高声喊|高喊|答道|喝道)')
_OTHER = re.compile(r'(?:另一|另外一|其他|其余|第二|两|几|多|各|所有|一群|一众)\s*[名位个]?\s*$')


def linked_voice(text, start, end, owners, scope, speakers):
    """Return a replacement for an appositive title, not its speaker marker."""
    if not _VOICE_NOUN.match(text, end):
        return None
    link = _VOICE_LINK.search(text, 0, start)
    if not link:
        return None
    ref = link['ref']
    if ref not in owners or (scope is not None and ref not in scope):
        raise ValueError('导演描述人物名称与所写编号不一致：'+ref)
    if ref not in speakers:
        raise ValueError('导演描述声源与本镜锁定发言人不一致：'+ref)
    # The original PERSON marker will be compiled exactly once. Keep the
    # delivery qualifier, physical action, words and all references intact.
    return ''


def speaking_role(before, after, owners, scope, speakers):
    """Only a speech predicate can use an unannotated title as its subject."""
    if not _VOICE_ACTION.match(after) or _OTHER.search(before):
        return None
    candidates = owners.intersection(speakers)
    if scope is not None:
        candidates.intersection_update(scope)
    return next(iter(candidates)) if len(candidates)==1 else None


SERVICE_ROLE = re.compile(r'医生|大夫|护士|保安|保镖|护卫|侍卫|警察|服务员|司机|记者|助理|秘书')

_GROUP_ROLE = re.compile(r'(?:集团)?(?:年轻)?员工|警察|保安|侍卫|护卫|保镖|宾客|记者|村民|观众')

# Only an actor performing a physical action in the frozen source qualifies.
# Do not turn names in dialogue, requests, quoted captions or negations into cast.
_EXTRA_SUBJECT = re.compile(
    r'(?:(?:^|[。！？；;，,\n])\s*[▲△◆●▼◇]?\s*|(?<=[处边外侧旁前后内中上下里口的])(?=[一二两三四五六七八九十百几数多\d]+[名位个]))'
    r'(?:(?P<count>[一二两三四五六七八九十百几数多\d]+)\s*[名位个]\s*)?'
    r'(?P<role>[\u4e00-\u9fff]{2,12}?)(?:们)?'
    r'(?=(?:立即|随即|一同|一起|同时|快步|缓缓|纷纷|迅速|从[^，。；\n]{1,8}?)?'
    r'(?:上前|上来|走[进向到出上过来近开]|进[入来场]|冲[进上向出]|靠近|赶到|跑[向进来]|'
    r'围[上观住拢]|涌[入进]|抬[起走着]|搬[起走运]|扶|搀|拖|拦|押|递|端|推|拉|'
    r'站[在立定]|聚[在集]|出现|退[下出到]|离开|鼓(?:起|了)?掌|鞠躬|行礼|点头|挥手|摆手|示意|伸手|抬手|招手))')
_QUOTED_SOURCE = re.compile(r'“[^”]*”|「[^」]*」|"[^"\n]*"|《[^》]*》')
_ROLE_END = re.compile(r'(?:群像|群体|群组|若干|们|[甲乙丙丁戊A-E])$')
_SILENT_EXTRA = re.compile(
    r'(?:无对白|无台词|不发言|不说话|未具名|不具名|未指名|匿名)(?:的)?'
    r'(?:[一二两三四五六七八九十几数多\d]+[名位个])?(?:临时)?(?:背景)?\s*$')
_UNCOUNTED = re.compile(r'(?:原文|原稿)?(?:未定数|未定人数|未注明人数|人数未明)的?\s*$')
_VOCAL = re.compile(r'(?:的)?(?:声音|声源|画外音|音色|台词|对白|开口|发声|说|喊|叫|问|答|回应|应声|惊呼|报告|低语|高呼|喝道|下令)')


def group_subjects(action):
    for subject in _EXTRA_SUBJECT.finditer(_QUOTED_SOURCE.sub('□', action)):
        role, count = subject['role'], subject['count']
        # A position can precede the counter (e.g. 门口的两名员工).
        if not count:
            placed = re.search(r'[处边外侧旁前后内中上下里口的]([一二两三四五六七八九十百几数多\d]+)[名位个](.{2,})$', role)
            if placed:
                count, role = placed.groups()
        yield role, count


def counted_group(role, count):
    return bool(count and count not in ('一', '1') and _GROUP_ROLE.fullmatch(role))


def unissued_role(role, labels, scope, crowds):
    """Use the scene's full roles, including numbered members and qualified groups."""
    if scope is None:
        return False
    def stems(ref):
        for label in labels.get(ref, ()):
            yield _ROLE_END.sub('', re.split(r'[（(]', label, 1)[0].strip())
    if any(stem.endswith(role) for ref in scope for stem in stems(ref)):
        return False
    # Require evidence that this alias denotes a role, not a named lead.
    if SERVICE_ROLE.fullmatch(role) or _GROUP_ROLE.fullmatch(role) or any(role in labels.get(ref, ()) for ref in crowds):
        return True
    for names in labels.values():
        for label in names:
            if label.startswith(role) and _ROLE_END.fullmatch(re.split(r'[（(]', label[len(role):], 1)[0]):
                return True
    return False


def silent_extra(text, start, end, name):
    """A quantity note may introduce a silent group in the same phrase."""
    before, after = text[:start], text[end:]
    if _UNCOUNTED.search(before):
        repeat = re.match(r'(?:中|里)?(?:安排|选取|取)?[一二两三四五六七八九十几数多\d]+[名位个]'
                          r'(?:无对白|无台词)(?:的)?(?:临时)?(?:背景)?'+re.escape(name), after)
        if not repeat:
            return False
        after = after[repeat.end():]
    elif not _SILENT_EXTRA.search(before):
        return False
    clause = re.split(r'[，,。；;！？\n]', after, 1)[0]
    return not (re.match(r'\s*(?:[甲乙丙丁戊A-E]|之一|中的一|[：:])', after)
                or _VOICE_ACTION.match(after) or _VOCAL.search(clause))
