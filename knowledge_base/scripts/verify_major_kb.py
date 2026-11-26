# -*- coding: utf-8 -*-
"""验收：用真实生产检索链（hybrid + rerank）问一批培养方案问题，看命中。

用法：python scripts/verify_major_kb.py
不走大模型，只看检索排序——答案质量的上限由检索决定。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from kb import config                      # noqa: E402
from kb.hybrid import build_retrievers     # noqa: E402

# (问题, 期望命中的 article 关键词：字符串或字符串元组，None 表示只看命中什么)
CASES = [
    ('计算机科学与技术专业要修多少学分才能毕业？', '最低毕业学分要求'),
    ('毕业要求3是什么？', '毕业要求3'),
    ('数据结构是几学分，第几个学期开？', '课程：数据结构'),
    ('软件工程专业的核心课程有哪些？', '核心课程'),
    ('计算机科学与技术（第二学士学位）要读几年？', '学制与授予学位'),
    ('计算机专业授予什么学位？', '学制与授予学位'),
    ('这个专业读几年？', '学制与授予学位'),
    ('专业选修课需要修多少学分？', ('选修规则', '有关说明', '学分分配')),
    ('面向对象程序设计（Java）和（C++）必须都修吗？', '有关说明'),
    ('软件工程的模块选修课至少要选多少学分？', '选修规则'),
    ('计算机组成原理（甲）多少学时？', '课程：计算机组成原理（甲）'),
    ('毕业实习是劳动教育课内依托课程吗？', '有关说明'),
    ('这个专业的培养目标是什么？', '培养目标'),
    ('计算机科学与技术专业的毕业要求有哪些？', '毕业要求总览'),
    ('计算机科学与技术专业有哪些毕业要求？', '毕业要求总览'),
    ('专业特色是什么？', '专业特色'),
    ('毕业要求8支撑哪些培养目标？', '支撑关系'),
    ('学期考核方式里 S 和 C 分别代表什么？', '有关说明'),
    # 跨库干扰检查：这些应该落在学生手册，而不是培养方案
    ('宿舍几点熄灯？', '第二十二条'),
    ('挂科了还能补考吗？', None),
]


def main():
    cfg = config.load()
    started = time.time()
    retriever = build_retrievers(cfg, ['hybrid+rerank'], log=lambda m: None)['hybrid+rerank']
    print('检索器就绪（%.0f 秒）\n' % (time.time() - started))
    hits = misses = 0
    for question, expect in CASES:
        wanted = (expect,) if isinstance(expect, str) else (expect or ())
        t0 = time.time()
        top = retriever.search(question, k=3)
        cost = time.time() - t0
        lines = []
        ok = None
        for cid, score in top:
            chunk = retriever.chunks[cid]
            lines.append('      %-9s %-6.3f %-28s %s' % (
                cid, score, chunk.article[:28], chunk.source))
            if wanted and any(w in chunk.article for w in wanted):
                ok = True
            elif wanted and ok is None:
                ok = False
        if wanted:
            hits += 1 if ok else 0
            misses += 0 if ok else 1
        print('%s %s  (%.2fs)' % ('命中' if ok is not False else '未中', question, cost))
        print('\n'.join(lines))
    print('\n期望命中 %d 条，命中 %d 条，未中 %d 条' % (hits + misses, hits, misses))
    return 0


if __name__ == '__main__':
    sys.exit(main())
