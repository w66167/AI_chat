# -*- coding: utf-8 -*-
"""判档：逐份检测培养方案 PDF 的可解析性，输出 A/B/C 档位与理由。

A 规整   有文本层，find_tables 能取到表格，章节「一、…）」齐全 → 通用解析器可自动处理
B 变形   有文本层，但表格缺失/章节不齐/多专业合订结构复杂 → 需人工确认结构清单
C 扫描   大量页面无文本层（图片型）→ 需 OCR + 人工校对

用法：
    python probe_pdf.py --dir ../raw --out ../data/pdf_probe.json
"""
import argparse
import json
import os
import re
import hashlib

try:
    import pymupdf as fitz
except ImportError:
    import fitz

RE_SECTION = re.compile(r'^[一二三四五六七八九十]+、')
RE_TITLE = re.compile(r'(培养方案|教学计划)')


def probe(path):
    doc = fitz.open(path)
    pages = []
    for i, page in enumerate(doc):
        text = page.get_text()
        chars = len(re.sub(r'\s', '', text))
        try:
            tables = len(page.find_tables().tables)
        except Exception:
            tables = -1
        pages.append({
            'page': i + 1, 'chars': chars,
            'images': len(page.get_images()),
            'tables': tables,
            'sections': [ln.strip()[:30] for ln in text.splitlines()
                         if RE_SECTION.match(ln.strip())],
            'title_like': any(RE_TITLE.search(ln) and len(ln.strip()) < 60
                              for ln in text.splitlines()[:6]),
        })
    total = len(pages)
    low_text = [p['page'] for p in pages if p['chars'] < 50]
    table_pages = [p['page'] for p in pages if p['tables'] > 0]
    section_count = sum(len(p['sections']) for p in pages)
    titles = [p['page'] for p in pages if p['title_like']]

    if total and len(low_text) / total > 0.3:
        grade, reason = 'C', '超过30%%页面文本少于50字（%d/%d），疑似扫描件' % (len(low_text), total)
    elif not table_pages:
        grade, reason = 'B', '有文本层但 find_tables 未取到任何表格'
    elif section_count < 8:
        grade, reason = 'B', '章节标题「一、…」仅 %d 处，结构可能不规整' % section_count
    else:
        grade, reason = 'A', '文本层完好，%d 页含表格，%d 处章节标题' % (len(table_pages), section_count)

    sha1 = hashlib.sha1(open(path, 'rb').read()).hexdigest()[:16]
    doc.close()
    return {
        'file': os.path.basename(path), 'sha1': sha1, 'pages': total,
        'grade': grade, 'reason': reason,
        'low_text_pages': low_text, 'table_pages': table_pages,
        'section_count': section_count, 'title_pages': titles,
        'page_detail': pages,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dir', required=True)
    ap.add_argument('--out', required=True)
    args = ap.parse_args()
    reports = []
    for name in sorted(os.listdir(args.dir)):
        if not name.lower().endswith('.pdf'):
            continue
        r = probe(os.path.join(args.dir, name))
        reports.append(r)
        print('%-4s %-42s %2d页  表格页%-14s 章节%2d  %s' % (
            r['grade'], r['file'], r['pages'],
            ','.join(map(str, r['table_pages'][:8])) or '-',
            r['section_count'], r['reason']))
    with open(args.out, 'w', encoding='utf-8') as f:
        json.dump(reports, f, ensure_ascii=False, indent=1)
    print('\n报告已写入', args.out)


if __name__ == '__main__':
    main()