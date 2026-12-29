"""Recognize exact published rule bodies, independently of display filenames.

Pure new-task compatibility. No files, queues or stored Skills are written.
Unknown/custom text is never cropped, replaced, or declared an official rule.
"""
import hashlib

POLICY='PUBLISHED_ASSET_BODY_COMPATIBILITY_V1'
# Public seq8..seq19 rule body, UTF-8 BOM/outer whitespace removed by upload.
# Only CRLF vs LF is canonicalized for recognition; all actual source hashes stay frozen.
PUBLISHED_V6_BODY_SHA256='d2cef7fb24d228e5c4f036d01c8ef4e8f43b57455a6292c965fc54707092dcda'

def _sha(text):
    return hashlib.sha256(text.encode('utf8')).hexdigest()

def _parts(snapshot):
    """Invert only the native, provenance-bound scoped Skill wrapper.

    Every body is matched to its own selected document/section hash. Ambiguous
    wrappers, custom headers and guessed boundaries fail closed.
    """
    provenance=snapshot.get('provenance')
    text=snapshot.get('content')
    if not isinstance(text,str) or not isinstance(provenance,list) or not 1<=len(provenance)<=32:
        return None
    heads=[]
    for row in provenance:
        if not isinstance(row,dict) or row.get('stage')!='asset':return None
        name=row.get('name')
        if not isinstance(name,str) or not name or any(c in name for c in '\r\n\0'):return None
        if row.get('selection') not in {'explicit_document_stage','explicit_legacy_section'}:return None
        heads.append('[Skill: '+name+']\n')
    cursor=0;result=[]
    for index,(row,head) in enumerate(zip(provenance,heads)):
        prefix=head if index==0 else '\n\n'+head
        if not text.startswith(prefix,cursor):return None
        start=cursor+len(prefix)
        end=text.find('\n\n'+heads[index+1],start) if index+1<len(heads) else len(text)
        if end<start:return None
        body=text[start:end]
        expected=row.get('section_sha256') if row.get('selection')=='explicit_legacy_section' else row.get('original_content_sha256')
        if not isinstance(expected,str) or _sha(body)!=expected:return None
        result.append((start,end,body));cursor=end
    if cursor!=len(text):return None
    return result

def upgrade_official_scope(snapshot,transform,has_conflict):
    """Return a replacement only for exact published V6 body/bodies.

    Unrelated customer prose is retained byte-for-byte. Its own fixed counts
    still need an explicit conflict resolution; an official block is not a
    license to strip or override another document.
    """
    parts=_parts(snapshot)
    if parts is None:return None
    known=[]
    for start,end,body in parts:
        normalized=body.replace('\r\n','\n')
        if _sha(normalized)==PUBLISHED_V6_BODY_SHA256:
            known.append((start,end,body))
        elif has_conflict(body):
            return None
    # Multiple enabled official copies should be reconciled by the signed
    # default-rule installer, not silently removed from a frozen context.
    if len(known)!=1:return None
    start,end,body=known[0]
    replacement=transform(body)
    if not isinstance(replacement,str) or not replacement or has_conflict(replacement):return None
    result=snapshot['content'][:start]+replacement+snapshot['content'][end:]
    return result

def conflict_message(snapshot):
    names=[]
    for row in snapshot.get('provenance',[]):
        if isinstance(row,dict) and isinstance(row.get('name'),str):
            name=row['name'].replace('\r',' ').replace('\n',' ')[:100]
            if name not in names:names.append(name)
    suffix='（当前规则：'+'、'.join(names[:4])+'）' if names else ''
    return '资产规则含未统一的固定造型数量'+suffix+'；官方默认规则可随签名更新升级，自定义数量规则需明确核对后生成新版本。原规则及旧任务已保留，未裁剪客户正文，未发送请求。'
