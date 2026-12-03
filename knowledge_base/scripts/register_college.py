# -*- coding: utf-8 -*-
"""把 parse_program.py 的产出注册进知识库注册表与检索配置（批量加院只跑这一个脚本）。

用法：
    python register_college.py --slug n14 --college 圣光机联合学院          # 注册（index_ready=false）
    python register_college.py --slug n14 --college 圣光机联合学院 --ready  # 索引建好后置为可检索

做三件事：
    1. data/libraries.json：按 kb_id upsert 一个 library（documents/summary 从 docs.json 自动生成）
    2. config.json：把 data/major_<slug>_chunks.jsonl 加入 corpus.chunks_paths（去重）
    3. 不改小程序端——跑 export_libraries.py 同步
"""
import argparse
import json
import os

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAVEAT = ('以上是 2025 级培养方案的表述。培养方案按年级适用，若学校或学院已调整课程与学分要求，'
          '请以你所在年级适用的版本和教务处最新通知为准。')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--slug', required=True)
    ap.add_argument('--college', required=True)
    ap.add_argument('--kb-id', default=None)
    ap.add_argument('--aliases', default='', help='问句路由用的学院别名，逗号分隔')
    ap.add_argument('--ready', action='store_true')
    args = ap.parse_args()
    kb_id = args.kb_id or 'major-%s' % args.slug

    docs = json.load(open(os.path.join(BASE, 'data', 'major_%s_docs.json' % args.slug),
                          encoding='utf-8'))
    if docs.get('errors'):
        raise SystemExit('解析有硬错误，先修复再注册：%s' % docs['errors'])
    programs = docs['docs']
    rel = 'data/major_%s_chunks.jsonl' % args.slug
    entry = {
        'id': kb_id,
        'name': '%s培养方案' % args.college,
        'audience': ['student', 'teacher', 'staff'],
        'version': 'major-%s-2025-v1' % args.slug,
        'updated_at': '2025-09-01',
        'content_status': 'ready',
        'index_ready': bool(args.ready),
        'scope_text': '杭州电子科技大学%s · 2025 级' % args.college,
        'summary': '%s2025 级 %d 个专业的培养方案：%s。含培养目标、毕业要求及观测点、核心课程、'
                   '学分分配与最低毕业学分要求，以及逐门课程的学分/学时/开课学期/考核方式'
                   '（共 %d 块）。' % (args.college, len(programs),
                                      '、'.join(p['label'] for p in programs), docs['chunks']),
        'documents': [{'title': '《%s》' % p['name'], 'version': '2025级',
                       'updated_at': '2025-09-01',
                       'pages': p['page_end'] - p['page_start'] + 1} for p in programs],
        'chunks_path': rel,
        'kind': 'college-plan',
        'aliases': [a.strip() for a in args.aliases.split(',') if a.strip()],
        'caveat': CAVEAT,
    }

    lib_path = os.path.join(BASE, 'data', 'libraries.json')
    registry = json.load(open(lib_path, encoding='utf-8'))
    libs = registry['libraries']
    for i, item in enumerate(libs):
        if item['id'] == kb_id:
            libs[i] = entry
            break
    else:
        # 插在「教职工手册」（内容待补）之前，保持待补库在末尾
        pos = next((i for i, x in enumerate(libs) if x['id'] == 'staff-handbook'), len(libs))
        libs.insert(pos, entry)
    with open(lib_path, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(registry, f, ensure_ascii=False, indent=2)
        f.write('\n')

    cfg_path = os.path.join(BASE, 'config.json')
    cfg = json.load(open(cfg_path, encoding='utf-8'))
    paths = cfg['corpus'].setdefault('chunks_paths', [])
    if rel not in paths:
        paths.append(rel)
        with open(cfg_path, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.write('\n')
    print('%s：%s（%d 专业 / %d 块，index_ready=%s）' % (
        kb_id, entry['name'], len(programs), docs['chunks'], entry['index_ready']))


if __name__ == '__main__':
    main()