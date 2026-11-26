# -*- coding: utf-8 -*-
"""把《4-计算机学院.pdf》（计算机学院 2025 级三个专业的培养方案）转成可入库的知识库语料。

与 parse_handbook.py 的三点差别：

1. **文本层是好的**。这份 PDF 的字体带 ToUnicode，PyMuPDF 直接 `get_text()` 就能拿到
   正确中文，不需要像学生手册那样按字形坐标重排。
2. **有真表格**。课程与毕业要求对应表、教学进程计划表、学分分配表如果只看文本层，
   会退化成一格一行、● 的位置全丢。这里用 `page.find_tables()` 取结构化单元格，
   再把「一门课」拼成一块语料——问「数据结构几学分、第几学期开」要能一击命中。
3. **三个专业是三个文档**（doc_index 1/2/3），共用同一份语料文件。

用法：
    python parse_major_plan.py --pdf "C:\\path\\4-计算机学院.pdf" --out ..\\data

产出：
    major_pages.json     分页文本（人工校对用）
    major_fulltext.txt   带页码标记的全文
    major_docs.json      三个专业的清单（起止页、块数、字数）
    major_chunks.jsonl   RAG 切块（专业/章节/条/页码/正文）

块 id 从 hb-1001 起编号，与学生手册的 hb-001~hb-586 隔开；形状仍是 hb-数字，
后端 llm.py 的「编造数字」校验依赖这个形状（见 llm.py 的 _HB_ID）。
"""
import argparse
import json
import os
import re
import sys

try:                                    # PyMuPDF >= 1.24
    import pymupdf as fitz
except ImportError:                     # 老版本只暴露 fitz
    import fitz

MIN_CHUNK = 80
MAX_CHUNK = 900
ID_BASE = 1000                          # 第一块是 hb-1001

CN_NUM = '一二三四五六七八九十'
RE_SECTION = re.compile(r'^([%s]+)、\s*(.*)$' % CN_NUM)
RE_ITEM = re.compile(r'^(\d{1,2})\s*[.、]\s*(.*)$')
RE_NOTE = re.compile(r'^注\s*\d*\s*[:：]')
RE_RATIO = re.compile(r'\d+(?:\.\d+)?%$')
RE_NUMBER = re.compile(r'^\d+(?:\.\d+)?$')

# 文档结构：每个专业的章节在哪些页、表格在第几页第几张。
# 页码是 PDF 自身的页序（1 起），与学生手册手册页码无关。
PROGRAMS = [
    {
        'index': 1,
        'name': '杭州电子科技大学2025级计算机科学与技术专业培养方案',
        'title': '杭州电子科技大学2025级计算机科学与技术专业培养方案',
        'label': '计算机科学与技术专业',
        'pages': (2, 16),
        'text_pages': (2, 9),
        'support_table': (5, 0),
        'core_tables': [(5, 1)],
        'core_shape': 'four',           # 核心理论 / 基础实践 / 综合实践 / 前沿创新
        'core_theory_from_text': False,
        'credit_table': (6, 0),
        'credit_shape': 'v1',
        'hours_table': (6, 1),
        'relation_pages': [10, 11, 12, 13],
        'plan_pages': [14, 15, 16],
    },
    {
        'index': 2,
        'name': '杭州电子科技大学2025级软件工程专业培养方案',
        'title': '杭州电子科技大学2025级软件工程专业培养方案',
        'label': '软件工程专业',
        'pages': (17, 31),
        'text_pages': (17, 24),
        'support_table': (20, 0),
        'core_tables': [(20, 1)],
        'core_shape': 'three',          # 基础实践 / 综合实践 / 前沿创新（理论课在正文里）
        'core_theory_from_text': True,
        'credit_table': (21, 0),
        'credit_shape': 'v1',
        'hours_table': (21, 1),
        'relation_pages': [25, 26, 27, 28],
        'plan_pages': [29, 30, 31],
    },
    {
        'index': 3,
        'name': '杭州电子科技大学2025级计算机科学与技术（第二学士学位）专业培养方案',
        'title': '杭州电子科技大学2025级计算机科学与技术（第二学士学位）专业培养方案',
        'label': '计算机科学与技术（第二学士学位）专业',
        'pages': (32, 39),
        'text_pages': (32, 36),
        'support_table': (33, 0),
        'core_tables': [(33, 1), (34, 0)],
        'core_shape': 'two',            # 核心理论 / 核心实践
        'core_theory_from_text': False,
        'credit_table': (34, 1),
        'credit_shape': 'v2',
        'hours_table': None,            # 第二学士学位没有学时学分统计表
        'relation_pages': [37, 38],
        'plan_pages': [39],
    },
]

# 章节号 → 怎么处理。十二/十三/十四 是「附后」「关系图」「对应关系表」，
# 正文里没有可检索的内容（对应关系已经并入每门课的块）。
SECTION_KIND = {
    '一': 'identity', '二': 'whole', '三': 'items', '四': 'support',
    '五': 'whole', '六': 'core', '七': 'whole', '八': 'whole',
    '九': 'credit', '十': 'whole', '十一': 'items',
    '十二': 'skip', '十三': 'skip', '十四': 'skip',
}
# 这些章节很短，加个标签前缀，避免出现「工学学士」这种查不回来的裸块
SECTION_LABEL = {'五': '主干学科', '七': '学制', '八': '授予学位', '十': '专业特色'}


# ---------------------------------------------------------------- 文本清洗

def clean_cell(value):
    """表格单元格：把格子内的换行拼回去。

    表格里中文会按列宽换行（「课内 / 教学」「专业基 / 础类 17分」），直接换成空格会
    得到「课内 教学」这种断词文本；但英文换行（Computer / Science）又必须留空格。
    规则：只有换行两侧都是 ASCII 字母数字时才补空格。
    """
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
    """把同一段的多个视觉行拼成一行。

    中文按字形换行，行尾没有空格，所以直接相连才是正确语序
    （「全生」+「命周期」→「全生命周期」）；行内本来有的空格保留。
    """
    return re.sub(r'\s+', ' ', ''.join(text for _page, text in items)).strip()


def norm_name(name):
    """课程名归一化：去空白、统一括号，用于把两张表里的同一门课对上。"""
    out = re.sub(r'\s+', '', name or '')
    return out.replace('（', '(').replace('）', ')')


def cut(text, limit=MAX_CHUNK):
    """块过长时在句号处截断，返回 (前段, 后段或空)。"""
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

    def table(self, page_index):
        pno, idx = page_index
        tables = self.tables(pno)
        if idx >= len(tables):
            raise IndexError('第 %d 页只有 %d 张表，取不到第 %d 张' % (pno, len(tables), idx))
        return tables[idx]

    def page_text(self, pno):
        return self.doc[pno - 1].get_text('text')


def split_sections(lines):
    """按「一、」「二、」把正文切成章节。"""
    sections, cur = [], None
    for pno, line in lines:
        m = RE_SECTION.match(line)
        if m:
            if cur:
                sections.append(cur)
            cur = {'num': m.group(1), 'title': m.group(2).strip(), 'heading': line,
                   'page_start': pno, 'page_end': pno, 'lines': []}
            continue
        if cur is None:              # 章节之前是 PDF 大标题，丢掉
            continue
        cur['lines'].append((pno, line))
        cur['page_end'] = pno
    if cur:
        sections.append(cur)
    return sections


def split_items(lines):
    """按行首「1.」「1、」切条目，返回 [(序号, [(页, 行), ...])]。"""
    out, cur = [], None
    for pno, line in lines:
        m = RE_ITEM.match(line)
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
    """把「毕业要求3 设计/开发解决方案：……。3-1 ……。3-2 ……」切成要求本体与观测点。

    合成一块时它长达 300 字，而 300 多个课程块都写着「支撑毕业要求：毕业要求3、毕业要求5」，
    BM25 的长度归一化会把这些 40 字的短块顶到前面，真正的毕业要求反而进不了候选池
    （实测「毕业要求3是什么」名次 267）。切开以后要求本体只有 100 字左右，
    既答得了「毕业要求3 是什么」，观测点也能被「观测点有哪些」单独问到。
    """
    m = re.search(r'(?<=[。；])(?=\d{1,2}-\d{1,2}\s*[^\d])', text)
    if not m:
        return text, ''
    return text[:m.start()].strip(), text[m.start():].strip()


def render_requirements(sec, label):
    """三、毕业要求 → 每条两块（要求本体 / 观测点），末尾补一份 12 条总览。

    每块都带上专业名，否则三个专业的同名条目在检索里分不开。
    """
    items = split_items(sec['lines'])
    if [it['no'] for it in items] != list(range(1, 13)):
        raise ValueError('毕业要求条目不是 1..12：%s' % [it['no'] for it in items])
    out, shorts = [], []
    for item in items:
        text = join_lines(item['lines'])
        text = re.sub(r'^毕业要求\s*\d+\s*[:：]\s*', '', text)   # 软件工程专业带这个前缀
        definition, observations = _split_observations(text)
        # 软件工程的要求写成「毕业要求3：设计/开发解决方案。能够针对…」，
        # 短名后面是句号不是冒号，只按冒号切会把整段正文当名字。
        short = re.split(r'[:：。]', definition, 1)[0][:24]
        shorts.append('%d %s' % (item['no'], short))
        page_start = item['page']
        page_end = item['lines'][-1][0] if item['lines'] else item['page']
        out.append({
            'article': '毕业要求%d %s' % (item['no'], short),
            'text': '%s毕业要求%d %s' % (label, item['no'], definition),
            'page_start': page_start,
            'page_end': page_end,
        })
        if observations:
            out.append({
                'article': '毕业要求%d 观测点' % item['no'],
                'text': '%s毕业要求%d「%s」的观测点：%s' % (label, item['no'], short, observations),
                'page_start': page_start,
                'page_end': page_end,
            })
    out.append({
        'article': '毕业要求总览',
        'text': '%s毕业要求共 12 条：%s。' % (label, '；'.join(shorts)),
        'page_start': sec['page_start'],
        'page_end': sec['page_end'],
    })
    return out


def render_support(plan, prog):
    """四、毕业要求与培养目标的支撑关系（表1）。

    写成「培养目标 ← 毕业要求」的倒排形式，而不是「毕业要求N 支撑 …」逐条铺开：
    后者的文本里「毕业要求1…12」各出现一次，任何「毕业要求3 是什么」的问法都会
    被它抢到第一位（实测就是这样），倒排后每个毕业要求号只出现在一条清单里。
    """
    rows = plan.table(prog['support_table'])
    goals = ['培养目标1', '培养目标2', '培养目标3', '培养目标4']
    inverse = {g: [] for g in goals}
    for row in rows[1:]:
        cells = [clean_cell(c) for c in row]
        if not cells or not cells[0] or not cells[0].startswith('毕业要求'):
            continue
        for i, c in enumerate(cells[1:]):
            if c and i < len(goals):
                inverse[goals[i]].append(cells[0].replace('毕业要求', ''))
    bits = ['%s 由毕业要求%s 支撑' % (g, '、'.join(v)) for g, v in inverse.items() if v]
    return [{
        'article': '毕业要求与培养目标支撑关系',
        'text': '%s毕业要求与培养目标的支撑关系矩阵（表1）：%s。' % (prog['label'], '；'.join(bits)),
        'page_start': prog['support_table'][0],
        'page_end': prog['support_table'][0],
    }]


def render_core(plan, prog, sec):
    """六、核心课程（表2）。三个专业的表形状不一样，按 core_shape 走。"""
    groups = []
    if prog['core_shape'] == 'four':
        rows = [[clean_cell(c) for c in r] for r in plan.table(prog['core_tables'][0])]
        body = rows[2:]
        groups = [('核心理论课程', [r[0] for r in body if len(r) > 0 and r[0]]),
                  ('基础实践课程', [r[1] for r in body if len(r) > 1 and r[1]]),
                  ('综合实践课程', [r[2] for r in body if len(r) > 2 and r[2]]),
                  ('前沿创新实践课程', [r[3] for r in body if len(r) > 3 and r[3]])]
    elif prog['core_shape'] == 'three':
        raw = plan.table(prog['core_tables'][0])
        labels = [clean_cell(c) for c in raw[0]]
        names = [[] for _ in labels]
        for row in raw[1:]:
            for i, cell in enumerate(row):
                if i >= len(names):
                    continue
                for piece in str(cell or '').split('\n'):
                    piece = piece.strip()
                    if piece:
                        names[i].append(piece)
        groups = list(zip(labels, names))
    elif prog['core_shape'] == 'two':
        theory, practice = [], []
        for page_index in prog['core_tables']:
            for row in plan.table(page_index):
                cells = [clean_cell(c) for c in row]
                if cells and cells[0] == '核心理论课程':      # 表头
                    continue
                if len(cells) > 0 and cells[0]:
                    theory.append(cells[0])
                if len(cells) > 1 and cells[1]:
                    practice.append(cells[1])
        groups = [('核心理论课程', theory), ('核心实践课程', practice)]
    else:
        raise ValueError('未知 core_shape %r' % prog['core_shape'])

    theory_text = ''
    if prog['core_theory_from_text']:
        lines = [(0, t) for t in _between(sec, r'^1[、.]\s*核心理论课程', r'^2[、.]\s*核心实践课程')]
        theory_text = join_lines(lines)
    if theory_text:
        groups = [g for g in groups if g[0] != '核心理论课程']
        groups.insert(0, ('核心理论课程', [x for x in re.split(r'[、；]', theory_text) if x]))

    parts = ['%s——%s' % (label, '、'.join(names)) for label, names in groups if names]
    pages = [p for p, _ in prog['core_tables']]
    return [{
        'article': '核心课程',
        'text': '%s核心课程：%s。' % (prog['label'], '；'.join(parts)),
        'page_start': min(pages),
        'page_end': max(pages),
    }]


def _between(sec, start_re, end_re):
    out, started = [], False
    for _pno, line in sec['lines']:
        if not started:
            m = re.match(start_re, line)
            if m:
                started = True
                rest = line[m.end():].strip()
                if rest:
                    out.append(rest)
            continue
        if re.match(end_re, line):
            break
        out.append(line)
    return out


def render_credit(plan, prog, sec):
    """九、学分分配和最低毕业学分要求（表3、表4）与表下的注。"""
    out = []
    rows = [[clean_cell(c) for c in r] for r in plan.table(prog['credit_table'])]
    page = prog['credit_table'][0]
    if prog['credit_shape'] == 'v1':
        alloc, total, cat, sub = [], [], '', ''
        mode = 'alloc'
        for row in rows[1:]:
            if not any(row):
                continue
            if row[0].startswith('最低毕业'):
                mode = 'total'
                total.append([c for c in row if c])
                continue
            if mode == 'total':
                total.append([c for c in row if c])
                continue
            if row[0]:
                cat, sub = row[0], row[1]
            elif row[1]:
                sub = row[1]
            nature = row[2] if len(row) > 2 else ''
            cells = [c for c in row if c]
            credit = next((c for c in cells if RE_NUMBER.match(c)), '')
            ratio = next((c for c in cells if RE_RATIO.search(c)), '')
            label = ' '.join(x for x in (cat, sub, nature) if x)
            alloc.append('%s %s 学分（占总学分 %s）' % (label, credit, ratio))
        out.append({
            'article': '学分分配',
            'text': '%s 学分分配（表3）：%s。' % (prog['label'], '；'.join(alloc)),
            'page_start': page, 'page_end': page,
        })
        if len(total) >= 3:
            # total[0] 是「最低毕业学分要求 | 课内教学+实践教学环节 | 课外教育项目」，
            # total[1] 是课外各项的名称，total[2] 是数值（第一个数值属于课内+实践）
            head, labels, values = total[0], total[1], total[2]
            bits = []
            if len(head) > 1 and values:
                bits.append('%s %s' % (head[1], values[0]))
            subs = ['%s %s' % (label, value) for label, value in zip(labels, values[1:])]
            if subs:
                group = head[2] if len(head) > 2 else ''
                bits.append('%s——%s' % (group, '、'.join(subs)) if group else '、'.join(subs))
            out.append({
                'article': '最低毕业学分要求',
                'text': '%s 最低毕业学分要求（表3）：%s。' % (prog['label'], '；'.join(bits)),
                'page_start': page, 'page_end': page,
            })
    else:
        bits, cat, sub = [], '', ''
        for row in rows[1:]:
            if not any(row):
                continue
            label0 = row[0]
            if label0 and not label0.startswith('其中'):
                cat, sub = label0, row[1]
            elif row[1]:
                sub = row[1]
            cells = [c for c in row if c]
            credit = next((c for c in cells if RE_NUMBER.match(c) or '学分' in c), '')
            ratio = next((c for c in cells if RE_RATIO.search(c)), '')
            label = ' '.join(x for x in ((label0 if label0.startswith('其中') else cat), sub) if x)
            if ratio:
                bits.append('%s %s 学分（占总学分 %s）' % (label, credit, ratio))
            else:
                bits.append('%s %s' % (label, credit))
        out.append({
            'article': '学分分配与最低毕业学分要求',
            'text': '%s 学分分配与最低毕业学分要求（表3）：%s。' % (prog['label'], '；'.join(bits)),
            'page_start': page, 'page_end': page,
        })

    if prog['hours_table']:
        rows = [[clean_cell(c) for c in r] for r in plan.table(prog['hours_table'])]
        drop = {'专业培养计划学时与学分', '学时数（学时）', '学分数（分）', '其中：'}
        hour_bits, credit_bits, into_credit = [], [], False
        for row in rows:
            cells = [c for c in row if c and c not in drop]
            if not cells:
                continue
            if any('学分数' in c for c in row):
                into_credit = True
            (credit_bits if into_credit else hour_bits).append(' '.join(cells))
        text = '%s 学时学分统计（表4）：学时数——%s；学分数——%s。' % (
            prog['label'], '；'.join(hour_bits), '；'.join(credit_bits))
        out.append({'article': '学时学分统计', 'text': text,
                    'page_start': prog['hours_table'][0], 'page_end': prog['hours_table'][0]})

    notes = _from_first_note(sec['lines'])
    if notes:
        out.append({
            'article': '学分与学时的计算口径',
            'text': '%s 学分与学时的计算口径：%s' % (prog['label'], notes),
            'page_start': sec['page_end'], 'page_end': sec['page_end'],
        })
    return out


def _from_first_note(lines):
    out, started = [], False
    for _pno, line in lines:
        if not started:
            if RE_NOTE.match(line):
                started = True
            else:
                continue
        out.append(line)
    return join_lines([(0, t) for t in out])


def render_courses(plan, prog, rules_out):
    """课程：把「课程与毕业要求对应关系表」和「教学进程计划表」按课程名合成一块。

    两张表的课程名对不齐（对应关系表写「大学物理B1/物理学原理及工程应用B1」表示二选一、
    写「高等数学A1/A2」表示一门系列课），所以先按归一化名精确匹配，剩下的再用「/」摊回
    进程表里那几门课；两边都对不上的（如「大学英语类」「通识选修课」）单独成块。
    """
    relation, order, relation_page = _read_relation(plan, prog)
    plan_rows = _read_plan(plan, prog, rules_out)
    plan_keys = {r['key'] for r in plan_rows}

    assigned, consumed = {}, set()
    for key in order:
        if key in plan_keys:
            assigned.setdefault(key, set()).update(relation[key])
            consumed.add(key)
    for key in order:
        if key in consumed:
            continue
        targets = _slash_targets(key, plan_keys)
        if targets:
            for target in targets:
                assigned.setdefault(target, set()).update(relation[key])
            consumed.add(key)

    courses = [_course_row(prog, r, sorted(assigned.get(r['key'], ()))) for r in plan_rows]
    for key in order:                       # 只在对应关系表里出现的课程
        if key in consumed:
            continue
        page = relation_page.get(key, prog['relation_pages'][0])
        courses.append({
            'article': '课程：%s' % key,
            'text': '课程：%s（%s）。%s' % (key, prog['label'], _support_text(relation[key])),
            'page_start': page, 'page_end': page,
            'chapter': '十四、课程与毕业要求的对应关系', 'name': key,
        })
    return courses


def _read_relation(plan, prog):
    """表5/表4：课程 → 支撑的毕业要求序号。

    返回 ({课程名: [序号]}, [课程名按出现顺序], {课程名: 页})。
    """
    relation, order, pages = {}, [], {}
    for pno in prog['relation_pages']:
        tables = plan.tables(pno)
        for ti in range(len(tables)):
            for row in tables[ti]:
                cells = [clean_cell(c) for c in row]
                if len(cells) < 3 or not re.fullmatch(r'\d{1,3}', cells[0] or ''):
                    continue
                name = cells[1]
                if not name:
                    continue
                marks = [i for i, c in enumerate(cells[2:], 1) if c]
                key = norm_name(name)
                if key in relation:
                    relation[key] = sorted(set(relation[key]) | set(marks))
                else:
                    relation[key] = sorted(set(marks))
                    order.append(key)
                    pages[key] = pno
    return relation, order, pages


def _read_plan(plan, prog, rules_out):
    """教学进程计划表：表头逐页重复，类别/性质/模块是纵向合并单元格，需要向下继承。"""
    rows, seen = [], set()
    for pno in prog['plan_pages']:
        tables = plan.tables(pno)
        for ti in range(len(tables)):
            cat = nat = mod = ''
            for row in [[clean_cell(c) for c in r] for r in tables[ti]]:
                if not any(row):
                    continue
                if row[0] == '课程类别' or row[4] == '课程名称':      # 逐页重复的表头
                    continue
                if row[0]:
                    cat = row[0]
                if row[1]:
                    nat = row[1]
                if row[2]:
                    mod = row[2]
                code, name, credit, hours = row[3], row[4], row[5], row[6]
                if not name and not credit and not hours:            # 夹在表里的选修规则行
                    text = code or mod
                    if text:
                        rules_out.append({
                            'article': '选修规则',
                            'text': '选修要求（%s%s %s）：%s' % (
                                prog['label'], cat, nat or mod, text),
                            'page_start': pno, 'page_end': pno,
                            'chapter': '十二、教学进程计划表', 'section': mod,
                        })
                    continue
                if not name:
                    continue
                key = norm_name(name)
                if (key, code, row[14]) in seen:                     # 英语分层班表格里重复的行
                    continue
                seen.add((key, code, row[14]))
                rows.append({'key': key, 'name': name, 'cat': cat, 'nat': nat, 'mod': mod,
                             'row': row, 'page': pno})
    return rows


def _slash_targets(key, plan_keys):
    """把「A/B」形式的对应关系摊回进程表里的课程名。

    三种写法都要认：
      「大学物理B1/物理学原理及工程应用B1」——斜杠后是完整课名；
      「高等数学A1/A2」——斜杠后只有尾段，要补前面的共同前缀；
      「面向对象程序设计（C++）/（Java）」——同上，但共同前缀到最后一个括号为止。
    """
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
    """课程块的「支撑毕业要求」。

    写成「第3、第5条」而不是「毕业要求3、毕业要求5」：后者会让 300 多个课程短块
    反复出现「毕业要求」四个字（tf=4）并形成「求3」二元组，在 BM25 里把真正的
    毕业要求条文顶掉（实测「毕业要求3是什么」被这些课程块挤到 267 名）。
    「第3、第5条」保留了语义，又切断了这个二元组。
    """
    if not marks:
        return ''
    return '支撑毕业要求第%s条。' % '、'.join('第%d' % m for m in marks)


def _course_row(prog, item, mapping):
    row = item['row']
    cat, nat, mod = item['cat'], item['nat'], item['mod']
    name = item['name']
    text = name
    if row[3]:
        text = '%s（%s，课程代码 %s）' % (name, prog['label'], row[3])
    else:
        text = '%s（%s）' % (name, prog['label'])
    detail = []
    if cat:
        detail.append('类别 %s%s' % (cat, (' / ' + nat) if nat and nat != cat else ''))
    if mod:
        detail.append('模块 %s' % mod)
    if row[5]:
        detail.append('学分 %s' % row[5])
    if row[6]:
        detail.append('总学时 %s' % row[6])
    for idx, label in ((7, '理论学时'), (8, '实践学时'), (9, '实验学时'), (10, '上机学时')):
        if len(row) > idx and row[idx]:
            detail.append('%s %s' % (label, row[idx]))
    if row[11]:
        detail.append('开课学期 %s' % row[11].replace(',', '、'))
    if row[12]:
        detail.append('考核方式 %s（%s）' % (row[12], '考试' if row[12] == 'S' else '考查'))
    if row[13]:
        detail.append('起止周 %s' % row[13])
    if row[14]:
        detail.append('备注 %s' % row[14])
    body = '课程：%s。%s%s' % (text, '；'.join(detail) + '。' if detail else '', _support_text(mapping))
    return {'article': '课程：%s' % name, 'text': body, 'page_start': item['page'],
            'page_end': item['page'], 'chapter': cat, 'section': mod, 'name': name}


# ---------------------------------------------------------------- 组装

def build_program(plan, prog):
    chunks = []
    lines = plan.page_lines(prog['text_pages'])
    sections = split_sections(lines)
    seen = {}
    for sec in sections:
        seen[sec['num']] = sec
    # 十二～十四 可能在表格页上（不在 text_pages 里），只要正文八个章节齐就行
    required = [n for n, kind in SECTION_KIND.items() if kind != 'skip']
    missing = [n for n in required if n not in seen]
    if missing:
        raise ValueError('第 %d 个专业的正文章节缺 %s' % (prog['index'], missing))

    rules, courses = [], None
    for sec in sections:
        kind = SECTION_KIND.get(sec['num'])
        article = None
        page_start, page_end = sec['page_start'], sec['page_end']
        rows = []
        if kind == 'identity':
            article, text = '专业名称与代码', render_identity(sec)
            rows = [{'article': article, 'text': text, 'page_start': page_start, 'page_end': page_end}]
        elif kind == 'whole':
            body = join_lines(sec['lines'])
            if sec['num'] == '七':
                # 学制与授予学位各自只有几个字，单独成块时太短、检索不到（实测「第二学士学位
                # 要读几年」命中的是选修规则）。合成一块，并带上专业名。
                degree = join_lines(seen['八']['lines']) if '八' in seen else ''
                text = '%s学制与授予学位：%s；授予学位：%s。' % (
                    prog['label'], body.rstrip('。'), degree.rstrip('。'))
                rows = [{'article': '学制与授予学位', 'text': text,
                         'page_start': page_start, 'page_end': seen['八']['page_end'] if '八' in seen else page_end}]
            elif sec['num'] == '八':
                rows = []                     # 已并入「七、学制」
            else:
                label = SECTION_LABEL.get(sec['num'])
                text = '%s%s：%s' % (prog['label'], label, body) if label else body
                rows = [{'article': sec['title'], 'text': text,
                         'page_start': page_start, 'page_end': page_end}]
        elif kind == 'items':
            for item in split_items(sec['lines']):
                body = join_lines(item['lines'])
                if not body:
                    continue
                head = item['no']
                if sec['num'] == '三':
                    continue                    # 毕业要求单独渲染，带观测点
                rows.append({'article': '%s%d' % (sec['title'], head),
                             'text': '%s%d. %s' % (sec['title'], head, body),
                             'page_start': item['page'],
                             'page_end': item['lines'][-1][0] if item['lines'] else item['page']})
        elif kind == 'support':
            rows = render_support(plan, prog)
        elif kind == 'core':
            rows = render_core(plan, prog, sec)
        elif kind == 'credit':
            rows = render_credit(plan, prog, sec)
        else:
            continue

        if sec['num'] == '三':
            rows = render_requirements(sec, prog['label'])
        if sec['num'] == '十一' and not rows:
            raise ValueError('有关说明没切出条目')
        # chapter 只取章节号与短名（「一、专业名称」），不带「：计算机科学与技术…」这种值
        chapter = re.split(r'[:：]', sec['heading'], 1)[0]
        for row in rows:
            row.setdefault('chapter', chapter)
            chunks.append(row)

    courses = render_courses(plan, prog, rules)
    chunks.extend(rules)
    chunks.extend(courses)

    out = []
    for row in chunks:
        text, rest = cut(row['text'])
        parts = [text] + ([rest] if rest else [])
        for i, part in enumerate(parts):
            if len(part) < 10:
                continue
            out.append({
                'doc': prog['name'],
                'doc_index': prog['index'],
                'chapter': row.get('chapter') or '',
                'section': row.get('section') or '',
                'article': row['article'],
                'page_start': row['page_start'],
                'page_end': row['page_end'],
                'source': '《%s》%s 第%d页' % (prog['name'], row['article'], row['page_start']),
                'text': part,
                'chars': len(part),
                # 这份语料里每块都是一个原子事实（一章节/一条毕业要求/一门课/一条说明），
                # 短不等于切错，所以只把超长块标出来给人复核。
                'needs_review': len(part) > MAX_CHUNK,
            })
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--pdf', required=True)
    ap.add_argument('--out', required=True)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)

    plan = Plan(args.pdf)
    pages = {}
    for pno in range(1, plan.pages + 1):
        pages[pno] = plan.page_text(pno)

    fulltext = '\n'.join('<<< 第%d页 >>>\n%s' % (k, pages[k]) for k in sorted(pages))
    with open(os.path.join(args.out, 'major_fulltext.txt'), 'w', encoding='utf-8') as f:
        f.write(fulltext)
    with open(os.path.join(args.out, 'major_pages.json'), 'w', encoding='utf-8') as f:
        json.dump([{'page': k, 'text': pages[k]} for k in sorted(pages)], f,
                  ensure_ascii=False, indent=1)

    chunks, docs = [], []
    seq = ID_BASE
    for prog in PROGRAMS:
        mine = build_program(plan, prog)
        for row in mine:
            seq += 1
            row['id'] = 'hb-%04d' % seq
        mine.sort(key=lambda r: (r['page_start'], r['page_end']))
        chunks.extend(mine)
        docs.append({
            'index': prog['index'], 'name': prog['name'],
            'page_start': prog['pages'][0], 'page_end': prog['pages'][1],
            'chunks': len(mine), 'chars': sum(r['chars'] for r in mine),
            'chapters': len({r['chapter'] for r in mine if r['chapter']}),
            'articles': len([r for r in mine if r['article'].startswith('课程：')]),
        })

    with open(os.path.join(args.out, 'major_chunks.jsonl'), 'w', encoding='utf-8') as f:
        for row in chunks:
            f.write(json.dumps(row, ensure_ascii=False) + '\n')
    with open(os.path.join(args.out, 'major_docs.json'), 'w', encoding='utf-8') as f:
        json.dump({'source': os.path.basename(args.pdf), 'pages': plan.pages,
                   'chunks': len(chunks), 'chars': sum(r['chars'] for r in chunks),
                   'docs': docs}, f, ensure_ascii=False, indent=1)

    print('pages: %d | chunks: %d | chars: %d | docs: %d' % (
        plan.pages, len(chunks), sum(r['chars'] for r in chunks), len(docs)))
    for doc in docs:
        print('  [%d] %-46s p%d-%d  %3d 块 %6d 字' % (
            doc['index'], doc['name'][:46], doc['page_start'], doc['page_end'],
            doc['chunks'], doc['chars']))
    review = [r for r in chunks if r['needs_review']]
    print('needs_review: %d' % len(review))
    for row in review[:20]:
        print('  %s %s (%d 字) %s' % (row['id'], row['article'], row['chars'], row['source']))
    return 0


if __name__ == '__main__':
    sys.exit(main())
