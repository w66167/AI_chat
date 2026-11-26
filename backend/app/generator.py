# -*- coding: utf-8 -*-
"""可选生成层：把检索到的原文改写成自然语言回答。

生成层只消费检索结果，不能绕过知识库补充事实。模型不可用、未配置 API Key、
超时或返回空内容时，answer.py 会继续使用「条文原文 + 出处」模板降级。
"""
import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

MAX_RESPONSE_BYTES = 1024 * 1024

SYSTEM_PROMPT = """你是杭州电子科技大学校园制度问答助手。请严格依据用户提供的《学生手册》检索资料，用简洁、自然、礼貌的中文回答。

必须遵守：
1. 只能使用检索资料中明确写出的事实，不得补充资料外的事实、政策、电话、网址、金额、比例或期限。
2. 资料不足时，直接说明现有资料无法确认，不要猜测，也不要套用常识。
3. 涉及金额、比例、时效或版本冲突时，提醒用户以学校现行文件为准。
4. 不要代办理、不承诺处理结果、不查询个人数据；遇到这类诉求只说明服务边界。
5. 不要输出“出处：”字段，系统会单独展示检索来源。不要声称已联系学校或老师。
6. 回答控制在 400 字以内，避免重复资料原文。"""


def _settings(cfg=None):
    if cfg is None:
        from . import deps
        cfg = deps.get_config()
    try:
        value = cfg.get('generator', {})
    except AttributeError:
        value = {}
    return value if isinstance(value, dict) else {}


def status(cfg=None):
    """返回不含密钥的健康状态，供 /v1/health 展示。"""
    settings = _settings(cfg)
    key_env = str(settings.get('api_key_env') or '').strip()
    return {
        'enabled': bool(settings.get('enabled', False)),
        'provider': settings.get('provider', 'openai_compatible'),
        'model': settings.get('model', ''),
        'api_key_env': key_env,
        'api_key_configured': not key_env or bool(os.environ.get(key_env)),
    }


def _source_text(chunks, max_chars):
    blocks = []
    used = 0
    for index, chunk in enumerate(chunks or [], 1):
        source = chunk.source or chunk.doc or chunk.id
        block = '[资料%d]\n来源：%s\n原文：%s' % (index, source, chunk.text.strip())
        if used + len(block) > max_chars and blocks:
            break
        blocks.append(block)
        used += len(block)
    return '\n\n'.join(blocks)


def _user_prompt(question, chunks, max_chars):
    sources = _source_text(chunks, max_chars)
    return ('用户问题：%s\n\n'
            '检索资料如下。资料可能不完整，回答时不要超出资料范围：\n\n%s'
            % (question, sources))


def _http_post(payload, settings, opener):
    base_url = str(settings.get('base_url') or '').rstrip('/')
    if not base_url:
        raise ValueError('generator.base_url 未配置')
    url = base_url + '/chat/completions'
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    headers = {'Content-Type': 'application/json'}
    key_env = str(settings.get('api_key_env') or '').strip()
    if key_env:
        api_key = os.environ.get(key_env)
        if not api_key:
            raise ValueError('环境变量 %s 未配置' % key_env)
        headers['Authorization'] = 'Bearer %s' % api_key
    request = Request(url, data=body, headers=headers, method='POST')
    timeout = float(settings.get('timeout_seconds', 30))
    response = opener(request, timeout=timeout)
    try:
        raw = response.read(MAX_RESPONSE_BYTES)
    finally:
        close = getattr(response, 'close', None)
        if close:
            close()
    return json.loads(raw.decode('utf-8'))


def generate(question, chunks, cfg=None, opener=None):
    """返回 (自然语言回答, 错误说明)；失败时回答为 None。"""
    settings = _settings(cfg)
    if not settings.get('enabled', False):
        return None, '生成层未启用'
    if not question or not chunks:
        return None, '缺少问题或检索资料'

    max_chars = int(settings.get('max_context_chars', 12000))
    payload = {
        'model': settings.get('model', 'deepseek-chat'),
        'messages': [
            {'role': 'system', 'content': SYSTEM_PROMPT},
            {'role': 'user', 'content': _user_prompt(question, chunks, max_chars)},
        ],
        'temperature': float(settings.get('temperature', 0.2)),
        'max_tokens': int(settings.get('max_tokens', 600)),
        'stream': False,
    }

    try:
        data = _http_post(payload, settings, opener or urlopen)
    except HTTPError as exc:
        return None, '生成接口返回 HTTP %s' % exc.code
    except (URLError, TimeoutError, OSError) as exc:
        return None, '生成接口不可用：%s' % str(exc)[:120]
    except (ValueError, TypeError) as exc:
        return None, str(exc)[:160]
    except Exception as exc:  # JSON 解码等标准库异常统一降级，不影响问答主链路
        return None, '生成层异常：%s' % str(exc)[:120]

    try:
        content = data['choices'][0]['message']['content']
    except (KeyError, IndexError, TypeError):
        return None, '生成接口响应缺少 choices[0].message.content'
    if not isinstance(content, str) or not content.strip():
        return None, '模型返回空内容'
    answer = content.strip()
    if len(answer) > 4000:
        return None, '模型回答超过 4000 字'
    return answer, ''
