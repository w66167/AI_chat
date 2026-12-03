# -*- coding: utf-8 -*-
"""培养方案切块质检：不过关的文档不应发布（index_ready=true）。

用法：
    python verify_program.py --slug n14 --data ../data

检查项（硬错误 → 退出码 1；警告 → 列出供人工抽检）：
    1 学分加总：分类学分之和（不含「其中」行）≈ 最低毕业学分（±0.5）
    2 课程门数：本科 ≥ 30（第二学士学位/预科除外）
    3 页码：每块页码落在该专业页范围内
    4 支撑矩阵覆盖号 ≤ 毕业要求条数
    5 id 形状 hb-数字 且全文件唯一
    6 缺学分/开课学期的课程块清单（多为类别级条目，人工确认）
"""
import argparse
import json
import os
import re
import sys

RE_ALLOC = re.compile(r'([^；]+?)\s(\d+(?:\.\d+)?)\s*学分')
RE_MIN = re.compile(r'课内教学\+实践教学环节\s(\d+(?:\.\d+)?)\s*学分')


def verify(slug, data):
    chunks = [json.loads(l) for l in
              open(os.path.join(data, 'major_%s_chunks.jsonl' % slug), encoding='utf-8')]
    docs = json.load(open(os.path.join(data, 'major_%s_docs.json' % slug), encoding='utf-8'))
    errors, warns = [], []
    ids = [c['id'] for c in chunks]
    if len(ids) != len(set(ids)):
        errors.append('id 重复')
    if not all(re.fullmatch(r'hb-\d+', i) for i in ids):
        errors.append('id 形状不是 hb-数字')

    by_doc = {}
    for c in chunks:
        by_doc.setdefault(c['doc_index'], []).append(c)
    for d in docs['docs']:
        mine = by_doc.get(d['index'], [])
        label = d['label']
        alloc = next((c['text'] for c in mine if c['article'] == '学分分配'), '')
        minimum = next((c['text'] for c in mine if c['article'] == '最低毕业学分要求'), '')
        if alloc and minimum:
            total = sum(float(m.group(2)) for m in RE_ALLOC.finditer(alloc)
                        if not m.group(1).strip().startswith('其中')
                        and '课外' not in m.group(1))
            m = RE_MIN.search(minimum)
            if m:
                want = float(m.group(1))
                if abs(total - want) > 0.5:
                    errors.append('%s 学分加总 %.2f ≠ 最低毕业学分 %.2f' % (label, total, want))
            else:
                warns.append('%s 最低毕业学分未解析出数值' % label)
        else:
            warns.append('%s 缺学分分配/最低毕业学分块' % label)
        courses = [c for c in mine if c['article'].startswith('课程：')]
        if '第二学士' not in label and '预科' not in label and len(courses) < 30:
            errors.append('%s 课程门数 %d < 30' % (label, len(courses)))
        for c in mine:
            if not (d['page_start'] <= c['page_start'] <= c['page_end'] <= d['page_end']):
                errors.append('%s 页码越界：%s p%d-%d' % (label, c['article'], c['page_start'], c['page_end']))
        chk = d['checks']
        if chk['relation_max_mark'] > chk['requirements']:
            errors.append('%s 支撑矩阵号 %d > 毕业要求条数 %d' % (
                label, chk['relation_max_mark'], chk['requirements']))
        if chk['missing_credit_or_term']:
            warns.append('%s 缺学分/学期 %d 门：%s' % (
                label, len(chk['missing_credit_or_term']),
                '、'.join(a.replace('课程：', '') for a in chk['missing_credit_or_term'][:6])))
    return errors, warns


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--slug', required=True)
    ap.add_argument('--data', required=True)
    args = ap.parse_args()
    errors, warns = verify(args.slug, args.data)
    for w in warns:
        print('警告：%s' % w)
    for e in errors:
        print('错误：%s' % e)
    print('%s：%s（%d 错误 / %d 警告）' % (
        args.slug, '通过' if not errors else '不通过', len(errors), len(warns)))
    return 1 if errors else 0


if __name__ == '__main__':
    sys.exit(main())