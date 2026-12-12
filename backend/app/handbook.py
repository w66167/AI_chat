# -*- coding: utf-8 -*-
"""知识库浏览：目录、文件、条文原文与关键词搜索。

问答给的是「整理过的回答」，这里给的是「原文」。两者互为出口：
回答里的每条引用都能点进条文原文，条文页也能回到问答继续问。

可见范围和问答完全一致——都由 libraries 按身份决定。
浏览数据是注册表驱动的：每个知识库在 libraries.json 里用 chunks_path 声明自己的语料，
目录、搜索、原文全部从这些语料生成。新增知识库只要登记注册表并备好语料，
不需要改这个文件。浏览分类由知识库的 browse_category / browse_categories 声明，
都不写时用知识库名作分类。
"""
import json
import os
import re

from . import libraries, qa
from .config import KB_DIR

# 游客只推荐公开法规与访客服务，不能推荐校内手册条目。
GUEST_SOURCES = {
    '对学校的处分不服可以申诉吗？': 'hb-061',
    '访客怎么预约入校？': 'vs-001',
    '访客申请需要填写车牌信息吗？': 'vs-002',
    '休学期间还算在校学生吗？': 'hb-029',
}
GUEST_QUESTIONS = list(GUEST_SOURCES)

# 教师、行政人员优先处理学生管理事项。复用已有问答标题及其原文依据，
# 不推荐尚未接入语料的教职工人事问题；前五条也与学生首页的推荐不同。
TEACHER_QUESTION_IDS = ('hd-003', 'hd-010', 'hd-008', 'hd-022', 'hd-005',
                        'hd-007', 'hd-021', 'hd-002')
SUGGESTION_TITLES = {'guest': '游客常问', 'student': '学生常问',
                     'teacher': '教师、行政人员常问'}

_state = {'chunks': None, 'docs': None, 'plans': None, 'by_id': None, 'order': None, 'qa': None, 'bm25': None}


def _browse_groups(kb):
    """一个知识库的浏览分类：[(分类名, [doc_index, ...] 或 None), ...]。

    browse_categories 按 doc_index 把库内文件细分（声明顺序即目录顺序）；
    browse_category 整库归一个分类；None 表示库内全部文件。
    """
    groups = kb.get('browse_categories')
    if groups:
        return [(g['name'], list(g['doc_indexes'])) for g in groups]
    return [(kb.get('browse_category') or kb['name'], None)]


def _load():
    """按注册表装载全部语料：文件清单直接从切块汇总，不再依赖单独的 docs 清单。

    文件以 (知识库, doc_index) 定位——不同语料的 doc_index 各自从 1 编号，会重号。
    """
    if _state['chunks'] is not None:
        return _state
    chunks, docs, plans = [], {}, []
    corpora = {}
    for kb in libraries.libraries():
        rel = kb.get('chunks_path')
        if not rel:
            continue
        path = rel if os.path.isabs(rel) else os.path.join(KB_DIR, rel)
        if not os.path.exists(path):
            continue        # 语料还没补（例如教职工手册）：跳过，不影响其它库
        if path not in corpora:
            with open(path, encoding='utf-8') as f:
                corpora[path] = [json.loads(line) for line in f if line.strip()]
        span = kb.get('doc_index') or None
        by_index = {}
        for row in corpora[path]:
            index = int(row.get('doc_index') or 0)
            if span and not (span[0] <= index <= span[1]):
                continue
            c = dict(row, kb_id=kb['id'], doc_index=index)
            chunks.append(c)
            doc = by_index.get(index)
            if doc is None:
                doc = by_index[index] = {'kb_id': kb['id'], 'index': index, 'name': c['doc'],
                                         'page_start': c['page_start'], 'page_end': c['page_end'],
                                         'chunks': 0, 'articles': 0}
            doc['page_start'] = min(doc['page_start'], c['page_start'])
            doc['page_end'] = max(doc['page_end'], c['page_end'])
            doc['chunks'] += 1
            doc['articles'] += 1 if c.get('article') else 0
        if not by_index:
            continue
        # 分类方案：按声明顺序取文件；没被声明覆盖的文件归入库名兜底分类，一份都不丢。
        plan, used = [], set()
        for name, indexes in _browse_groups(kb):
            picked = ([by_index[i] for i in indexes if i in by_index] if indexes is not None
                      else [by_index[i] for i in sorted(by_index)])
            picked = [d for d in picked if d['index'] not in used]
            used.update(d['index'] for d in picked)
            if picked:
                plan.append((name, picked))
        leftover = [by_index[i] for i in sorted(by_index) if i not in used]
        if leftover:
            plan.append((kb.get('browse_category') or kb['name'], leftover))
        for name, picked in plan:
            for d in picked:
                d['category'] = name
                d['articles'] = d['articles'] or d['chunks']
        docs.update({(kb['id'], d['index']): d for d in by_index.values()})
        plans.append((kb['id'], plan))
    _state.update(chunks=chunks, docs=docs, plans=plans,
                  by_id={c['id']: c for c in chunks},
                  order={c['id']: i for i, c in enumerate(chunks)})
    return _state


def _qa_entries():
    """手册与培养方案的问答条目（合并后的单份清单，见 qa.py）。"""
    return qa.registry()


def _allowed(identity):
    return {item['id'] for item in libraries.for_identity(identity)}


def _needs_identity(kb_id):
    """这份文件的库是不是「要登录在校身份」才能看。

    只有这类才计入 hidden 的登录提示。纯游客库（audience 只有 guest）在校身份
    本来就看不了，把它算成「待绑定身份」会误导学生多出一份查不到的校内规章。
    """
    kb = libraries.library(kb_id) or {}
    audience = kb.get('audience') or []
    return bool(audience) and 'guest' not in audience


def _doc_brief(doc):
    kb = libraries.library(doc['kb_id']) or {}
    return {'index': doc['index'], 'name': doc['name'], 'category': doc['category'],
            'page_start': doc['page_start'], 'page_end': doc['page_end'],
            'pages': doc['page_end'] - doc['page_start'] + 1,
            'articles': doc['articles'], 'chunks': doc['chunks'],
            'kb_id': doc['kb_id'], 'kb_name': kb.get('name', '')}


def catalog(identity):
    """目录：按分类分组的文件清单，只含当前身份能看的；另给出被隐藏的数量用于提示登录。"""
    allowed = _allowed(identity)
    state = _load()
    groups, hidden = [], 0
    for kb_id, plan in state['plans']:
        if kb_id not in allowed:
            if _needs_identity(kb_id):
                hidden += sum(len(picked) for _, picked in plan)
            continue
        for name, picked in plan:
            briefs = [_doc_brief(d) for d in picked]
            # 同名分类跨库合并：16 个学院都声明「培养方案」，目录里应是一组而不是 16 组
            for g in groups:
                if g['category'] == name:
                    g['docs'].extend(briefs)
                    break
            else:
                groups.append({'category': name, 'docs': briefs})
    return {'groups': groups, 'visible': sum(len(g['docs']) for g in groups), 'hidden': hidden,
            'total': len(state['docs'])}


def _article_brief(c, full=False):
    text = c['text']
    out = {'id': c['id'], 'article': c.get('article') or '', 'chapter': c.get('chapter') or '',
           'section': c.get('section') or '', 'page_start': c['page_start'],
           'page_end': c['page_end'], 'chars': len(text)}
    if full:
        out['text'] = text
    else:
        out['preview'] = text[:60] + ('…' if len(text) > 60 else '')
    return out


def document(identity, kb_id, index):
    """一份文件的全部条文（预览），按章分组。文件以 (知识库, doc_index) 定位。
    无权查看或不存在都返回 None——不区分两者，避免透露受限文件是否存在。"""
    state = _load()
    doc = state['docs'].get((kb_id, index))
    if not doc or kb_id not in _allowed(identity):
        return None
    chapters, current = [], None
    for c in state['chunks']:
        if c['kb_id'] != kb_id or c['doc_index'] != index:
            continue
        title = c.get('chapter') or ''
        if current is None or current['chapter'] != title:
            current = {'chapter': title, 'articles': []}
            chapters.append(current)
        current['articles'].append(_article_brief(c))
    return {'doc': _doc_brief(doc), 'chapters': chapters}


def article(identity, chunk_id):
    state = _load()
    c = state['by_id'].get(chunk_id)
    if not c or c['kb_id'] not in _allowed(identity):
        return None
    out = _article_brief(c, full=True)
    kb_id = c['kb_id']
    kb = libraries.library(kb_id) or {}
    out.update({'doc': c['doc'], 'doc_index': c['doc_index'], 'source': c['source'],
                'category': state['docs'][(kb_id, c['doc_index'])]['category'],
                'kb': libraries.citation_kb(kb_id), 'scope': kb.get('scope_text', ''),
                'needs_review': bool(c.get('needs_review'))})
    # 上一条 / 下一条：只在同一份文件内翻
    i = state['order'][chunk_id]
    chunks = state['chunks']

    def same_doc(other):
        return other is not None and other['kb_id'] == kb_id and other['doc_index'] == c['doc_index']

    prev_c = chunks[i - 1] if i > 0 and same_doc(chunks[i - 1]) else None
    next_c = chunks[i + 1] if i + 1 < len(chunks) and same_doc(chunks[i + 1]) else None
    out['prev'] = {'id': prev_c['id'], 'article': prev_c.get('article') or ''} if prev_c else None
    out['next'] = {'id': next_c['id'], 'article': next_c.get('article') or ''} if next_c else None
    return out


def _snippet(text, terms, width=70):
    pos = -1
    for t in terms:
        pos = text.find(t)
        if pos >= 0:
            break
    if pos < 0:
        return text[:width] + ('…' if len(text) > width else '')
    start = max(0, pos - 18)
    end = min(len(text), start + width)
    return ('…' if start else '') + text[start:end] + ('…' if end < len(text) else '')


def search(identity, query, limit=20):
    """关键词搜索条文原文。整词出现的排前面，其余按二元词 BM25。"""
    query = re.sub(r'\s+', '', query or '')[:40]
    if not query:
        return []
    state = _load()
    if _state['bm25'] is None:
        from kb.lexical import BM25Retriever
        _state['bm25'] = BM25Retriever(None, [(c['id'], '%s %s %s' % (c['doc'], c.get('article') or '', c['text']))
                                              for c in state['chunks']])
    allowed = _allowed(identity)
    scored = []
    for chunk_id, score in _state['bm25'].score_all(query):
        c = state['by_id'][chunk_id]
        if score <= 0 or c['kb_id'] not in allowed:
            continue
        if query in c['text'] or query in c['doc']:
            score += 100.0
        scored.append((score, c))
    scored.sort(key=lambda x: -x[0])
    out = []
    for _, c in scored[:limit]:
        item = _article_brief(c)
        item.update({'doc': c['doc'], 'doc_index': c['doc_index'],
                     'snippet': _snippet(c['text'], [query, query[:2]])})
        out.append(item)
    return out


def suggestions(identity, limit=8):
    """按服务端认定的身份推荐有原文依据的问题；展示范围和检索权限分开。"""
    allowed = _allowed(identity)
    if 'student-handbook' not in allowed:
        return {'identity_type': identity, 'title': SUGGESTION_TITLES['guest'],
                'placeholder': '例如：' + GUEST_QUESTIONS[0],
                'questions': GUEST_QUESTIONS[:limit], 'groups': []}
    qa = _qa_entries()
    teacher = identity in ('teacher', 'staff')
    entries = qa['entries']
    if teacher:
        by_id = {entry['id']: entry for entry in entries}
        entries = [by_id[entry_id] for entry_id in TEACHER_QUESTION_IDS if entry_id in by_id]
    groups = []
    for category in qa.get('categories') or []:
        titles = [e['title'] for e in entries if e.get('category') == category]
        if titles:
            groups.append({'category': category, 'questions': titles})
    if teacher:
        picked = [entry['title'] for entry in entries[:limit]]
    else:
        # 学生保留七类三十题，每类轮流取一条，覆盖入学、考试、毕业、生活等事项。
        picked, depth = [], 0
        while len(picked) < limit and any(depth < len(g['questions']) for g in groups):
            for g in groups:
                if depth < len(g['questions']) and len(picked) < limit:
                    picked.append(g['questions'][depth])
            depth += 1
    role = 'teacher' if teacher else 'student'
    return {'identity_type': identity, 'title': SUGGESTION_TITLES[role],
            'placeholder': '例如：' + picked[0] if picked else '请输入具体问题',
            'questions': picked, 'groups': groups}
