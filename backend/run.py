# -*- coding: utf-8 -*-
"""后端入口（标准库 HTTP 服务）。

为什么不用 FastAPI：这台机器上 pip 装 FastAPI 会卡死（沙箱内 pip 反复空转，
前后试了四次，耗时反而超过写代码本身）。接口契约、字段校验、错误格式与
schemas.py 完全一致，换成 FastAPI 时只需把 server.py 的路由映射过去，
上层（小程序）一行都不用改。

启动：
    在项目根目录双击 start_backend.bat
"""
import argparse
import http.client
import sys

from app.server import make_server


def _existing_backend(host, port):
    conn = http.client.HTTPConnection(host, port, timeout=2)
    try:
        conn.request('GET', '/v1/health')
        response = conn.getresponse()
        return response.status == 200 and response.getheader('Server', '').startswith('CampusQA/')
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=8000)
    args = ap.parse_args()

    if not 1 <= args.port <= 65535:
        ap.error('端口应在 1 到 65535 之间')
    url = 'http://%s:%d' % (args.host, args.port)
    try:
        httpd = make_server(args.host, args.port)
    except OSError as exc:
        if _existing_backend(args.host, args.port):
            print('校园知答已在运行：%s，可直接编译小程序。' % url)
            return 0
        print('无法监听 %s（%s）。请检查端口占用，或另选端口并同步修改小程序 BASE_URL。' % (url, exc))
        return 1

    from app import auth, deps, llm
    cfg = deps.get_config()
    generation = llm.status(cfg)
    print('  生成模型  %s' % ('%s / %s' % (generation['provider'], generation['model']) if generation['enabled']
                             else '未配置密钥 → 回答为条文原文（在 secrets.json 填 llm_api_key 后启用）'))
    print('  登录方式  %s' % ('微信登录' if auth.mode(cfg) == 'wechat'
                             else '开发模式（未配置小程序 AppID / AppSecret，按设备号发本地账号）'))
    with httpd:
        deps.warmup_async()
        print('API 已启动：%s   接口说明 /docs   按 Ctrl+C 停止。' % url, flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print('\n已停止。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
