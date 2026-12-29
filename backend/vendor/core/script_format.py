"""Lossless text import and API-labelled script structure. Model never supplies body text."""
import codecs
import hashlib
import io
import json
import re
import zipfile
from xml.etree import ElementTree as ET

VERSION = 2
KINDS = {'episode','scene','dialogue','speaker','action','narration','context','blank','unknown'}
EPISODE = re.compile(r'^\s*(?:#{1,6}\s*)?(?:第\s*[0-9一二三四五六七八九十百零〇两]+\s*集|EP(?:ISODE)?\s*\d+)',re.I)


def digest(text): return hashlib.sha256(text.encode('utf8')).hexdigest()


def decode_text(raw):
    if raw.startswith(codecs.BOM_UTF8): text,encoding=raw.decode('utf-8-sig'),'UTF-8 BOM'
    elif raw.startswith((codecs.BOM_UTF16_LE,codecs.BOM_UTF16_BE)): text,encoding=raw.decode('utf-16'),'UTF-16 BOM'
    else:
        try: text,encoding=raw.decode('utf8'),'UTF-8'
        except UnicodeDecodeError:
            try: text,encoding=raw.decode('gb18030'),'GB18030 / GBK'
            except UnicodeDecodeError as exc: raise ValueError('无法可靠解码 TXT，请另存为 UTF-8 后导入') from exc
    validate_text(text)
    return text,encoding


def validate_text(text):
    if not text.strip(): raise ValueError('没有提取到正文；若是扫描图片，请先转换为可复制文字')
    if len(text)>2_000_000: raise ValueError('正文超过 200 万字符，请拆分为多个项目，系统不会截断正文')
    if '\ufffd' in text or any(ord(c)<32 and c not in '\n\r\t' for c in text): raise ValueError('正文含乱码或异常控制字符，请检查文件编码或另存为 UTF-8')


def read_docx(raw):
    ns='{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            info=archive.getinfo('word/document.xml')
            if info.file_size>40*1024*1024: raise ValueError('Word 正文解压后过大')
            root=ET.fromstring(archive.read(info))
            # Word stores decorative horizontal rules as legacy VML pictures.
            # Ignore only positively identified rules with no text or image
            # source; ordinary pictures and text boxes still require review.
            office='{urn:schemas-microsoft-com:office:office}'
            vml='{urn:schemas-microsoft-com:vml}'
            relationships='{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
            for parent in root.iter():
                for child in list(parent):
                    if child.tag != ns+'pict': continue
                    shapes=list(child)
                    decorative=(len(shapes)==1 and shapes[0].tag==vml+'rect'
                                and shapes[0].get(office+'hr') in {'t','true','1'}
                                and not any(n.tag in {ns+'t',ns+'txbxContent',vml+'textbox'} for n in child.iter())
                                and not any(n.get(k) for n in child.iter() for k in ('src',relationships+'id',relationships+'embed',relationships+'link',office+'relid')))
                    if decorative: parent.remove(child)
            if next(root.iter(ns+'drawing'), None) is not None or next(root.iter(ns+'pict'), None) is not None or next(root.iter(ns+'txbxContent'), None) is not None:
                raise ValueError('Word 含图片或文本框，无法确认是否包含剧本正文；请导出完整纯文字 TXT 后导入')
            if next(root.iter(ns+'del'), None) is not None or next(root.iter(ns+'ins'), None) is not None:
                raise ValueError('Word 含未接受的修订，请先在 Word 确认修订后导入')
            if next(root.iter(ns+'footnoteReference'), None) is not None or next(root.iter(ns+'endnoteReference'), None) is not None:
                raise ValueError('Word 含脚注或尾注，请将其中的剧本内容移入正文后导入')
        lines=[]
        for paragraph in root.iter(ns+'p'):
            parts=[]
            for node in paragraph.iter():
                if node.tag==ns+'t': parts.append(node.text or '')
                elif node.tag==ns+'tab': parts.append('\t')
                elif node.tag in {ns+'br',ns+'cr'}: parts.append('\n')
            lines.append(''.join(parts))
        text='\n'.join(lines);validate_text(text);return text
    except (zipfile.BadZipFile,KeyError,ET.ParseError) as exc: raise ValueError('无法读取 DOCX 正文，请检查文件是否损坏；旧版 .doc 需另存为 .docx') from exc


def blocks(text):
    result=[];offset=0
    for line in text.splitlines(keepends=True):
        # An unusually long paragraph is segmented by offsets, never truncated.
        for start in range(0,len(line),2500):
            part=line[start:start+2500]
            result.append({'id':f'P{len(result)+1:06d}','start':offset,'end':offset+len(part),'text':part})
            offset+=len(part)
    assert ''.join(b['text'] for b in result)==text
    return result


def batches(items,limit=7000):
    current=[];size=0
    for item in items:
        if current and (size+len(item['text'])>limit or len(current)>=60):
            yield current;current=[];size=0
        current.append(item);size+=len(item['text'])
    if current: yield current


def validate_labels(items, raw, source):
    rows=raw.get('blocks') if isinstance(raw,dict) else None
    if not isinstance(rows,list) or [r.get('id') if isinstance(r,dict) else None for r in rows]!=[b['id'] for b in items]:
        raise ValueError('整理结果存在段落遗漏、重复或顺序变化；原文未修改，请重试该段')
    result=[]
    for b,r in zip(items,rows):
        if set(r)-{'id','kind','speaker','uncertain'}: raise ValueError('整理接口返回了正文或未允许的字段；只接受结构标记，不接受改写内容')
        kind=r.get('kind');speaker=r.get('speaker','');uncertain=r.get('uncertain',False)
        if kind not in KINDS or not isinstance(speaker,str) or not isinstance(uncertain,bool): raise ValueError('整理结果的类型、人物或疑问标记无效')
        if not b['text'].strip(): kind='blank'
        if kind=='episode' and not EPISODE.match(b['text']): uncertain=True
        if kind=='unknown' or (kind=='dialogue' and not speaker): uncertain=True
        if speaker and speaker not in source: raise ValueError('整理结果新增了原文不存在的说话人')
        result.append({**b,'kind':kind,'speaker':speaker,'uncertain':uncertain})
    return result


def assemble(source, records):
    if ''.join(b['text'] for b in records)!=source or [b['id'] for b in records]!=[b['id'] for b in blocks(source)]:
        raise ValueError('原文一致性校验失败：存在修改、遗漏、重复或顺序变化')
    # Text is always recovered by source offsets, never from model-generated fields.
    if any(source[b['start']:b['end']]!=b['text'] for b in records): raise ValueError('段落位置校验失败')
    episodes=[];context=[];current=None
    for b in records:
        if b['kind']=='episode' and not b['uncertain']:
            current={'name':b['text'].strip(),'block_ids':[],'text':''};episodes.append(current)
        if b['kind']=='context': context.append(b['text']);continue
        if current is None:
            # Keep preamble; without explicit episode headings, do not invent multiple episodes.
            if not episodes: current={'name':'未分集正文','block_ids':[],'text':''};episodes.append(current)
        current['block_ids'].append(b['id']);current['text']+=b['text']
    # Whitespace-only preambles do not become a production episode.
    episodes=[e for e in episodes if e['text'].strip()]
    issues=[{'id':b['id'],'text':b['text'],'kind':b['kind'],'speaker':b['speaker']} for b in records if b['uncertain']]
    if not episodes:
        for b in records:
            if b['text'].strip():
                b['uncertain']=True
        issues=[{'id':b['id'],'text':b['text'],'kind':b['kind'],'speaker':b['speaker']} for b in records if b['uncertain']]
    return {'version':VERSION,'source_sha256':digest(source),'blocks':records,'episodes':episodes,'context':''.join(context),'issues':issues,'status':'needs_review' if issues else 'passed','exact_match':True}
