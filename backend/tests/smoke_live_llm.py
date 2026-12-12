"""显式执行 python backend/tests/smoke_live_llm.py --live 才会调用 DeepSeek 并计费。"""
import argparse
import json
import os
import re
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import auth, deps, generator, history, llm, server  # noqa: E402


def check(base):
    headers = {'Content-Type': 'application/json'}

    def request(path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(base + '/v1/' + path, data=data, headers=headers)
        with urllib.request.urlopen(req, timeout=45) as response:
            return json.load(response)

    login = request('auth/login', {'device_id': 'campus-smoke-local'})
    headers['Authorization'] = 'Bearer ' + login['token']
    failures = []
    for role, question, expected, facts in [
        ('guest', '对学校的处分不服可以申诉吗？', 'hb-061', [r'(10|十)[日天]', '申诉']),
        ('guest', '访客怎么预约入校？', 'vs-001', ['访客预约', '杭电保卫|杭州电子科技大学']),
        ('student', '宿舍几点熄灯？', 'hb-510', ['22:50', '23:00']),
        ('student', '计算机科学与技术专业的数据结构几学分？第几学期上？', 'hb-1100',
         [r'(4(\.0)?学分|学分.{0,3}4)', r'([3三].{0,6}[4四]学期|学期.{0,5}[3三].{0,6}[4四])']),
    ]:
        request('me/identity', {'identity_type': role})
        start = time.perf_counter()
        result = request('ask', {'question': question})
        elapsed = time.perf_counter() - start
        ids = [item['chunk_id'] for item in result['citations']]
        text = re.sub(r'\s+', '', result['answer']).replace('：', ':')
        valid = (result['identity_type'] == role and result['answer_mode'] == 'generated'
                 and not result['degraded'] and expected in ids
                 and all(re.search(pattern, text) for pattern in facts))
        for cid in ids:
            article = request('handbook/article?' + urlencode({'id': cid}))
            if article['id'] != cid or not article['text'].strip():
                valid = False
        print('PASS' if valid else 'FAIL', role, question, result['model'], result['answer_mode'],
              result['behavior'], ','.join(ids), '%.2fs' % elapsed, flush=True)
        if not valid:
            failures.append(expected)
    boundary = request('ask', {'question': '帮我报修一下宿舍漏水'})
    if boundary['behavior'] != 'refuse_boundary' or boundary['citations']:
        failures.append('refuse_boundary')
    print('代办请求', boundary['behavior'], '降级统计', deps.llm_errors()['errors'])
    if failures:
        raise SystemExit('未通过 ' + ', '.join(failures))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', required=True, help='允许向 DeepSeek 提交固定问题和检索段落')
    parser.parse_args()
    cfg = deps.get_config()
    settings = llm.settings(cfg)
    if not settings or settings['base_url'] != 'https://api.deepseek.com' or generator.status(cfg)['enabled']:
        raise SystemExit('请先在本机配置 DeepSeek，并关闭优先级更高的 generator。')
    # 只修改本进程的配置。使用临时设备账号，不接触本机登录、历史记录和微信服务。
    for name in ('wechat_appid', 'wechat_secret'):
        cfg.secrets.pop(name, None)
        os.environ.pop('CAMPUS_' + name.upper(), None)
    with tempfile.TemporaryDirectory(prefix='campus-live-') as tmp:
        auth.DATA_DIR = tmp
        auth.reset_for_tests(os.path.join(tmp, 'users.json'), os.path.join(tmp, 'token.key'))
        history.reset_for_tests(os.path.join(tmp, 'history.json'))
        server.FEEDBACK_LOG = os.path.join(tmp, 'feedback.jsonl')
        deps.get_retriever()
        print('检索', deps.status()['mode'], deps.status()['chunks'], '配置模型', settings['model'])
        with server.make_server('127.0.0.1', 0) as service:
            thread = threading.Thread(target=service.serve_forever, daemon=True)
            thread.start()
            try:
                check('http://127.0.0.1:%d' % service.server_port)
            finally:
                service.shutdown()
                thread.join()


if __name__ == '__main__':
    main()
