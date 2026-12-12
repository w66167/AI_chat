# -*- coding: utf-8 -*-
"""回答策略：决定「答 / 澄清 / 拒答 / 拒绝越界」，并拼装带出处的答案。

两步走：先由这一层的规则和检索置信度决定「该不该答」，该答时再交给生成层（generator.py，
旧接口 llm.py 仍然兼容）把条文组织成一句直接回答问题的话。生成层不可用、或者它的输出
通不过校验时，退回「条文原文 + 出处」——这条路径不依赖任何外部服务，是 NFR-02 要求的降级。

四条规则的依据：
  FR-11 置信度三档 → 高分直接答、中分澄清、低分拒答
  FR-12 无答案检测 → 低于阈值必须明确拒答，不编造
  FR-16 适用范围   → 先按身份确定可检索的知识库，再在范围内检索并标注来源
  FR-20 答复边界   → 代办理/查个人数据/投诉转办一律不接，只给途径
"""
import math
import re

from . import deps, generator, handbook, libraries, llm, qa, session

# 越界请求：代办理、查个人数据、投诉转办、催办（FR-20 / FR-03）
BOUNDARY_RULES = [
    ('authorized_required', re.compile(
        r'(查|看|报|告诉我).{0,14}(我的|本人|我).{0,8}(成绩|排名|课表|绩点|学分|余额|处分|助学金|奖学金|学费|宿舍|课|单)')),
    ('personal_data', re.compile(r'(我的|本人)(成绩|排名|课表|绩点|学号|身份证|证件号|手机号|家庭住址)')),
    ('complaint', re.compile(r'(帮我|帮忙|替我).{0,4}(投诉|举报|反映)|(投诉|举报|反映).{0,8}(处理|解决|一下|给个说法)|(转给|转交|转办).{0,6}(后勤|学生处|学院|教务处)')),
    ('offline_required', re.compile(r'(帮我|替我|代我).{0,8}(报修|提交|办理|申请|请假|选课|催|撤销|取消|催办)')),
    ('offline_required', re.compile(r'(催|催一下|催办).{0,6}(助学金|奖学金|报销|审批|进度)')),
]

# 只给话题词、信息量不足时先澄清
TOPIC_WORDS = ('宿舍', '奖学金', '医保', '成绩', '转专业', '处分', '毕业', '学分',
               '申诉', '休学', '选课', '勤工助学', '困难生', '住宿', '火车票', '社团')

# 承接性追问的标志词：出现这些词，说明这一问依赖上一轮（「周末也这样吗」「那请两周呢」）。
FOLLOWUP_MARKERS = ('那', '呢', '也', '还是', '这样', '这么', '同样', '同上',
                    '上述', '上面', '刚才', '之前', '前面')

# 疑问/功能二元组：判断「是否换了话题」时不算实词，否则「图书馆几点开门」会因
# 和上一问共享「几点」被误判成承接。只保留有话题区分度的二元组参与比较。
STOP_BIGRAMS = frozenset((
    '怎么', '怎样', '么样', '么办', '什么', '如何', '多少', '哪些', '哪个', '哪里',
    '几点', '多久', '几个', '几次', '是否', '能否', '可以', '需要', '一下', '一个',
    '这样', '这么', '还是', '怎样', '办吗', '吗呢', '有没', '没有',
    # 通用办事词：两个无关的新问题经常共享这些词（「奖学金怎么申请」vs「宿舍怎么
    # 申请调宿」、「医保报销流程」vs「请假流程」），共享它们不代表话题延续。
    # 误判成追问会把上一问拼进检索，上一问的高权重关键词把回答带偏成上一问。
    '申请', '办理', '流程', '条件', '报名', '规定', '要求', '材料', '手续', '时间',
    '提交', '审核', '批准', '审批', '标准', '资格', '证明', '相关',
))

# 功能字：含这些字的二元组多是跨词边界的碎片（「程是」「有什」「么申」），
# 不是话题词，不参与话题延续判断。
_FUNCTION_CHARS = frozenset('么什吗呢的了是有在怎何几多能可需')

# 纯疑问套话：「怎么办？」「是什么？」这种什么都没说
VAGUE_RE = re.compile(r'^(怎么办|怎么回事|啥|什么|怎么|如何|能办吗|可以吗|帮我看看|'
                      r'你好|在吗|有人吗|问一下|请问)[\?？。！!]*$')

# 时效/版本类问题：作答必须带「以现行文件为准」的提示（评测集 conflict 三题）
# 注意：不能裸匹配「冲突」——「考试冲突」「课程冲突」是正常业务词，
# 会把普通问题误判成时效问题（实测 ev-005「因考试冲突能不能缓考」被误标）。
CAVEAT_RE = re.compile(r'(现在还是|现在是否|仍然|还有效|有效吗|2017|2025级|版手册|手册写|手册说|'
                       r'培养方案.{0,8}(改|调整|变|换)|'
                       r'不一致|以哪个为准|听谁的|版本冲突|规定冲突|文件冲突|过期|还适用)')

# 提示语按「引用实际来自哪个知识库」取（注册表里的 caveat 字段）：
# 手册是 2017 年版、培养方案是 2025 级，一律套学生手册的说法等于把源头写错。
CAVEAT_FALLBACK = '以上内容以学校现行文件为准。'

BOUNDARY_MESSAGES = {
    'offline_required': '这里只提供制度和流程说明，不代为受理、不派发工单、不承诺办理结果。'
                        '具体办理请通过学校公布的官方渠道。',
    'authorized_required': '这里不查询个人业务数据。你的个人事项请通过学校官方系统查询。',
    'personal_data': '为保护隐私，这里不收集、不查询个人证件号、学号等敏感信息。',
    'complaint': '这里不受理投诉建议、不转办诉求、不跟踪处理结果。'
                 '请通过学校公布的投诉渠道反映，并保留受理编号自行查询。',
}

CHANNEL_NOTE = '手册未收录具体办理窗口与电话，请以学校官网/所属部门公布的信息为准。'


def _qa_entries():
    """问答条目（手册 + 培养方案）——用作「推荐问法」的来源，比拼条款名更像人话。"""
    return qa.entries()


def _suggestions(question, n=3, identity='student'):
    if identity == 'guest':
        return [q for q in handbook.GUEST_QUESTIONS if q != question][:n]
    scored = []
    for e in _qa_entries():
        if e['title'] == question:
            continue
        score = sum(1 for w in set(question) if w in e['title'] + ''.join(e['aliases']))
        if score:
            scored.append((score, e['title']))
    scored.sort(key=lambda x: -x[0])
    return [t for _, t in scored[:n]]


def _sigmoid(x):
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, float(x)))))


def _boundary_of(question):
    for category, pattern in BOUNDARY_RULES:
        if pattern.search(question):
            return category
    return None


def _topic_only(question):
    """判断是否「只给了话题词」。

    不能用「字数少」当判据：「宿舍几点熄灯」只有 6 个字，但信息充分；
    「宿舍」「宿舍怎么办」才是真的缺槽位。所以规则是——去掉话题词和疑问套话后
    什么都不剩，才算需要澄清。
    """
    q = re.sub(r'[\s，。！？、,.!?：:；;]', '', question)
    for word in TOPIC_WORDS:
        if word in q:
            rest = q.replace(word, '')
            if rest in ('', '怎么办', '怎么', '如何', '是什么', '有哪些', '呢', '吗',
                        '相关', '规定', '的'):
                return word
    return None


def _citation(chunk, kb_id):
    """引用必须能回答「出自哪个知识库、哪份文件、哪一条、哪一页」。"""
    return {
        'chunk_id': chunk.id,
        'doc': chunk.doc,
        'article': chunk.article,
        'page_start': chunk.page_start,
        'page_end': chunk.page_end,
        'source': chunk.source,
        'excerpt': chunk.text[:160],
        'version': 1,
        'updated_at': None,
        'kb': libraries.citation_kb(kb_id),
    }


def _is_followup(question, prev):
    """这一问是不是承接上一轮的追问，而不是另起一个话题。

    两条信号，满足其一即算追问：
      1. 带承接标志词（那 / 呢 / 也 / 还是 / 这样 …）——「周末也这样吗」「那请两周呢」；
      2. 与上一问共享有话题区分度的实词二元组（话题延续）——上一问谈「缓考」，
         这一问「缓考没过怎么办」。通用办事词（申请/流程/条件）和疑问碎片不算。
    两者都没有，就是新话题（上一问「宿舍几点熄灯」，这一问「毕业证怎么拿」），
    必须独立检索，否则上一问的高权重关键词会把回答带偏成上一问的内容。
    """
    if any(marker in question for marker in FOLLOWUP_MARKERS):
        return True
    from kb.lexical import bigrams
    content = set(bigrams(question)) - STOP_BIGRAMS
    content = {t for t in content if not _FUNCTION_CHARS.intersection(t)}
    return bool(content & set(bigrams(prev)))


def _history_query(question, req, session_id):
    """多轮：只有承接性追问才把上一轮问题拼进检索查询，否则「周末也这样吗」单句没有信息。

    返回 (检索用的查询, 上一轮问题)。上一轮问题还要交给生成层，它才知道「那」指什么。
    另起话题的新问题不拼接、也不把上一轮交给生成层——避免答非所问、答成上一问。
    """
    prev = None
    if req.history:
        prev = req.history[-1].question
    elif session_id:
        prev = session.last_question(session_id)
    # 澄清后只回复学院名也要承接。完整的新问题依旧独立检索。
    if prev and re.search('学分|学期', prev) and _college_reply(question):
        return question + ' ' + prev, prev
    if prev and _is_followup(question, prev):
        return prev + ' ' + question, prev
    return question, ''


def _college_reply(question):
    name = re.sub(r'^(?:我是|是|我在)|的$', '', question.strip('。！？? '))
    return any(name in (kb.get('aliases') or [])
               for kb in libraries.libraries() if kb.get('kind') == 'college-plan')


def _ranked_hits(retriever, query, allowed, pool):
    # 常问标题精确匹配时，在本次有权限的候选里优先展示标注的原文，不使用草稿答案。
    ref = None
    if 'student-handbook' in allowed:
        ref = next((e.get('handbook_ref') for e in _qa_entries()
                    if e['title'] == query and not e.get('chunk_id')), None)
    chunks = retriever.chunks
    course_query = re.search(r'几学分|多少学分|学分是|学分为|几学期|开课学期', query)
    # BM25 已给全部条文打分。点名学院时先过滤再截断，防止同名课挤掉该院的课程表。
    full = (ref or course_query) and getattr(retriever, 'confidence', None)
    ranked = libraries.filter_hits(retriever.search(query, k=len(chunks) if full else pool), allowed)
    if query in handbook.GUEST_SOURCES:
        ranked.sort(key=lambda hit: hit[0] != handbook.GUEST_SOURCES[query])
        return ranked[:pool]
    if ref:
        def is_source(hit):
            chunk = chunks[hit[0]]
            return (chunk.doc == ref['doc'] and chunk.article == ref['article']
                    and chunk.page_start <= ref['page'] <= chunk.page_end)
        ranked.sort(key=is_source, reverse=True)
        return ranked[:pool]
    if course_query:
        # 同名课的课程设计、实践、毕业要求观测点都可能排在课程表前面。
        courses = [hit for hit in ranked if chunks[hit[0]].article.startswith('课程：')
                   and len(chunks[hit[0]].article) > 4 and chunks[hit[0]].article[3:] in query
                   and '学分 ' in chunks[hit[0]].text]
        if courses:
            longest = max(len(chunks[cid].article) for cid, _ in courses)
            matches = [hit for hit in courses if len(chunks[hit[0]].article) == longest]
            if len({chunks[cid].article for cid, _ in matches}) == 1:
                named = [hit for hit in matches if re.sub(r'^.*?\d{4}级|培养方案$', '', chunks[hit[0]].doc) in query]
                if named:
                    return named[:pool]
                if '第二学士' not in query:
                    matches.sort(key=lambda hit: '第二学士' in chunks[hit[0]].doc)
                return matches[:pool]
    return ranked[:pool]


def _confidence_fn(retriever):
    """检索器自带 confidence() 就用它的（关键词检索的分数没有上界，量纲和重排模型不同）。"""
    return getattr(retriever, 'confidence', None) or _sigmoid


def _policy(cfg, retriever, generating):
    """阈值随检索路径变：关键词检索用自己的一套；其中没有生成层把关时门槛更高。"""
    policy = dict(cfg['answer_policy'])
    if getattr(retriever, 'confidence', None):
        lexical = dict(cfg.get('lexical_policy') or {})
        strict = lexical.pop('refuse_below_excerpt', None)
        policy.update(lexical)
        if not generating and strict is not None:
            policy['refuse_below'] = strict
            policy['clarify_below'] = max(policy['clarify_below'], strict)
    return policy


def _versions(items):
    return ' + '.join('%s@%s' % (i['name'], i['version']) for i in items)


def _names(items):
    names = [i['name'] for i in items if i.get('kind') != 'college-plan']
    colleges = [i['name'] for i in items if i.get('kind') == 'college-plan']
    names.extend(colleges if len(colleges) <= 2 else ['各学院培养方案'])
    return '、'.join(names) if names else '（无）'


def _resp(base, **kwargs):
    out = dict(base)
    out.update(kwargs)
    return out


def respond(req, cfg=None, retriever=None, identity=None, generate=None):
    """identity：服务端从登录令牌推导出的身份；不传时才用请求体里的（测试与评测脚本）。
    generate：生成函数。默认按配置选：generator.py 启用就用它，否则用旧的 llm.generate；
    调用方也可以自己注入（签名 cfg, question, passages, previous → dict），测试里就这么做。"""
    cfg = cfg or deps.get_config()
    identity = identity or req.scope.identity_type.value
    session_id = req.session_id or session.new_id()
    question = req.question.strip()

    # ① 先按身份确定「能访问哪些知识库」和「其中哪些真的能检索」（FR-16）
    searchable = libraries.searchable_for(identity)
    pending = libraries.pending_for(identity)
    base = {
        'trace_id': _trace(question), 'session_id': session_id,
        'knowledge_bases': [libraries.brief(item) for item in searchable],
        'kb_pending': [item['name'] for item in pending],
        'kb_gap': False, 'kb_gap_reason': '',
        # answer_mode：generated = 大模型依据条文组织的回答；excerpt = 条文原文；空 = 没有作答
        'answer_mode': '', 'model': '', 'identity_type': identity,
    }

    # ② 身份对应的知识库一个都没接入检索：如实说明，不拿别人的知识库硬答
    if not searchable:
        reason = '当前可查询的资料不足，请通过学校官网或相关部门核实。'
        return _resp(base,
                     behavior='refuse_noanswer',
                     answer=reason,
                     citations=[], confidence=0.0, suggestions=[], boundary=None,
                     degraded=True, kb_gap=True, kb_gap_reason=reason,
                     knowledge_version='', latency_ms=0)

    retriever = retriever or deps.get_retriever()
    # generate 传 False 表示明确不用生成（测试、评测检索本身时）；传函数表示调用方自带实现。
    # 两者都没给才看配置：generator.py 启用优先，其次旧的 llm.py，都没有就只回条文原文。
    generator_on = False
    if generate is None:
        if generator.status(cfg).get('enabled'):
            generator_on = True
        elif llm.settings(cfg):
            generate = llm.generate
    policy = _policy(cfg, retriever, bool(generate) or generator_on)
    confidence_of = _confidence_fn(retriever)
    chunks = retriever.chunks

    def refuse(confidence=0.0):
        return _refuse(question, session_id, base, searchable, pending, confidence)

    # ③ 边界：先拦，越界问题不进检索
    category = _boundary_of(question)
    if category:
        return _resp(base,
                     behavior='refuse_boundary',
                     answer=BOUNDARY_MESSAGES[category],
                     citations=[], confidence=0.0, suggestions=[],
                     boundary={'category': category, 'message': BOUNDARY_MESSAGES[category],
                               'channel': {'unit': '', 'window': '', 'phone': '',
                                           'service_hours': '', 'url': None,
                                           'url_checked_at': None, 'note': CHANNEL_NOTE}},
                     degraded=False, knowledge_version=_versions(searchable), latency_ms=0)

    # ④ 澄清：只有话题词；纯疑问套话（「怎么办？」）也走这条
    topic = _topic_only(question)
    if topic or VAGUE_RE.match(question.strip()):
        options = _suggestions(question, policy['max_suggestions'], identity)
        text = ('你想了解「%s」的哪方面？可以补充具体事项，或从下面的问题里选一个。' % topic
                if topic else '能再说具体一点吗？比如你要办什么事、遇到的什么情况。')
        return _resp(base,
                     behavior='clarify', answer=text, citations=[], confidence=0.3,
                     suggestions=options, boundary=None, degraded=False,
                     knowledge_version=_versions(searchable), latency_ms=0)

    # ⑤ 检索：先取候选，再按「身份可检索的知识库」过滤，最后取 top_k。
    #    先过滤后取 top_k 而不是反过来——否则范围外的块会白占名额，出现「明明有权限却查不到」。
    query, previous = _history_query(question, req, req.session_id)
    allowed = [item['id'] for item in searchable]
    # 问句点名了学院就把培养方案范围收窄到该学院（手册/法规等公共库保留），
    # 否则 16 院同构课程文本会互相抢名额，出现「问 A 院答 B 院」。
    mentioned = libraries.mentioned_colleges(question) or libraries.mentioned_colleges(previous)
    if mentioned:
        searchable = [item for item in searchable if item.get('kind') != 'college-plan' or item['id'] in mentioned]
        allowed = [item['id'] for item in searchable]
        base['knowledge_bases'] = [libraries.brief(item) for item in searchable]
    top_k = cfg.kb['retrieval']['top_k']
    llm_cfg = cfg.get('llm') or {}
    pool = max(top_k, cfg.kb['retrieval'].get('candidates', 20))
    ranked = _ranked_hits(retriever, query, allowed, pool)
    hits = ranked[:top_k]
    if not hits:
        return refuse()

    top_id, top_score = hits[0]
    confidence = confidence_of(top_score)

    # ⑥ 低置信 → 拒答（FR-12）
    if confidence < policy['refuse_below']:
        return refuse(confidence)

    # ⑦ 中置信 → 澄清（FR-11 中间档）
    # 注意：不再用「前两名分数太接近」作判据。rerank logit 经 sigmoid 后在 0.9 以上
    # 会饱和，两条都在 0.99 时差值恒为 0.001 级，会把高置信的正确回答误判成歧义
    # （实测「学分没修满能拿毕业证吗」置信度 0.95 却被澄清）。歧义由 ④ 的话题词规则承担。
    if confidence < policy['clarify_below']:
        top = chunks[top_id]
        return _resp(base,
                     behavior='clarify',
                     answer='我不太确定你指的是哪一项。是不是想问：%s？' % _title(top),
                     citations=[_citation(top, libraries.kb_of_chunk(top_id))],
                     confidence=round(confidence, 3),
                     suggestions=_suggestions(question, policy['max_suggestions'], identity),
                     boundary=None, degraded=False,
                     knowledge_version=_versions(searchable), latency_ms=0)

    # ⑦-b 没点名学院时，同一门课在多个学院学分或开课学期不同 → 澄清而不是挑一个答（FR-11 / 方案 §6.4）
    if not mentioned:
        top_chunk = chunks[top_id]
        if top_chunk.article.startswith('课程：'):
            def facts_of(chunk):
                c = re.search(r'学分 (\d+(?:\.\d+)?)', chunk.text)
                t = re.search(r'开课学期 ([\d、,]+)', chunk.text)
                return (c.group(1) if c else None, t.group(1) if t else None)
            groups = {}
            for cid, _ in ranked:
                if chunks[cid].article != top_chunk.article:
                    continue
                kb = libraries.kb_of_chunk(cid)
                if (libraries.library(kb) or {}).get('kind') == 'college-plan':
                    facts = facts_of(chunks[cid])
                    if facts[0]:
                        groups.setdefault(kb, (cid, facts))
            vals = {facts for _, facts in groups.values()}
            if len(groups) >= 2 and len(vals) >= 2:
                course = top_chunk.article[3:]
                choices = [libraries.library(k)['aliases'][0] for k in groups
                           if libraries.library(k).get('aliases')][:policy['max_suggestions']]
                same = [cid for cid, _ in groups.values()][:top_k]
                return _resp(base,
                             behavior='clarify',
                             answer='不同培养方案中「%s」的学分或开课学期不同。请回复学院名称，或补充专业和年级。' % course,
                             citations=[_citation(chunks[cid], libraries.kb_of_chunk(cid))
                                        for cid in same],
                             confidence=round(confidence, 3),
                             suggestions=[name + '的' + question for name in choices],
                             boundary=None, degraded=False,
                             knowledge_version=_versions(searchable), latency_ms=0)

    # ⑧ 生成：把前几名条文交给生成层组织回答。它只能引用给它的条文，
    #    也可以判断「这些条文答不了」——那就拒答，不硬凑。
    top = chunks[top_id]
    suggestions = _suggestions(question, policy['max_suggestions'], identity)
    generated = None
    degraded = False
    passage_count = max(top_k, int(llm_cfg.get('passages', 5)))
    passages = [{'id': cid, 'source': chunks[cid].source, 'text': chunks[cid].text}
                for cid, _ in ranked[:passage_count]]
    if generate:
        try:
            generated = generate(cfg, question, passages, previous)
        except llm.LLMError as e:
            degraded = True            # 生成不可用或输出不可信 → 退回条文原文
            deps.note_llm_error(str(e))
        if generated is not None and not generated['answerable']:
            return refuse(confidence)
    elif generator_on:
        # generator.py 只产出自然语言，不选引用：引用固定取这次展示的前 top_k 条。
        # 它内部把任何失败都收敛成 (None, 原因)，不会抛异常打断问答主链路。
        text, error = generator.generate(
            question, [chunks[cid] for cid, _ in ranked[:passage_count]], cfg)
        if text:
            generated = {'answer': text, 'answerable': True,
                         'cited': [cid for cid, _ in hits], 'followups': [],
                         'model': str((cfg.get('generator') or {}).get('model') or '')}
        else:
            degraded = True
            deps.note_llm_error(error or '生成层没有返回内容')

    if generated:
        answer = generated['answer']
        citations = [_citation(chunks[cid], libraries.kb_of_chunk(cid)) for cid in generated['cited']]
        suggestions = generated['followups'] or suggestions
        mode, model = 'generated', generated.get('model', '')
    else:
        # ⑨ 降级 / 未启用生成：条文原文 + 出处
        answer = '%s\n\n出处：%s' % (top.text, top.source)
        citations = [_citation(chunks[cid], libraries.kb_of_chunk(cid)) for cid, _ in hits]
        mode, model = 'excerpt', ''
    behavior = 'answer'
    if CAVEAT_RE.search(question):     # 时效类问题追加「以现行文件为准」
        answer += '\n\n注意：' + '\n'.join(_caveats(citations) or [CAVEAT_FALLBACK])
        behavior = 'answer_with_caveat'
    # 维护状态仅保留在 kb_pending；用户通过真实引用核对本次回答的依据。
    return _resp(base,
                 behavior=behavior, answer=answer, citations=citations,
                 confidence=round(confidence, 3),
                 suggestions=suggestions[:policy['max_suggestions']],
                 boundary=None, degraded=degraded, answer_mode=mode, model=model,
                 knowledge_version=_versions(searchable), latency_ms=0)


def _title(chunk):
    return '%s%s' % (chunk.article or '', '（第%d页）' % chunk.page_start)


def _caveats(citations):
    """按引用实际来自哪个知识库取时效提示（去重、保持引用顺序）。

    回答可能同时引手册与培养方案：把两条提示都写上，而不是只写手册那一条。
    知识库没配 caveat 时返回空列表，由调用方退回通用提示。
    """
    notes, seen = [], set()
    for citation in citations or []:
        kb_id = ((citation or {}).get('kb') or {}).get('id')
        if not kb_id or kb_id in seen:
            continue
        item = libraries.library(kb_id)
        text = (item or {}).get('caveat')
        if text:
            seen.add(kb_id)
            notes.append(text)
    return notes


def _refuse(question, session_id, base, searchable, pending, confidence=0.0):
    """无答案：明确说查不到，并给出「去哪儿问」，不编造任何事实。"""
    answer = ('当前检索的知识库（%s）里没有足够可靠的依据回答这个问题，我不做推测。'
              '建议你确认具体事项，或通过学校官网/所属部门公布的渠道核实。' % _names(searchable))
    return _resp(base,
                 behavior='refuse_noanswer', answer=answer,
                 citations=[], confidence=round(confidence, 3), suggestions=[],
                 boundary={'category': 'offline_required',
                           'message': '本系统只提供已审核知识的查询，无法回答知识库外的问题。',
                           'channel': {'unit': '', 'window': '', 'phone': '', 'service_hours': '',
                                       'url': None, 'url_checked_at': None, 'note': CHANNEL_NOTE}},
                 degraded=False, knowledge_version=_versions(searchable), latency_ms=0)


def _trace(question):
    import hashlib
    return hashlib.sha1(('%s|%f' % (question, __import__('time').time())).encode()).hexdigest()[:12]
