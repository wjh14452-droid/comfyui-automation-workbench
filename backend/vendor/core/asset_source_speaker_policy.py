"""New-task frozen explicit source-speaker metadata; never mutates source storage."""
from copy import deepcopy
import json
import re
KEY='asset_source_speaker_policy'
POLICY='EXPLICIT_SOURCE_SPEAKER_V1'
NEW_POLICY='EXPLICIT_SOURCE_SPEAKER_COMPAT_V2'
CURRENT_POLICY='EXPLICIT_SOURCE_SPEAKER_DIRECTIONS_V3'
SUPPORTED={POLICY,NEW_POLICY,CURRENT_POLICY}
_MODE=r'(?:V\.?O\.?|O\.?S\.?)'
_PREFIX=re.compile(r'^\s*([^：:\r\n]{1,100})[：:](.*)$',re.S)
_PAREN_CN=re.compile(r'^(.+?)[ \t]*（('+_MODE+r')）$',re.I)
_PAREN_EN=re.compile(r'^(.+?)[ \t]*\(('+_MODE+r')\)$',re.I)
_SEPARATED=re.compile(r'^(.+?)[ \t]+('+_MODE+r')$',re.I)
_ATTACHED_CJK=re.compile(r'^([\u3400-\u9fff·]{1,24})('+_MODE+r')$',re.I)
_PERSON=re.compile(r"(?:[\u3400-\u9fff·]{1,24}|[A-Za-z][A-Za-z'’.-]*(?:[ \t]+[A-Za-z][A-Za-z'’.-]*){0,4})\Z")
_PHYSICAL_HEADERS=frozenset(('屏幕显示','屏显','画面文字','手机显示','手机屏幕','门牌','招牌','路牌','标牌','物件文字','道具文字','屏幕文字','手机文字','消息文字','屏幕','短信','字幕','字卡','文字','screen','caption','subtitle','title','phone screen','text message'))
_METADATA_HEADERS=frozenset(('人物','场景','地点','时间','镜头','画面','备注','音效','音乐','出场人物','场次','角色','scene','location','time','characters','动作','行动','描述','画面描述'))
_GENERIC_VOICES=frozenset(('旁白','解说','narrator','narration','voice-over','voice over'))
_NON_PEOPLE=_PHYSICAL_HEADERS|_METADATA_HEADERS|_GENERIC_VOICES
_NOT_SPEECH_KINDS={'scene','action','physical_text','screen_text','onscreen_text','caption','metadata','author_outline','character_table'}

def enabled(job):
    p,v=job.get('payload',{}),job.get('versions',{})
    if KEY not in p and KEY not in v:return False
    if p.get(KEY) not in SUPPORTED or v.get(KEY)!=p.get(KEY):
        raise ValueError('Asset source speaker policy differs from frozen task versions')
    from asset_rule_stage_scope import frozen as frozen_asset_rules
    if frozen_asset_rules(job) is None:
        raise ValueError('Asset source speaker policy requires the frozen explicit asset rule snapshot')
    return True

def freeze_new(payload,versions):
    from asset_rule_stage_scope import frozen as frozen_asset_rules
    if frozen_asset_rules({'payload':payload,'versions':versions}) is None:
        raise ValueError('Cannot freeze source speaker policy without explicit asset rule snapshot')
    payload[KEY]=versions[KEY]=CURRENT_POLICY

def current_version(job,versions):
    if enabled(job):versions[KEY]=job['payload'][KEY]

def explicit_label(text):
    """Only explicit voice annotation; never split Ivo/Bravo or infer a name."""
    if not isinstance(text,str):return None
    match=_PREFIX.match(text)
    if not match:return None
    label=match[1].strip()
    found=_PAREN_CN.fullmatch(label) or _PAREN_EN.fullmatch(label) or _SEPARATED.fullmatch(label) or _ATTACHED_CJK.fullmatch(label)
    if not found:return None
    name=found[1].strip();mode=re.sub(r'[^A-Z]','',found[2].upper())
    if not _PERSON.fullmatch(name) or name.casefold() in _NON_PEOPLE:return None
    return {'name':name,'mode':mode,'speaker':name+'（'+mode+'）','source_label':label}

def _source_label_parts(text):
    prefix=_PREFIX.match(text) if isinstance(text,str) else None
    label=prefix[1].strip() if prefix else ''
    found=_PAREN_CN.fullmatch(label) or _PAREN_EN.fullmatch(label) or _SEPARATED.fullmatch(label) or _ATTACHED_CJK.fullmatch(label)
    return label,(found[1].strip() if found else label)

def _base_name(label):
    if not isinstance(label,str):return None
    explicit=explicit_label(label+'：')
    if explicit:return explicit['name']
    return label.strip()

def _project_v1(episodes,job):
    """Supplement copy-only speaker/kind metadata; source text/id/offset intact.

    A legacy call returns the original object. New tasks return a copied episode
    view plus diagnostics; this is input construction, never a database edit or
    authority to reinterpret a stored result under a different request identity.
    """
    if not enabled(job):return episodes,[]
    result=deepcopy(episodes);diagnostics=[]
    for episode in result:
        draft=episode.get('draft')
        as_text=isinstance(draft,str)
        if as_text:
            try:draft=json.loads(draft)
            except (ValueError,TypeError):continue
        if not isinstance(draft,dict) or not isinstance(draft.get('blocks'),list):continue
        changed=False
        for block in draft['blocks']:
            if not isinstance(block,dict):continue
            if block.get('analysis_only') is True or block.get('kind') in _NOT_SPEECH_KINDS:continue
            text=block.get('text');parsed=explicit_label(text)
            where={'episode_id':episode.get('episode_id'),'paragraph_id':block.get('id')}
            label,label_base=_source_label_parts(text)
            known_nonperson=label_base.casefold() in _NON_PEOPLE
            unknown_parenthesis=(not block.get('speaker') and any(x in label for x in '（('))
            if parsed is not None or known_nonperson or unknown_parenthesis:
                # Use the same readable body as native asset statistics, which
                # can come from nested production, not just production_text.
                from script_adapter import production_block_text
                try:effective=production_block_text(block)
                except (ValueError,TypeError,KeyError,AttributeError):
                    diagnostics.append({**where,'code':'SOURCE_PRODUCTION_VIEW_INVALID'});continue
                if not effective:continue
                if effective.strip()!=str(text).strip():
                    diagnostics.append({**where,'code':'DIFFERENT_EFFECTIVE_SOURCE_TEXT_NOT_PROJECTED'});continue
            if known_nonperson:
                # Explicit finite metadata headers are source facts, not people.
                # Generic narration remains voice-only and is excluded by the
                # existing exact native statistics narrator label.
                target_speaker='旁白' if label_base.casefold() in _GENERIC_VOICES else ''
                target_kind='dialogue' if target_speaker else 'physical_text' if label_base.casefold() in _PHYSICAL_HEADERS else 'metadata'
                fields=[]
                if block.get('speaker')!=target_speaker:block['speaker']=target_speaker;fields.append('speaker')
                if block.get('kind')!=target_kind:block['kind']=target_kind;fields.append('kind')
                if fields:
                    changed=True;diagnostics.append({**where,'code':'EXPLICIT_SOURCE_SPEAKER_PROJECTED','fields':fields,'source_label':label,'speaker':target_speaker})
                continue
            if parsed is None:
                # Explicit but unsupported parenthetical labels need attention
                # only when no already-typed ordinary speaker owns the line.
                prefix=_PREFIX.match(text) if isinstance(text,str) else None
                label=prefix[1].strip() if prefix else ''
                base=re.split(r'[（(]',label,maxsplit=1)[0].strip()
                if (not block.get('speaker') and any(x in label for x in '（(')
                        and _PERSON.fullmatch(base) and base.casefold() not in _NON_PEOPLE):
                    diagnostics.append({**where,'code':'SOURCE_VOICE_LABEL_UNRESOLVED','source_label':label})
                continue
            if len([line for line in text.splitlines() if line.strip()])>1:
                diagnostics.append({**where,'code':'MULTILINE_SPEAKER_NOT_PROJECTED'});continue
            previous=block.get('speaker')
            if previous and _base_name(previous)!=parsed['name']:
                diagnostics.append({**where,'code':'SOURCE_SPEAKER_METADATA_CONFLICT','source_label':parsed['source_label'],'existing_speaker':previous});continue
            fields=[]
            if previous!=parsed['speaker']:block['speaker']=parsed['speaker'];fields.append('speaker')
            if block.get('kind')!='dialogue':block['kind']='dialogue';fields.append('kind')
            if fields:
                changed=True
                diagnostics.append({**where,'code':'EXPLICIT_SOURCE_SPEAKER_PROJECTED','fields':fields,'source_label':parsed['source_label'],'speaker':parsed['speaker']})
        if as_text and changed:episode['draft']=json.dumps(draft,ensure_ascii=False,separators=(',',':'))
    return result,diagnostics
