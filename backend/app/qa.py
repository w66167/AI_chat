# -*- coding: utf-8 -*-
"""问答条目：手册 30 条 + 培养方案 10 条，首页常问与追问推荐共用一份。

为什么要有这个模块：
    `/v1/suggestions`（首页常问）在 handbook.py，`/v1/ask` 的追问建议在 answer.py，
    两处各自读文件就会出现「首页推了培养方案的问题、答题时却不推」这种割裂。
    接入第二个知识库后文件不止一份，读文件与合并的逻辑集中在这里，加库只改 FILES。

文件约定（与 handbook_qa.json 相同）：
    {"meta": {...}, "categories": [...], "entries": [{id, category, title, aliases, ...}]}
条目顺序决定常问的先后，所以按 FILES 的顺序追加，不在运行时排序。
"""
import json
import os

from .config import KB_DIR

FILES = ('handbook_qa.json', 'major_qa.json')

_cache = {'registry': None}


def _load(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def registry():
    """合并后的 {'categories': [...], 'entries': [...]}；文件缺失只跳过，不影响其它库。"""
    if _cache['registry'] is None:
        categories, entries = [], []
        for name in FILES:
            path = os.path.join(KB_DIR, 'data', name)
            try:
                data = _load(path)
            except (OSError, ValueError):
                continue
            for category in data.get('categories') or []:
                if category not in categories:
                    categories.append(category)
            entries.extend(data.get('entries') or [])
        _cache['registry'] = {'categories': categories, 'entries': entries}
    return _cache['registry']


def entries():
    return registry()['entries']


def by_id():
    return {entry['id']: entry for entry in entries()}
