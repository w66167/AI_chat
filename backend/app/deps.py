# -*- coding: utf-8 -*-
"""依赖装配：检索器全局只建一次。

两条检索路径，接口相同（search / chunks）：
  vector   向量 + BM25 融合 + 重排。准（Top-3 89%），但要 torch、模型权重、建好的索引，占 3.5 GB 显存。
  lexical  正文 + 标题 + 常见问法的关键词检索。只用标准库，任何机器都能跑（Top-3 77%，Top-5 84%）。

backend = auto 时，HTTP 服务启动先用 lexical 接受请求，后台装配完 vector 再切换。
离线评测直接调用 get_retriever 时仍同步装配，以免把预热期间的结果计入评测。

懒加载的原因：模型加载要 12 秒，每个请求重建既慢又会把显存打爆。启动时另开线程预热。
"""
import threading

_lock = threading.Lock()
_state = {'retriever': None, 'cfg': None, 'chunks': None, 'ready': False, 'error': '',
          'mode': '', 'fallback_reason': ''}


def get_config():
    if _state['cfg'] is None:
        from .config import load
        _state['cfg'] = load()
    return _state['cfg']


def _build_vector(cfg):
    from kb.hybrid import build_retrievers

    try:
        return build_retrievers(cfg.kb, ['hybrid+rerank'], log=_log)['hybrid+rerank']
    except FileNotFoundError as e:
        if not str(e).startswith('索引不存在'):
            raise
        reason = str(e)
    except RuntimeError as e:
        if not str(e).startswith(('索引指纹不匹配', '索引单元数')):
            raise
        reason = str(e).splitlines()[0]

    from kb.retriever import build_index

    alias, _ = cfg.kb.model()
    _log('检测到向量索引缺失或已过期，正在自动重建：%s' % reason)
    build_index(cfg.kb, alias)
    return build_retrievers(cfg.kb, ['hybrid+rerank'], log=_log)['hybrid+rerank']


def _build_lexical(cfg):
    from kb.corpus import load_all_chunks
    from kb.lexical import FieldedBM25Retriever, faq_map

    from . import qa as qa_store

    chunks = load_all_chunks(cfg.kb)
    # 问答条目的标题与别名是「人会怎么问」，挂到各自对应的条文上等于一份同义词表。
    # 手册与培养方案的条目都要进来，否则新库只有正文命中、口语问法搜不到。
    entries = qa_store.entries()
    # config.json 里带下划线的是说明文字（_note），不能当构造参数传进去
    lexical = {k: v for k, v in (cfg.kb['retrieval'].get('lexical') or {}).items()
               if not k.startswith('_')}
    return FieldedBM25Retriever({c.id: c for c in chunks}, chunks, faq_map(entries, chunks),
                                exclude_articles=cfg.kb['corpus'].get('exclude_articles') or (),
                                **lexical)


def _activate(retriever, mode):
    _state.update(retriever=retriever, chunks=retriever.chunks, mode=mode,
                  ready=True, error='')
    if mode == 'vector':
        _state['fallback_reason'] = ''
    _log('检索器就绪（%s）' % mode)


def _try_vector(cfg):
    try:
        return _build_vector(cfg)
    except Exception as e:
        _state['fallback_reason'] = '%s: %s' % (type(e).__name__, str(e)[:160])
        _log('向量检索不可用（%s），使用关键词检索' % _state['fallback_reason'])
        return None


def get_retriever():
    """返回检索器；首次调用时装配。向量路径不可用时按配置退到关键词路径。"""
    if _state['retriever'] is None:
        with _lock:
            if _state['retriever'] is None:
                try:
                    cfg = get_config()
                    backend = (cfg.get('search') or {}).get('backend', 'auto')
                    if backend == 'vector':
                        _activate(_build_vector(cfg), 'vector')
                    elif backend == 'auto' and (vector := _try_vector(cfg)) is not None:
                        _activate(vector, 'vector')
                    else:
                        _activate(_build_lexical(cfg), 'lexical')
                except Exception as e:      # 记录失败原因，健康检查要能看见
                    _state['error'] = str(e)[:200]
                    raise
    return _state['retriever']


def get_chunks():
    get_retriever()
    return _state['chunks']


def is_ready():
    """模型是否已加载。健康检查用它判断，避免健康检查自己触发 12 秒加载。"""
    return _state['ready']


def status():
    return {'ready': _state['ready'], 'error': _state['error'],
            'chunks': len(_state['chunks']) if _state['chunks'] else 0,
            'mode': _state['mode'], 'fallback_reason': _state['fallback_reason']}


def warmup_async():
    """自动模式先发布轻量检索器。向量装配不持有锁，在途请求继续使用自己的检索器。"""
    cfg = get_config()
    auto = cfg['search']['backend'] == 'auto'
    if auto:
        with _lock:
            if _state['retriever'] is None:
                _activate(_build_lexical(cfg), 'lexical')
                _log('现在可以提问，正在后台加载向量模型…')

    def run():
        try:
            if not auto:
                get_retriever()
            elif _state['mode'] == 'lexical':
                vector = _try_vector(cfg)
                if vector is not None:
                    with _lock:
                        _activate(vector, 'vector')
        except Exception as e:
            _log('检索器装配失败：%s' % e)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


def _log(msg):
    print(msg, flush=True)


_llm = {'errors': 0, 'last_error': ''}


def note_llm_error(message):
    """记下最近一次生成失败的原因，健康检查里能看到（密钥错、超时、输出不合规）。"""
    _llm['errors'] += 1
    _llm['last_error'] = str(message)[:160]
    _log('生成降级：%s' % _llm['last_error'])


def llm_errors():
    return dict(_llm)
