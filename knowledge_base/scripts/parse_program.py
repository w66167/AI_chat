# -*- coding: utf-8 -*-
"""通用培养方案解析器：表头驱动 + 章节识别，不再为每份 PDF 写死页码/列下标。

与 parse_major_plan.py（计算机学院专用）的关系：
    文本清洗、章节切分、毕业要求/观测点拆分、课程合成（斜杠二选一摊回）等逻辑沿用；
    表格定位改为「按表头文字认角色」，列下标改为「按表头列名映射」，
    专业边界改为「按『一、专业名称』标题自动切分」。

用法：
    python parse_program.py --pdf ../raw/14-圣光机联合学院.pdf \
        --slug n14 --college 圣光机联合学院 --id-base 34000 --out ../data

产出（与 major_* 同构，可直接进 config.json 的 chunks_paths）：
    major_<slug>_chunks.jsonl   切块（id 形状 hb-数字，全局唯一由 --id-base 保证）
    major_<slug>_docs.json      专业清单 + 质检结果
    major_<slug>_fulltext.txt   带页码标记的全文（人工校对用）

质检（写入 docs.json 的 checks，警告不阻断、硬错误退出码非 0）：
    毕业要求恰好 12 条；课程门数；学分/学期缺失；学分加总 vs 最低毕业学分；
    对应关系矩阵覆盖的毕业要求号范围（源文件缺列会如实标出）。
"""
import argparse
import json
import os
import re
import sys

try:
    import pymupdf as fitz
except ImportError:
    import fitz

MIN_CHUNK = 80
MAX_CHUNK = 900

CN_NUM = '一二三四五六七八九十'
RE_SECTION = re.compile(r'^([%s]+)、\s*(.*)$' % CN_NUM)
RE_ITEM = re.compile(r'^(\d{1,2})\s*[.．、)）]\s*(?!\d)(.*)$')
RE_ITEM_PREFIX = re.compile(r'^毕业要求\s*(\d{1,2})\s*[.．、:：]\s*(.*)$')
RE_ITEM_SPACE = re.compile(r'^(\d{1,2})\s+(?!\d)(.*)$')   # 「10 计算机应用能力：…」无分隔符
RE_OBS_CUT = re.compile(r'^（[二三四五六]）|^指标点内容$')
RE_NOTE = re.compile(r'^注\s*\d*\s*[:：]')
RE_RATIO = re.compile(r'\d+(?:\.\d+)?%$')
RE_NUMBER = re.compile(r'^\d+(?:\.\d+)?$')
RE_MARK = re.compile(r'^[√HMLhml●▲△\uf06c\uf0d8]+$')

SECTION_KIND = {
    '一': 'identity', '二': 'whole', '三': 'items', '四': 'support',
    '五': 'whole', '六': 'core', '七': 'whole', '八': 'whole',
    '九': 'credit', '十': 'whole', '十一': 'items',
    '十二': 'skip', '十三': 'skip', '十四': 'skip',
}
SECTION_LABEL = {'五': '主干学科', '七': '学制', '八': '授予学位', '十': '专业特色'}

PLAN_COLS = {
    '课程类别': 'cat', '课程性质': 'nat', '模块': 'mod', '课程代码': 'code',
    '课程名称': 'name', '学分': 'credit', '总学时': 'hours', '理论学时': 'theory',
    '实践学时': 'practice', '实验学时': 'lab', '上机学时': 'computer',
    '开课学期': 'term', '考核方式': 'assess', '起止周': 'weeks', '起始周': 'weeks',
    '备注': 'note', '课程模块': 'mod', '开课单位': 'unit',
}


# ---------------------------------------------------------------- 文本清洗（沿用）

def clean_cell(value):
    if value is None:
        return ''
    out = ''
    for part in str(value).split('\n'):
        part = re.sub(r'[ \t]+', ' ', part).strip()
        if not part:
            continue
        if out and out[-1].isascii() and out[-1:].isalnum() and part[0].isascii() and part[0].isalnum():
            out += ' '
        out += part
    return out


def join_lines(items):
    return re.sub(r'\s+', ' ', ''.join(text for _page, text in items)).strip()


def norm_name(name):
    out = re.sub(r'\s+', '', name or '')
    return out.replace('（', '(').replace('）', ')')


def cut(text, limit=MAX_CHUNK):
    if len(text) <= limit:
        return text, ''
    cut_at = max(text.rfind(ch, 0, limit) for ch in '。；')
    if cut_at < MIN_CHUNK:
        return text, ''
    return text[:cut_at + 1], text[cut_at + 1:]


# ---------------------------------------------------------------- PDF 取数

class Plan:
    def __init__(self, path):
        self.doc = fitz.open(path)
        self._tables = {}

    @property
    def pages(self):
        return self.doc.page_count

    def page_lines(self, page_range):
        out = []
        for pno in range(page_range[0], page_range[1] + 1):
            for line in self.doc[pno - 1].get_text('text').split('\n'):
                line = line.strip()
                if line:
                    out.append((pno, line))
        return out

    def tables(self, pno):
        if pno not in self._tables:
            self._tables[pno] = [t.extract() for t in self.doc[pno - 1].find_tables().tables]
        return self._tables[pno]

    def page_text(self, pno):
        return self.doc[pno - 1].get_text('text')


def split_sections(lines):
    sections, cur = [], None
    for pno, line in lines:
        m = RE_SECTION.match(line)
        if m:
            if cur:
                sections.append(cur)
            cur = {'num': m.group(1), 'title': m.group(2).strip(), 'heading': line,
                   'page_start': pno, 'page_end': pno, 'lines': []}
            continue
        if cur is None:
            continue
        cur['lines'].append((pno, line))
        cur['page_end'] = pno
    if cur:
        sections.append(cur)
    return sections


def split_items(lines):
    out, cur = [], None
    for pno, line in lines:
        m = RE_ITEM.match(line) or RE_ITEM_PREFIX.match(line) or RE_ITEM_SPACE.match(line)
        if m:
            if cur:
                out.append(cur)
            body = [(pno, m.group(2))] if m.group(2) else []
            cur = {'no': int(m.group(1)), 'page': pno, 'lines': body}
            continue
        if cur is not None:
            cur['lines'].append((pno, line))
    if cur:
        out.append(cur)
    return out


# ---------------------------------------------------------------- 专业边界自动识别

def detect_programs(plan, fallback_label=None):
    """按「一、专业名称」标题切分专业；专业名取该页标题行（章节之前的文字）。
    预科这类不按专业写的文档没有该标题，整份作为一个文档处理。"""
    starts = []
    for pno in range(1, plan.pages + 1):
        lines = [l.strip() for l in plan.page_text(pno).split('\n') if l.strip()]
        for i, line in enumerate(lines):
            m = RE_SECTION.match(line)
            if m and m.group(1) == '一' and m.group(2).startswith('专业名称'):
                title = re.sub(r'\s+', '', ''.join(lines[:i]))
                starts.append({'page': pno, 'title': title})
                break
    programs = []
    if not starts:
        title = ''
        for line in plan.page_lines((1, 1)):
            if '培养方案' in line[1]:
                title = re.sub(r'\s+', '', line[1])
                break
        name = title or (fallback_label or '培养方案') + '培养方案'
        programs.append({'index': 1, 'name': name,
                         'label': fallback_label or re.sub(r'培养方案$', '', name),
                         'pages': (1, plan.pages)})
        return programs
    for i, s in enumerate(starts):
        end = starts[i + 1]['page'] - 1 if i + 1 < len(starts) else plan.pages
        name = s['title']
        if '培养方案' not in name:
            name += '培养方案'
        label = re.sub(r'^杭州电子科技大学\d{4}级', '', name)
        label = label.split('培养方案')[0]
        programs.append({'index': i + 1, 'name': name, 'label': label,
                         'pages': (s['page'], end)})
    return programs


# ---------------------------------------------------------------- 表格角色识别

def _header(rows):
    for row in rows[:2]:
        cells = [clean_cell(c) for c in row]
        if any(cells):
            return cells
    return []


def classify_tables(plan, prog):
    """返回 {role: [(pno, idx, rows)]}，按页序。role: plan/relation/support/core/credit/hours"""
    out = {r: [] for r in ('plan', 'relation', 'support', 'core', 'credit', 'hours', 'obs')}
    credit_seen = False
    for pno in range(prog['pages'][0], prog['pages'][1] + 1):
        for idx, raw in enumerate(plan.tables(pno)):
            rows = [[clean_cell(c) for c in r] for r in raw]
            hdr = _header(rows)
            flat = [c for r in rows for c in r if c]
            item = (pno, idx, rows)
            if '指标点' in hdr:
                out['obs'].append(item)
            elif '课程代码' in hdr and '开课学期' in hdr:
                out['plan'].append(item)
            elif ('课程名称' in hdr and any(c.startswith('毕业要求') for c in hdr)) or \
                 (hdr and hdr[0] == '毕业要求' and len(hdr) > 1 and hdr[1].isdigit()):
                out['relation'].append(item)
            elif any('培养目标' in c for c in hdr):
                out['support'].append(item)
            elif any('实践课程' in c or '核心理论课程' in c for c in hdr):
                out['core'].append(item)
            elif '专业培养计划学时与学分' in flat:
                out['hours'].append(item)
            elif '学分要求' in hdr:
                out['credit'].append(item)
                credit_seen = True
            elif credit_seen and any('最低毕业学分要求' in c for c in flat):
                out['credit'].append(item)      # 跨页续表（无表头）
            elif credit_seen and not out['hours'] and \
                    sum(1 for r in rows if any(RE_RATIO.search(c) for c in r)) >= 2:
                out['credit'].append(item)      # 跨页续表（无表头、无合计行）
    return out


# ---------------------------------------------------------------- 章节渲染

def render_identity(sec):
    bits = [sec['title'].rstrip('。')]
    body = join_lines(sec['lines'])
    for label in ('专业代码', '招生专业大类'):
        m = re.search(label + r'[:：]\s*(.+?)(?=(?:专业代码|招生专业大类)[:：]|$)', body)
        if m and m.group(1).strip():
            bits.append('%s：%s' % (label, m.group(1).strip()))
    return '；'.join(bits) + '。'


def _split_observations(text):
    m = re.search(r'(?<=[。；])(?=\d{1,2}-\d{1,2}\s*[^\d])', text)
    if not m:
        m = re.search(r'(?<=[。；])(?=\d{1,2}\.\d{1,2}\s*[^\d])', text)
    if not m:
        m = re.search(r'(?=观测点\s*\d{1,2}[.-]\d)', text)
    if not m:
        m = re.search(r'(?=指标点\s*\d{1,2}[.-]\d)', text)
    if not m:
        return text, ''
    return text[:m.start()].strip(), text[m.start():].strip()


def render_requirements(sec, label):
    """毕业要求条数各院不同（计算机 12 条、电子信息 11 条），只要求连续编号，不写死 12。
    正文到「（二）指标点分解」为止——后面的表格文字会把 1..N 再列一遍。"""
    lines = []
    for pno, line in sec['lines']:
        if RE_OBS_CUT.search(line):
            break
        lines.append((pno, line))
    items = split_items(lines)
    nums = [it['no'] for it in items]
    if not nums or nums != list(range(1, len(nums) + 1)):
        raise ValueError('毕业要求条目编号不连续：%s' % nums)
    out, shorts = [], []
    for item in items:
        text = join_lines(item['lines'])
        text = re.sub(r'^毕业要求\s*\d+\s*[:：]\s*', '', text)
        definition, observations = _split_observations(text)
        short = re.split(r'[:：。]', definition, 1)[0][:24]
        shorts.append('%d %s' % (item['no'], short))
        page_start = item['page']
        page_end = item['lines'][-1][0] if item['lines'] else item['page']
        out.append({'article': '毕业要求%d %s' % (item['no'], short),
                    'text': '%s毕业要求%d %s' % (label, item['no'], definition),
                    'page_start': page_start, 'page_end': page_end})
        if observations:
            out.append({'article': '毕业要求%d 观测点' % item['no'],
                        'text': '%s毕业要求%d「%s」的观测点：%s' % (label, item['no'], short, observations),
                        'page_start': page_start, 'page_end': page_end})
    out.append({'article': '毕业要求总览',
                'text': '%s毕业要求共 %d 条：%s。' % (label, len(items), '；'.join(shorts)),
                'page_start': sec['page_start'], 'page_end': sec['page_end']})
    return out


def render_obs(tables, label):
    """「（二）毕业要求指标点分解」表：行=要求N.短名 / 指标点N.M / 内容。"""
    groups, pages = {}, {}
    for pno, _idx, rows in tables['obs']:
        cur = None
        for row in rows:
            if not row:
                continue
            m = re.match(r'^(\d{1,2})[.．]\s*(.*)$', row[0])
            if m:
                cur = int(m.group(1))
                groups.setdefault(cur, {'short': m.group(2), 'items': []})
                pages[cur] = pno
                continue
            if cur and len(row) > 2 and re.match(r'^\d{1,2}\.\d+', row[1]):
                groups[cur]['items'].append('%s %s' % (row[1], row[2]))
    out = []
    for num, g in sorted(groups.items()):
        if not g['items']:
            continue
        out.append({'article': '毕业要求%d 观测点' % num,
                    'text': '%s毕业要求%d「%s」的观测点：%s。' % (
                        label, num, g['short'], '；'.join(g['items'])),
                    'page_start': pages[num], 'page_end': pages[num]})
    return out


def render_support(tables, label):
    """支撑矩阵两种版式：行=毕业要求N/列=培养目标N（计算机、圣光机），
    或行=要求N/列=目标N 且表头占两行（电子信息）。列号一律从表头文字取。"""
    if not tables['support']:
        return []
    pno, _idx, rows = tables['support'][0]
    colmap = {}
    for row in rows[:3]:
        for i, c in enumerate(row):
            m = re.match(r'^(?:培养)?目标(\d+)$', c)
            if m:
                colmap[i] = int(m.group(1))
    if not colmap:
        return []
    inverse = {}
    for row in rows:
        m = re.match(r'^(?:毕业要求|要求)(\d+)', row[0] if row else '')
        if not m:
            continue
        for i, goal in colmap.items():
            if i < len(row) and row[i]:
                inverse.setdefault(goal, []).append(m.group(1))
    bits = ['培养目标%d 由毕业要求%s 支撑' % (g, '、'.join(v))
            for g, v in sorted(inverse.items()) if v]
    if not bits:
        return []
    return [{'article': '毕业要求与培养目标支撑关系',
             'text': '%s毕业要求与培养目标的支撑关系矩阵：%s。' % (label, '；'.join(bits)),
             'page_start': pno, 'page_end': pno}]


def render_core(tables, sec, label):
    prose = join_lines(sec['lines'])
    parts = []
    if prose:
        parts.append(prose.rstrip('。'))
    pages = [sec['page_start'], sec['page_end']]
    for pno, _idx, rows in tables['core']:
        labels = rows[0]
        names = [[] for _ in labels]
        for row in rows[1:]:
            for i, cell in enumerate(row):
                if i >= len(names):
                    continue
                for piece in str(cell or '').split('\n'):
                    piece = piece.strip()
                    if piece:
                        names[i].append(piece)
        for glabel, gnames in zip(labels, names):
            if glabel and gnames:
                parts.append('%s——%s' % (glabel, '、'.join(gnames)))
        pages.append(pno)
    if not parts:
        return []
    return [{'article': '核心课程', 'text': '%s核心课程：%s。' % (label, '；'.join(parts)),
             'page_start': min(pages), 'page_end': max(pages)}]


def render_credit(tables, sec, label):
    out = []
    if tables['credit']:
        alloc, total = [], []
        mode = 'alloc'
        cat = ''
        page = tables['credit'][0][0]
        for _pno, _idx, rows in tables['credit']:
            for row in rows:
                cells = [c for c in row if c]
                if not cells:
                    continue
                if cells[0] == '课程类别' or '学分要求' in cells:
                    continue
                if cells[0].startswith('最低毕业'):
                    mode = 'total'
                    total.append(cells)
                    continue
                if mode == 'total':
                    total.append(cells)
                    continue
                ratio = cells[-1] if RE_RATIO.search(cells[-1]) else ''
                body = cells[:-1] if ratio else cells
                credit = ''
                while body and (RE_NUMBER.match(body[-1]) or '学分' in body[-1]):
                    credit = body.pop()
                    break
                labels = body
                while labels and RE_NUMBER.match(labels[-1]):
                    labels.pop()          # 比例列写 0 而非 0% 时混进来的裸数字
                if labels and labels[0] in ('课内教学', '实践教学环节', '集中实践教学环节'):
                    cat = labels[0]
                elif labels and not labels[0].startswith('其中') and cat:
                    labels = [cat] + labels
                text = ' '.join(labels)
                if ratio:
                    alloc.append('%s %s 学分（占总学分 %s）' % (text, credit, ratio))
                elif credit:
                    alloc.append('%s %s 学分' % (text, credit))
        if alloc:
            out.append({'article': '学分分配',
                        'text': '%s学分分配：%s。' % (label, '；'.join(alloc)),
                        'page_start': page, 'page_end': page})
        if len(total) >= 3:
            head, tlabels, values = total[0], total[1], total[2]
            bits = []
            if len(head) > 1 and values:
                bits.append('%s %s' % (head[1], values[0]))
            subs = ['%s %s' % (l, v) for l, v in zip(tlabels, values[1:])]
            if subs:
                group = head[2] if len(head) > 2 else ''
                bits.append('%s——%s' % (group, '、'.join(subs)) if group else '、'.join(subs))
            out.append({'article': '最低毕业学分要求',
                        'text': '%s最低毕业学分要求：%s。' % (label, '；'.join(bits)),
                        'page_start': page, 'page_end': page})
    if tables['hours']:
        pno, _idx, rows = tables['hours'][0]
        drop = {'专业培养计划学时与学分', '学时数（学时）', '学分数（分）', '其中：'}
        hour_bits, credit_bits, into_credit = [], [], False
        for row in rows:
            cells = [c for c in row if c and c not in drop]
            if not cells:
                continue
            if any('学分数' in c for c in row):
                into_credit = True
            (credit_bits if into_credit else hour_bits).append(' '.join(cells))
        out.append({'article': '学时学分统计',
                    'text': '%s学时学分统计：学时数——%s；学分数——%s。' % (
                        label, '；'.join(hour_bits), '；'.join(credit_bits)),
                    'page_start': pno, 'page_end': pno})
    notes, started = [], False
    for _pno, line in sec['lines']:
        if not started:
            if RE_NOTE.match(line):
                started = True
            else:
                continue
        notes.append(line)
    if notes:
        out.append({'article': '学分与学时的计算口径',
                    'text': '%s学分与学时的计算口径：%s' % (label, join_lines([(0, t) for t in notes])),
                    'page_start': sec['page_end'], 'page_end': sec['page_end']})
    return out


# ---------------------------------------------------------------- 课程合成

def _read_relation(tables):
    relation, order, pages = {}, [], {}
    max_mark = 0
    for pno, _idx, rows in tables['relation']:
        name_idx, mark_start = 0, 1
        if rows and rows[0] and rows[0][0] == '序号':
            name_idx, mark_start = 1, 2
        # 表头最多两行；毕业要求N 可能横跨 H/M/L 三个子列，空列继承左边的要求号
        numbers, cur = {}, None
        for row in rows[:3]:
            if row[name_idx] not in ('', '课程名称', '序号', '毕业要求'):
                break                       # 已进入数据行
            for i, c in enumerate(row):
                if i < mark_start:
                    continue
                m = re.match(r'^毕业要求(\d+)$', c)
                m2 = re.match(r'^(\d{1,2})-\d+$', c)   # 列是指标点 N-M 时归到要求 N
                if m:
                    cur = int(m.group(1))
                elif m2:
                    cur = int(m2.group(1))
                elif c.isdigit():
                    cur = int(c)
                elif c and not RE_MARK.match(c):
                    cur = None
                if cur is not None:
                    numbers[i] = cur
        for row in rows:
            if len(row) <= mark_start or not row[name_idx]:
                continue
            name = row[name_idx]
            if name in ('课程名称', '序号', '毕业要求') or RE_NUMBER.match(name):
                continue
            marks = []
            for i, c in enumerate(row[mark_start:], mark_start):
                if c and RE_MARK.match(c):
                    num = numbers.get(i, i - mark_start + 1 if not numbers else None)
                    if num:
                        marks.append(num)
            if not marks and not any(row[mark_start:]):
                continue
            key = norm_name(name)
            max_mark = max(max_mark, max(marks) if marks else 0)
            if key in relation:
                relation[key] = sorted(set(relation[key]) | set(marks))
            else:
                relation[key] = sorted(set(marks))
                order.append(key)
                pages[key] = pno
    return relation, order, pages, max_mark


def _read_plan(tables, label, rules_out):
    rows, seen = [], set()
    for pno, _idx, raw in tables['plan']:
        cmap = {}
        for row in raw[:2]:
            cells = [clean_cell(c) for c in row]
            if '课程代码' in cells and '课程名称' in cells:
                cmap = {i: PLAN_COLS[c] for i, c in enumerate(cells) if c in PLAN_COLS}
                break
        if not cmap:
            continue
        cat = nat = mod = ''
        for row in [[clean_cell(c) for c in r] for r in raw]:
            if not any(row):
                continue
            if '课程代码' in row or '课程名称' in row:
                continue
            get = lambda field: next((row[i] for i, f in cmap.items()
                                      if f == field and i < len(row)), '')
            if get('cat'):
                cat = re.sub(r'\d+(?:\.\d+)?\s*学?分$', '', get('cat'))
            if get('nat'):
                nat = re.sub(r'\d+(?:\.\d+)?\s*学?分$', '', get('nat'))
            if get('mod'):
                mod = re.sub(r'\d+(?:\.\d+)?\s*学?分$', '', get('mod'))
            name, credit, hours = get('name'), get('credit'), get('hours')
            if name in ('小计', '合计') or '＋' in credit or '+' in credit:
                continue
            if not name and not credit and not hours:
                text = ' '.join(c for c in row if c)
                if text:
                    rules_out.append({'article': '选修规则',
                                      'text': '选修要求（%s %s %s）：%s' % (label, cat, nat or mod, text),
                                      'page_start': pno, 'page_end': pno,
                                      'chapter': '十二、教学进程计划表', 'section': mod})
                continue
            if not name:
                continue
            key = norm_name(name)
            sig = (key, get('code'), get('term'))
            if sig in seen:
                continue
            seen.add(sig)
            rows.append({'key': key, 'name': name, 'cat': cat, 'nat': nat, 'mod': mod,
                         'f': {f: row[i] for i, f in cmap.items() if i < len(row)},
                         'page': pno})
    return rows


def _slash_targets(key, plan_keys):
    if '/' not in key:
        return []
    parts = key.split('/')
    head = parts[0]
    prefixes = []
    if '(' in head:
        prefixes.append(head[:head.rfind('(')])
    prefixes.append(re.sub(r'[A-Za-z0-9]+$', '', head))
    out = [head] if head in plan_keys else []
    for part in parts[1:]:
        for cand in [part] + [p + part for p in prefixes if p]:
            if cand in plan_keys:
                out.append(cand)
                break
        else:
            return []
    return sorted(set(out))


def _support_text(marks):
    if not marks:
        return ''
    return '支撑毕业要求%s。' % '、'.join('第%d条' % m for m in marks)


def _course_row(label, item, mapping):
    f = item['f']
    name = item['name']
    text = '%s（%s，课程代码 %s）' % (name, label, f['code']) if f.get('code') \
        else '%s（%s）' % (name, label)
    detail = []
    if item['cat']:
        detail.append('类别 %s%s' % (item['cat'], (' / ' + item['nat'])
                                    if item['nat'] and item['nat'] != item['cat'] else ''))
    if item['mod']:
        detail.append('模块 %s' % item['mod'])
    for field, flabel in (('credit', '学分'), ('hours', '总学时'), ('theory', '理论学时'),
                          ('practice', '实践学时'), ('lab', '实验学时'), ('computer', '上机学时')):
        if f.get(field):
            detail.append('%s %s' % (flabel, f[field]))
    if f.get('term'):
        detail.append('开课学期 %s' % f['term'].replace(',', '、'))
    if f.get('assess'):
        detail.append('考核方式 %s（%s）' % (f['assess'], '考试' if f['assess'] == 'S' else '考查'))
    if f.get('weeks'):
        detail.append('起止周 %s' % f['weeks'])
    if f.get('note'):
        detail.append('备注 %s' % f['note'])
    if f.get('unit'):
        detail.append('开课单位 %s' % f['unit'])
    body = '课程：%s。%s%s' % (text, '；'.join(detail) + '。' if detail else '', _support_text(mapping))
    return {'article': '课程：%s' % name, 'text': body, 'page_start': item['page'],
            'page_end': item['page'], 'chapter': item['cat'], 'section': item['mod'], 'name': name}


def _relation_targets(key, plan_keys):
    """对应关系表课名 → 进程表课名。三种写法：
    斜杠二选一/系列（高等数学A1/A2）、逗号系列（创新实践1，2，3，4）、
    裸名对分层班（高等数学 → 高等数学A1/A2，体育 → 体育1..4）。"""
    targets = _slash_targets(key, plan_keys)
    if targets:
        return targets
    if re.search(r'[，,]', key):
        parts = re.split(r'[，,]', key)
        m = re.match(r'^(.*?)(\d+)$', parts[0])
        if m:
            stem = m.group(1)
            out = [stem + p.strip() for p in parts if p.strip().isdigit()]
            out = [k for k in out if k in plan_keys]
            if out:
                return sorted(set(out))
    out = [k for k in plan_keys
           if k.startswith(key) and re.match(r'^[A-Za-z0-9]', k[len(key):])]
    return sorted(out)


def render_courses(tables, label, rules_out):
    relation, order, relation_page, max_mark = _read_relation(tables)
    plan_rows = _read_plan(tables, label, rules_out)
    plan_keys = {r['key'] for r in plan_rows}
    assigned, consumed = {}, set()
    for key in order:
        if key in plan_keys:
            assigned.setdefault(key, set()).update(relation[key])
            consumed.add(key)
    for key in order:
        if key in consumed:
            continue
        targets = _relation_targets(key, plan_keys)
        if targets:
            for target in targets:
                assigned.setdefault(target, set()).update(relation[key])
            consumed.add(key)
    courses = [_course_row(label, r, sorted(assigned.get(r['key'], ()))) for r in plan_rows]
    for key in order:
        if key in consumed:
            continue
        page = relation_page.get(key, tables['relation'][0][0] if tables['relation'] else 0)
        courses.append({'article': '课程：%s' % key,
                        'text': '课程：%s（%s）。%s' % (key, label, _support_text(relation[key])),
                        'page_start': page, 'page_end': page,
                        'chapter': '十四、课程与毕业要求的对应关系', 'name': key})
    return courses, max_mark


# ---------------------------------------------------------------- 组装

def build_generic(plan, prog, tables, sections):
    """预科等非标准版式：没有专业名称/毕业要求/支撑矩阵，按通用章节切块。"""
    chunks, rules = [], []
    for sec in sections:
        if re.search(r'教学进程计划|附件|附后', sec['heading']):
            continue
        items = split_items(sec['lines'])
        chapter = re.split(r'[:：]', sec['heading'], 1)[0]
        if len(items) >= 2:
            for item in items:
                body = join_lines(item['lines'])
                if not body:
                    continue
                chunks.append({'article': '%s%d' % (sec['title'], item['no']),
                               'text': '%s%s%d. %s' % (prog['label'], sec['title'], item['no'], body),
                               'page_start': item['page'],
                               'page_end': item['lines'][-1][0] if item['lines'] else item['page'],
                               'chapter': chapter})
        else:
            body = join_lines(sec['lines'])
            text = '%s%s：%s' % (prog['label'], sec['title'], body) if body \
                else '%s%s' % (prog['label'], sec['title'])
            chunks.append({'article': sec['title'], 'text': text,
                           'page_start': sec['page_start'], 'page_end': sec['page_end'],
                           'chapter': chapter})
    courses, max_mark = render_courses(tables, prog['label'], rules)
    chunks.extend(rules)
    chunks.extend(courses)
    out = []
    for row in chunks:
        text, rest = cut(row['text'])
        for part in [text] + ([rest] if rest else []):
            if len(part) < 10:
                continue
            out.append({'doc': prog['name'], 'doc_index': prog['index'],
                        'chapter': row.get('chapter') or '', 'section': row.get('section') or '',
                        'article': row['article'],
                        'page_start': row['page_start'], 'page_end': row['page_end'],
                        'source': '《%s》%s 第%d页' % (prog['name'], row['article'], row['page_start']),
                        'text': part, 'chars': len(part), 'needs_review': len(part) > MAX_CHUNK})
    checks = {'requirements': 0,
              'courses': len([r for r in out if r['article'].startswith('课程：')]),
              'relation_max_mark': max_mark,
              'missing_credit_or_term': [r['article'] for r in out
                                         if r['article'].startswith('课程：')
                                         and ('学分 ' not in r['text'] or '开课学期 ' not in r['text'])],
              'needs_review': [r['article'] for r in out if r['needs_review']]}
    return out, checks


def build_program(plan, prog):
    tables = classify_tables(plan, prog)
    lines = plan.page_lines(prog['pages'])
    sections = split_sections(lines)
    seen = {sec['num']: sec for sec in sections}
    required = [n for n, kind in SECTION_KIND.items() if kind != 'skip']
    missing = [n for n in required if n not in seen]
    if missing:
        if not sections:
            raise ValueError('%s 没有可识别章节' % prog['label'])
        return build_generic(plan, prog, tables, sections)

    chunks, rules = [], []
    for sec in sections:
        kind = SECTION_KIND.get(sec['num'])
        rows = []
        if kind == 'identity':
            rows = [{'article': '专业名称与代码', 'text': render_identity(sec),
                     'page_start': sec['page_start'], 'page_end': sec['page_end']}]
        elif kind == 'whole':
            body = join_lines(sec['lines'])
            if not body:
                # 值写在标题行内（「七、学制  基本学制为四年…」），正文行是空的
                body = re.sub(r'^(学制|授予学位|主干学科|专业特色)\s*[:：]?\s*', '', sec['title'])
            if sec['num'] == '七':
                degree = join_lines(seen['八']['lines']) if '八' in seen else ''
                if not degree and '八' in seen:
                    degree = re.sub(r'^授予学位\s*[:：]?\s*', '', seen['八']['title'])
                rows = [{'article': '学制与授予学位',
                         'text': '%s学制与授予学位：%s；授予学位：%s。' % (
                             prog['label'], body.rstrip('。'), degree.rstrip('。')),
                         'page_start': sec['page_start'],
                         'page_end': seen['八']['page_end'] if '八' in seen else sec['page_end']}]
            elif sec['num'] == '八':
                rows = []
            else:
                slabel = SECTION_LABEL.get(sec['num'])
                text = '%s%s：%s' % (prog['label'], slabel, body) if slabel else body
                rows = [{'article': sec['title'], 'text': text,
                         'page_start': sec['page_start'], 'page_end': sec['page_end']}]
        elif kind == 'items':
            if sec['num'] == '三':
                rows = render_requirements(sec, prog['label'])
            else:
                for item in split_items(sec['lines']):
                    body = join_lines(item['lines'])
                    if not body:
                        continue
                    rows.append({'article': '%s%d' % (sec['title'], item['no']),
                                 'text': '%s%d. %s' % (sec['title'], item['no'], body),
                                 'page_start': item['page'],
                                 'page_end': item['lines'][-1][0] if item['lines'] else item['page']})
        elif kind == 'support':
            rows = render_support(tables, prog['label'])
        elif kind == 'core':
            rows = render_core(tables, sec, prog['label'])
        elif kind == 'credit':
            rows = render_credit(tables, sec, prog['label'])
        else:
            continue
        chapter = re.split(r'[:：]', sec['heading'], 1)[0]
        for row in rows:
            row.setdefault('chapter', chapter)
            chunks.append(row)

    courses, max_mark = render_courses(tables, prog['label'], rules)
    chunks.extend(render_obs(tables, prog['label']))
    chunks.extend(rules)
    chunks.extend(courses)

    out = []
    for row in chunks:
        text, rest = cut(row['text'])
        for part in [text] + ([rest] if rest else []):
            if len(part) < 10:
                continue
            out.append({'doc': prog['name'], 'doc_index': prog['index'],
                        'chapter': row.get('chapter') or '', 'section': row.get('section') or '',
                        'article': row['article'],
                        'page_start': row['page_start'], 'page_end': row['page_end'],
                        'source': '《%s》%s 第%d页' % (prog['name'], row['article'], row['page_start']),
                        'text': part, 'chars': len(part), 'needs_review': len(part) > MAX_CHUNK})
    checks = {
        'requirements': len([r for r in out if re.match(r'^毕业要求\d+ (?!观测点)', r['article'])]),
        'courses': len([r for r in out if r['article'].startswith('课程：')]),
        'relation_max_mark': max_mark,
        'missing_credit_or_term': [r['article'] for r in out
                                   if r['article'].startswith('课程：')
                                   and ('学分 ' not in r['text'] or '开课学期 ' not in r['text'])],
        'needs_review': [r['article'] for r in out if r['needs_review']],
    }
    return out, checks


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--pdf', required=True)
    ap.add_argument('--slug', required=True)
    ap.add_argument('--college', required=True)
    ap.add_argument('--id-base', type=int, required=True)
    ap.add_argument('--out', required=True)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)

    plan = Plan(args.pdf)
    programs = detect_programs(plan, args.college)
    if not programs:
        print('未识别到任何专业（找不到「一、专业名称」标题）', file=sys.stderr)
        return 1

    fulltext = '\n'.join('<<< 第%d页 >>>\n%s' % (p, plan.page_text(p))
                         for p in range(1, plan.pages + 1))
    with open(os.path.join(args.out, 'major_%s_fulltext.txt' % args.slug), 'w', encoding='utf-8') as f:
        f.write(fulltext)

    chunks, docs, errors = [], [], []
    seq = args.id_base
    for prog in programs:
        try:
            mine, checks = build_program(plan, prog)
        except ValueError as e:
            errors.append(str(e))
            print('错误：%s' % e, file=sys.stderr)
            continue
        for row in mine:
            seq += 1
            row['id'] = 'hb-%05d' % seq
        mine.sort(key=lambda r: (r['page_start'], r['page_end']))
        chunks.extend(mine)
        docs.append({'index': prog['index'], 'name': prog['name'], 'label': prog['label'],
                     'page_start': prog['pages'][0], 'page_end': prog['pages'][1],
                     'chunks': len(mine), 'chars': sum(r['chars'] for r in mine),
                     'checks': checks})

    with open(os.path.join(args.out, 'major_%s_chunks.jsonl' % args.slug), 'w', encoding='utf-8') as f:
        for row in chunks:
            f.write(json.dumps(row, ensure_ascii=False) + '\n')
    with open(os.path.join(args.out, 'major_%s_docs.json' % args.slug), 'w', encoding='utf-8') as f:
        json.dump({'source': os.path.basename(args.pdf), 'college': args.college,
                   'pages': plan.pages, 'chunks': len(chunks), 'docs': docs,
                   'errors': errors}, f, ensure_ascii=False, indent=1)

    print('%s：%d 页 | %d 专业 | %d 块' % (args.college, plan.pages, len(docs), len(chunks)))
    for d in docs:
        c = d['checks']
        print('  [%d] %-40s p%d-%d %3d块 毕业要求%d 课程%d 支撑最大号%d 缺学分/学期%d' % (
            d['index'], d['label'][:40], d['page_start'], d['page_end'],
            d['chunks'], c['requirements'], c['courses'], c['relation_max_mark'],
            len(c['missing_credit_or_term'])))
    return 1 if errors else 0


if __name__ == '__main__':
    sys.exit(main())