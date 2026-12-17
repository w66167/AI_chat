# -*- coding: utf-8 -*-
"""把课程和专业简称补成语料中的正式名称，帮助不同检索器统一理解问法。"""
import json
import os
import re

from .config import KB_DIR

_PATH = os.path.join(KB_DIR, 'data', 'entity_aliases.json')
_ALIASES = None
_KNOWN_TEXT = {'chunks': None, 'text': ''}


def _load_aliases():
    global _ALIASES
    if _ALIASES is None:
        with open(_PATH, encoding='utf-8') as f:
            data = json.load(f)
        aliases = {}
        for entity in data.get('entities') or []:
            canonical = (entity.get('canonical') or '').strip()
            if not canonical:
                continue
            for alias in entity.get('aliases') or []:
                alias = str(alias).strip()
                if alias:
                    aliases.setdefault(alias, set()).add(canonical)
        _ALIASES = aliases
    return _ALIASES


def _matches(query, alias):
    """拉丁字母简称按单词边界匹配，避免 DS 命中 words 等普通英文。"""
    if re.search(r'[A-Za-z]', alias):
        pattern = r'(?<![A-Za-z0-9])' + re.escape(alias) + r'(?![A-Za-z0-9])'
        return list(re.finditer(pattern, query, re.IGNORECASE))
    return list(re.finditer(re.escape(alias), query))


def expand_query(query, chunks):
    """只给检索器追加语料中存在的规范名称，原问题由调用方继续保留。"""
    aliases = _load_aliases()
    if _KNOWN_TEXT['chunks'] is not chunks:
        _KNOWN_TEXT['text'] = '\n'.join('%s\n%s' % (chunk.doc, chunk.article)
                                        for chunk in chunks.values())
        _KNOWN_TEXT['chunks'] = chunks
    known_text = _KNOWN_TEXT['text']
    candidates = []
    for alias, canonicals in aliases.items():
        if len(canonicals) != 1:
            continue
        canonical = next(iter(canonicals))
        if canonical not in known_text:
            continue
        for match in _matches(query, alias):
            candidates.append((match.start(), match.end(), len(alias), canonical))

    # 同一位置有长短简称重叠时优先采用较长的实体名，例如「计科二学位」优先于「计科」。
    selected, occupied = [], []
    for start, end, _length, canonical in sorted(
            candidates, key=lambda item: (item[0], -item[2], item[1])):
        if any(start < right and end > left for left, right in occupied):
            continue
        occupied.append((start, end))
        if canonical not in query and canonical not in selected:
            selected.append(canonical)

    return query if not selected else query + ' ' + ' '.join(selected)
