# -*- coding: utf-8 -*-
"""知识库路由与出处标注的离线测试。

特点：**不需要 GPU、不需要加载嵌入/重排模型**。
检索器用 FakeRetriever 顶替，只验证「按身份选库 → 在范围内检索 → 引用带知识库」这条链路。

跑法（在仓库根目录）：
    python backend/tests/test_libraries.py            # 直接运行
    python -m pytest backend/tests/test_libraries.py  # 装了 pytest 也可以
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
ROOT = os.path.dirname(BACKEND)
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from app import answer, libraries                      # noqa: E402
from app.schemas import AskRequest                     # noqa: E402
from kb import config as kb_config                     # noqa: E402
from kb.corpus import load_all_chunks                  # noqa: E402

KB_DIR = os.path.join(ROOT, 'knowledge_base')
MINI_LIBRARIES = os.path.join(ROOT, 'campus-assistant', 'miniprogram', 'data', 'libraries.js')
MINI_APP_JSON = os.path.join(ROOT, 'campus-assistant', 'miniprogram', 'app.json')
MINI_STORE = os.path.join(ROOT, 'campus-assistant', 'miniprogram', 'utils', 'store.js')


class FakeRetriever:
    """固定返回给定顺序的知识块，分数稳定在「正常作答」档。只验证路由与出处。"""

    def __init__(self, chunks, ids=None, score=3.0):
        self.chunks = {c.id: c for c in chunks}
        self._ids = list(ids) if ids else [c.id for c in chunks]
        self.score = score

    def search(self, query, k=3):
        return [(cid, self.score - i * 0.01) for i, cid in enumerate(self._ids[:k])]


def ask(question, identity, retriever):
    request = AskRequest(question=question, session_id='test-session',
                         scope={'identity_type': identity})
    # generate=False：这里只测路由与出处，不调用大模型（生成层的测试在 test_service.py）
    return answer.respond(request, retriever=retriever, generate=False)


DORM = 'hb-510'      # 《学生住宿管理规定》第二十二条，属于学生手册（校内规章）
LAW = 'hb-002'       # 《普通高等学校学生管理规定》第一条，属于国家教育法规
PLAN = 'hb-1087'     # 计算机科学与技术专业培养方案里的「课程：数据结构」，属于培养方案


def load():
    """按 config.json 的 corpus.chunks_paths 装载全部语料，和学生手册 + 培养方案两份文件对齐。"""
    return load_all_chunks(kb_config.load(KB_DIR))


# ---------------------------------------------------------------- 注册表

def test_registry_matches_miniprogram():
    """后端读的 libraries.json 与小程序 require 的 libraries.js 必须是同一份内容。

    两边不一致会出现「后端检索了学生手册、前端显示公开指南」这种最难的排查项，
    所以这里做一次字面比对。
    """
    with open(MINI_LIBRARIES, encoding='utf-8') as f:
        js = f.read()
    for item in libraries.libraries():
        assert '"id": "%s"' % item['id'] in js, '小程序端缺少知识库 %s' % item['id']
        assert json.dumps(item['audience'], ensure_ascii=False) in js, \
            '知识库 %s 的身份范围没有同步到小程序端' % item['id']
    for item in libraries.registry()['identities']:
        assert '"id": "%s"' % item['id'] in js, '小程序端缺少身份 %s' % item['id']


def test_user_app_has_no_admin_roles():
    """用户端小程序只保留使用者身份；管理端角色留在注册表里但不进小程序。

    「知识维护人员 / 知识审核员」是对系统负责而不是使用系统的角色，
    它们的能力由 knowledge_base/scripts/kb_admin.py 承接，所以：
      注册表里要留着（后端按 identity_type='staff' 路由要能对上），
      小程序的角色清单里不能有（否则又变成客户端切角色就能维护知识）。
    """
    identities = libraries.registry()['identities']
    app_ids = [i['id'] for i in identities if i.get('app') is True]
    admin_ids = [i['id'] for i in identities if i.get('app') is False]
    assert app_ids == ['guest', 'student', 'teacher'], app_ids
    assert admin_ids == ['maintainer', 'reviewer'], admin_ids
    # staff 仍出现在知识库范围里，后端路由与 kb_admin 都依赖它
    assert 'staff' in libraries.library('staff-handbook')['audience']

    with open(MINI_STORE, encoding='utf-8') as f:
        store_js = f.read()
    assert 'item.app === true' in store_js, '小程序应只加载 app === true 的身份'
    for role_id in admin_ids:
        assert "'%s'" % role_id not in store_js, '用户端不应写死管理端角色 id：%s' % role_id

    import re
    with open(MINI_APP_JSON, encoding='utf-8') as f:
        pages = json.load(f)['pages']
    assert not any(re.search(r'manage', page) for page in pages), pages


def test_identity_routing():
    # 学院培养方案按注册表 kind=college-plan 动态取：加院不改这条测试
    college_ids = [i['id'] for i in libraries.libraries() if i.get('kind') == 'college-plan']
    assert [i['id'] for i in libraries.for_identity('guest')] == ['public-guide', 'visitor-guide']
    assert [i['id'] for i in libraries.for_identity('student')] == \
        ['public-guide', 'student-handbook'] + college_ids
    assert [i['id'] for i in libraries.for_identity('teacher')] == \
        ['public-guide', 'student-handbook'] + college_ids + ['staff-handbook']
    assert [i['id'] for i in libraries.for_identity('staff')] == \
        ['public-guide', 'student-handbook'] + college_ids + ['staff-handbook']
    # 国家教育法规、学生手册、各学院培养方案、访客系统都已接入检索；教职工手册内容待补
    assert [i['id'] for i in libraries.searchable_for('student')] == \
        ['public-guide', 'student-handbook'] + college_ids
    assert [i['id'] for i in libraries.searchable_for('guest')] == ['public-guide', 'visitor-guide']
    assert [i['id'] for i in libraries.pending_for('teacher')] == ['staff-handbook']
    # 访客系统只给游客：在校身份看不到它；游客的两个库都已接入检索，没有待补库
    assert 'visitor-guide' not in [i['id'] for i in libraries.for_identity('student')]
    assert 'visitor-guide' not in [i['id'] for i in libraries.for_identity('teacher')]
    assert libraries.pending_for('guest') == []


def test_chunk_owner():
    """知识块要能反查出所属知识库，否则按身份过滤无从谈起。"""
    chunks = load()
    # 国家教育法规、学生手册与访客系统共用 handbook_chunks.jsonl，按 doc_index 划分：
    # 前三份是国家法规，4-28 是学生手册，第 29 份是访客系统使用说明
    assert libraries.kb_of_chunk(chunks[0].id) == 'public-guide'
    assert libraries.kb_of_chunk(LAW) == 'public-guide'
    assert libraries.kb_of_chunk(DORM) == 'student-handbook'
    # 培养方案是独立的语料文件，整份都归 computer-major-plans
    assert libraries.kb_of_chunk(PLAN) == 'computer-major-plans'
    assert libraries.kb_of_chunk('hb-not-exist') is None
    assert libraries.kb_of_chunk('vs-001') == 'visitor-guide'
    owner = libraries.chunk_owner_map()
    assert len(owner) == len(chunks), '每个条文块都要归属到某个知识库'
    counts = {}
    for kb_id in owner.values():
        counts[kb_id] = counts.get(kb_id, 0) + 1
    assert counts == {'public-guide': 119, 'student-handbook': 467, 'visitor-guide': 9,
                      'computer-major-plans': 433,
                      **{i['id']: counts[i['id']] for i in libraries.libraries()
                         if i.get('kind') == 'college-plan' and i['id'] != 'computer-major-plans'}}, counts
    # 每个学院库的块数必须等于它声明的语料文件行数（注册表与语料不同步是最难排查的故障）
    for item in libraries.libraries():
        if item.get('kind') != 'college-plan':
            continue
        path = os.path.join(KB_DIR, item['chunks_path'])
        with open(path, encoding='utf-8') as f:
            n = sum(1 for line in f if line.strip())
        assert counts.get(item['id']) == n, item['id']


def test_filter_hits():
    original = libraries._CHUNK_OWNER
    try:
        libraries._CHUNK_OWNER = {'a': 'staff-handbook', 'b': 'student-handbook'}
        hits = [('a', 0.9), ('b', 0.8)]
        assert libraries.filter_hits(hits, ['student-handbook']) == [('b', 0.8)]
        # 注册表一个块都没登记时不静默清空结果——那会变成「什么都查不到」的隐形故障
        libraries._CHUNK_OWNER = {}
        assert libraries.filter_hits(hits, []) == hits
    finally:
        libraries._CHUNK_OWNER = original


# ---------------------------------------------------------------- 回答行为

def test_guest_only_reaches_public_law():
    """游客只能查国家教育法规：检索器把校内规章排在最前，也不能出现在游客的回答里。"""
    resp = ask('对处分不服怎么申诉', 'guest', FakeRetriever(load(), ids=[DORM, LAW]))
    assert resp['kb_gap'] is False
    assert [kb['id'] for kb in resp['knowledge_bases']] == ['public-guide', 'visitor-guide']
    assert [c['chunk_id'] for c in resp['citations']] == [LAW]
    assert resp['citations'][0]['kb']['name'] == '国家教育法规'
    assert DORM not in json.dumps(resp, ensure_ascii=False)
    assert resp['kb_pending'] == []              # 游客的两个库都已接入检索，没有待补库


def test_guest_is_refused_when_only_restricted_chunks_match():
    """命中的全是校内规章时，游客得到的是拒答，而且话术里不提学生手册（不透露受限内容是否存在）。"""
    resp = ask('宿舍几点熄灯', 'guest', FakeRetriever(load(), ids=[DORM]))
    assert resp['behavior'] == 'refuse_noanswer'
    assert resp['citations'] == []
    assert '学生手册' not in resp['answer']
    assert resp['kb_pending'] == []              # 游客的两个库都已接入检索，没有待补库
    assert '计算机学院培养方案' not in resp['answer']
    assert not any(term in resp['answer'] for term in ('待补', '尚未接入', '索引'))


def test_student_answer_carries_library():
    resp = ask('宿舍几点熄灯', 'student', FakeRetriever(load(), ids=[DORM, LAW]))
    assert resp['behavior'] in ('answer', 'answer_with_caveat')
    # 学生同时检索国家教育法规、学生手册与各学院培养方案；每条引用各自标明出自哪个库
    assert [kb['id'] for kb in resp['knowledge_bases']] == \
        ['public-guide', 'student-handbook'] + \
        [i['id'] for i in libraries.libraries() if i.get('kind') == 'college-plan']
    assert [c['kb']['id'] for c in resp['citations']] == ['student-handbook', 'public-guide']
    assert resp['citations'], '正常作答必须带引用'
    citation = resp['citations'][0]
    assert citation['kb']['id'] == 'student-handbook'
    assert citation['kb']['name'] == '学生手册'
    assert citation['kb']['version'] == 'hb-2017-v1'
    # 引用要能定位到具体文件、条号与页码，不能只给一个知识库名字
    assert citation['doc']
    assert citation['source']
    assert citation['page_start'] >= 1


def test_teacher_pending_library_stays_in_diagnostics():
    """正常回答、拒答和无资料分支都保留诊断字段，不向用户展示维护状态。"""
    chunks = load()
    for score, behavior in [(3.0, 'answer'), (-5.0, 'refuse_noanswer')]:
        resp = ask('宿舍几点熄灯', 'teacher', FakeRetriever(chunks, ids=[DORM], score=score))
        assert resp['behavior'] == behavior
        assert resp['kb_pending'] == ['教职工手册']
        assert [kb['id'] for kb in resp['knowledge_bases']] == \
            ['public-guide', 'student-handbook'] + \
            [i['id'] for i in libraries.libraries() if i.get('kind') == 'college-plan']
        assert '教职工手册' not in resp['answer']
        assert not any(term in resp['answer'] for term in ('待补', '尚未接入', '索引'))
        assert [c['chunk_id'] for c in resp['citations']] == ([DORM] if behavior == 'answer' else [])

    original = libraries.searchable_for
    try:
        libraries.searchable_for = lambda identity: []
        resp = ask('宿舍几点熄灯', 'teacher', FakeRetriever(chunks, ids=[DORM]))
        assert resp['behavior'] == 'refuse_noanswer' and resp['kb_gap'] is True
        assert resp['kb_pending'] == ['教职工手册']
        assert resp['knowledge_bases'] == [] and resp['citations'] == []
        assert resp['answer'] == resp['kb_gap_reason']
        assert '资料不足' in resp['answer'] and '学校官网' in resp['answer']
        assert not any(term in resp['answer'] for term in ('待补', '接入', '索引', '本机', '教职工手册'))
    finally:
        libraries.searchable_for = original


def test_major_plan_goes_to_in_school_identities_only():
    """计算机学院培养方案面向在校身份：学生能引用它，游客拿不到（也不透露它存在）。"""
    resp = ask('数据结构是几学分', 'student', FakeRetriever(load(), ids=[PLAN]))
    assert [c['chunk_id'] for c in resp['citations']] == [PLAN]
    assert resp['citations'][0]['kb']['id'] == 'computer-major-plans'
    assert resp['citations'][0]['kb']['name'] == '计算机学院培养方案'
    assert resp['citations'][0]['source']

    guest = ask('数据结构是几学分', 'guest', FakeRetriever(load(), ids=[PLAN]))
    assert guest['behavior'] == 'refuse_noanswer'
    assert guest['citations'] == []
    assert '培养方案' not in guest['answer']


def test_scope_filter_runs_before_topk():
    """范围外的块不能占名额：前两块属于教职工手册时，学生应该命中第三块（学生手册）。"""
    chunks = load()[:4]
    retriever = FakeRetriever(chunks, ids=[chunks[0].id, chunks[1].id, chunks[2].id])
    original = libraries._CHUNK_OWNER
    try:
        libraries._CHUNK_OWNER = {chunks[0].id: 'staff-handbook',
                                  chunks[1].id: 'staff-handbook',
                                  chunks[2].id: 'student-handbook'}
        resp = ask('任意问题', 'student', retriever)
        assert resp['citations'][0]['chunk_id'] == chunks[2].id
        assert [c['kb']['id'] for c in resp['citations']] == ['student-handbook']
    finally:
        libraries._CHUNK_OWNER = original


def test_refuse_names_the_searched_library():
    """拒答话术要点名实际检索过的知识库，不能笼统说「知识库」。"""
    resp = ask('宿舍几点熄灯', 'student', FakeRetriever(load(), score=-5.0))
    assert resp['behavior'] == 'refuse_noanswer'
    assert '学生手册' in resp['answer']


def main():
    tests = [(name, obj) for name, obj in sorted(globals().items()) if name.startswith('test_') and callable(obj)]
    for name, fn in tests:
        fn()
        print('PASS %s' % name)
    print('全部知识库路由测试通过（%d 项，无需加载模型）' % len(tests))


if __name__ == '__main__':
    main()
