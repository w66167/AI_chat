# -*- coding: utf-8 -*-
"""采集杭电官网公开页面，生成游客问答知识库的在线语料。

设计目标：
    1. 只采集杭州电子科技大学官方域名，不跟随外部站点；
    2. 有明确的页面上限和请求间隔，避免全站无边界抓取；
    3. 保存每个知识块的原始 URL、页面标题和抓取日期，回答可以溯源；
    4. 输出 visitor_chunks.jsonl，供 build_index.py 和游客身份在线检索使用。

用法：
    python scripts/import_visitor_site.py
    python scripts/import_visitor_site.py --max-pages 40 --delay 0.8
    python scripts/import_visitor_site.py --cache-dir data/visitor_site_cache

官网没有公开 robots.txt（返回 404），因此这里采取更保守的策略：默认只访问
20 个以内的同域页面，种子来自官网首页上已公开的栏目与文章，不抓后台、登录、
下载资源，也不采集个人数据。
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
from collections import deque
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse, urldefrag

import requests


BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(BASE, 'data')
OUT = os.path.join(DATA, 'visitor_chunks.jsonl')
SOURCES_OUT = os.path.join(DATA, 'visitor_sources.json')

ALLOWED_HOSTS = {'www.hdu.edu.cn', 'hdu.edu.cn'}
UA = ('Mozilla/5.0 (compatible; HDUE-AI-Chat/1.0; '
      'course project; contact: repository maintainer)')

# 首页上稳定、对游客有价值的栏目。只列入口，不把正文写死在代码里。
SEED_URLS = [
    'https://www.hdu.edu.cn/659/list.htm',
    'https://www.hdu.edu.cn/664/list.htm',
    'https://www.hdu.edu.cn/773/list.htm',
    'https://www.hdu.edu.cn/774/list.htm',
    'https://www.hdu.edu.cn/775/list.htm',
    'https://www.hdu.edu.cn/7504/list.htm',
    'https://www.hdu.edu.cn/768/list.htm',
    'https://www.hdu.edu.cn/770/list.htm',
    'https://www.hdu.edu.cn/sxxq/list.htm',
    'https://www.hdu.edu.cn/771/list.htm',
    # 首页放在最后：它主要聚合新闻，只在还有页面额度时才作为补充。
    'https://www.hdu.edu.cn/main.htm',
]

# 只接受这些路径，避免新闻列表和普通栏目页把抓取范围无限放大。
ALLOW_PATTERNS = [
    re.compile(r'^/[0-9]+/list\.htm$'),
    re.compile(r'^/list\.htm$'),
    re.compile(r'^/main\.htm$'),
    re.compile(r'^/[0-9]+/c[0-9]+a[0-9]+/page\.htm$'),
    re.compile(r'^/[0-9]+/[0-9]+/c[0-9]+a[0-9]+/page\.htm$'),
]


class PageParser(HTMLParser):
    """从 webplus 页面中提取标题、正文、链接和页面可见日期。"""

    def __init__(self):
        HTMLParser.__init__(self)
        self.stack = []
        self.skip_depth = 0
        self.in_title = False
        self.title_parts = []
        self.body_parts = []
        self.links = []
        self.meta_description = ''
        self.in_body = False
        self.body_depth = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = attrs.get('class', '').split()
        self.stack.append(tag)
        if tag == 'title':
            self.in_title = True
        if tag == 'body':
            self.in_body = True
            self.body_depth = len(self.stack)
        if tag == 'meta' and attrs.get('name') == 'description':
            self.meta_description = attrs.get('content', '') or ''
        if tag == 'a' and attrs.get('href'):
            self.links.append((attrs['href'], attrs.get('title', '')))

        if not self.in_body:
            return
        if self.body_depth is not None and len(self.stack) < self.body_depth:
            self.in_body = False
            return

        if tag in ('script', 'style', 'noscript', 'svg', 'nav', 'footer', 'header'):
            self.skip_depth += 1
            return
        if tag in ('div', 'section', 'article') and set(classes) & {
                'nav', 'menu', 'footer', 'header', 'social-share', 'arti_info'}:
            self.skip_depth += 1
            return

        if self.skip_depth:
            return
        if tag in ('p', 'div', 'li', 'br', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            self.body_parts.append('\n')

    def handle_endtag(self, tag):
        if tag == 'title':
            self.in_title = False
        if self.in_body and self.body_depth is not None and len(self.stack) <= self.body_depth:
            self.in_body = False
        if self.stack:
            self.stack.pop()
        if self.skip_depth and tag in ('script', 'style', 'noscript', 'svg', 'nav', 'footer',
                                       'header', 'div', 'section', 'article'):
            self.skip_depth = max(0, self.skip_depth - 1)
        if tag in ('p', 'div', 'li', 'br', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            self.body_parts.append('\n')

    def handle_data(self, data):
        if self.in_title:
            self.title_parts.append(data)
        if self.in_body and not self.skip_depth:
            self.body_parts.append(data)


def fetch(url, session, cache_dir=None, delay=0.5):
    """带本地缓存的 GET。缓存键按 URL 的 sha1 保存，失败时不写入缓存。"""
    if cache_dir:
        key = hashlib.sha1(url.encode('utf-8')).hexdigest()
        path = os.path.join(cache_dir, key + '.html')
        if os.path.exists(path):
            with open(path, 'rb') as f:
                return f.read(), url
    last_error = None
    for attempt in range(3):
        try:
            r = session.get(url, timeout=25, allow_redirects=True)
            if r.status_code == 200 and 'text/html' in r.headers.get('Content-Type', ''):
                # 部分官网响应没有带 charset，requests 会按 Latin-1 猜，导致中文乱码。
                # 官网页面本身是 UTF-8，这里显式解码。
                text = r.content.decode('utf-8', 'replace')
                if cache_dir:
                    os.makedirs(cache_dir, exist_ok=True)
                    with open(os.path.join(cache_dir,
                                           hashlib.sha1(url.encode('utf-8')).hexdigest() + '.html'),
                              'wb') as f:
                        f.write(r.content)
                time.sleep(delay)
                return text, r.url
            last_error = 'HTTP %s %s' % (r.status_code, r.headers.get('Content-Type', ''))
        except requests.RequestException as e:
            last_error = str(e)
        time.sleep(0.4 * (attempt + 1))
    raise RuntimeError('%s：%s' % (url, last_error or '未返回 HTML'))


def clean_text(html):
    parser = PageParser()
    parser.feed(html)
    title = re.sub(r'\s+', ' ', ''.join(parser.title_parts)).strip()
    body = '\n'.join(parser.body_parts)
    body = re.sub(r'[ \t\xa0]+', ' ', body)
    body = re.sub(r'\n\s*\n+', '\n', body)
    lines = []
    for line in body.split('\n'):
        line = re.sub(r'\s+', ' ', line).strip()
        if not line:
            continue
        if line in ('分享至:', '分享到', '返回列表', '打印本页', '关闭窗口'):
            continue
        if len(line) < 2 and not line.isdigit():
            continue
        lines.append(line)
    return title, parser, lines


def extract_date(lines):
    patterns = [
        re.compile(r'(?:发布时间|发布日期|更新时间|时间)[：:]\s*(\d{4}[-年/.]\d{1,2}[-月/.]\d{1,2})'),
        re.compile(r'(\d{4}-\d{1,2}-\d{1,2})'),
        re.compile(r'(\d{4}年\d{1,2}月\d{1,2}日)'),
    ]
    for line in lines[:30]:
        for pat in patterns:
            m = pat.search(line)
            if m:
                return m.group(1).replace('/', '-').replace('.', '-').replace('年', '-').replace('月', '-').replace('日', '')
    return ''


def usable_url(url):
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or parsed.netloc.lower() not in ALLOWED_HOSTS:
        return False
    if parsed.path.lower().endswith(('.pdf', '.doc', '.docx', '.xls', '.xlsx', '.zip',
                                     '.rar', '.jpg', '.jpeg', '.png', '.gif', '.mp4', '.mp3')):
        return False
    return any(p.match(parsed.path) for p in ALLOW_PATTERNS)


def split_text(text, limit=500):
    """按句子边界切成不超过 limit 的片段，保留原文。"""
    text = re.sub(r'\s+', '', text or '')
    if len(text) <= limit:
        return [text] if text else []
    sentences = re.split(r'(?<=[。；！？])', text)
    parts, buf = [], ''
    for sent in sentences:
        if buf and len(buf) + len(sent) > limit:
            parts.append(buf)
            buf = sent
        else:
            buf += sent
    if buf:
        parts.append(buf)
    out = []
    for p in parts:
        while len(p) > limit:
            out.append(p[:limit])
            p = p[limit:]
        if p:
            out.append(p)
    return out


def collect(seeds, max_pages, delay, cache_dir):
    session = requests.Session()
    session.headers.update({'User-Agent': UA, 'Accept': 'text/html,application/xhtml+xml'})
    queue = deque(seeds)
    seen = set()
    pages = []
    while queue and len(pages) < max_pages:
        url = urldefrag(queue.popleft())[0]
        if not usable_url(url) or url in seen:
            continue
        seen.add(url)
        try:
            html, final_url = fetch(url, session, cache_dir, delay)
        except Exception as e:
            print('SKIP %s %s' % (url, e), file=sys.stderr)
            continue
        title, parser, lines = clean_text(html)
        if not title:
            title = url.rstrip('/').split('/')[-1]
        body = '\n'.join(lines)
        if len(body) < 80:
            print('SKIP 正文过短 %s' % final_url, file=sys.stderr)
            continue
        page = {
            'url': final_url,
            'title': title,
            'date': extract_date(lines),
            'text': body,
            'links': parser.links,
        }
        pages.append(page)
        print('OK %2d %s (%d chars)' % (len(pages), final_url, len(body)))
        for href, _label in parser.links:
            if not href or href.startswith(('#', 'javascript:', 'mailto:', 'tel:')):
                continue
            child = urljoin(final_url, href)
            if usable_url(child) and child not in seen:
                queue.append(child)
    return pages


def dedupe_pages(pages):
    """重定向后 final_url 可能相同，按最终 URL 只保留一次。"""
    seen = set()
    out = []
    for page in pages:
        url = urldefrag(page['url'])[0]
        if url in seen:
            continue
        seen.add(url)
        page['url'] = url
        out.append(page)
    return out


def build_chunks(pages):
    chunks = []
    sources = []
    for page in pages:
        page_text = page['text']
        # 去掉每页重复的导航/页脚残留，保留正文段落。
        paras = [p.strip() for p in page_text.split('\n') if len(p.strip()) >= 8]
        for i, part in enumerate(split_text('\n'.join(paras))):
            if len(part) < 30:
                continue
            cid = 'visitor-site-%04d' % (len(chunks) + 1)
            chunks.append({
                'id': cid,
                'doc': page['title'],
                'article': '',
                'source': '杭州电子科技大学官网 · %s' % page['title'],
                'text': part,
                'page_start': 0,
                'page_end': 0,
                'source_url': page['url'],
                'updated_at': page.get('date', ''),
                'checked_at': time.strftime('%Y-%m-%d'),
            })
        sources.append({'title': page['title'], 'url': page['url'],
                        'updated_at': page.get('date', ''),
                        'checked_at': time.strftime('%Y-%m-%d')})
    return chunks, sources


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--max-pages', type=int, default=20, help='最多采集的官方页面数')
    ap.add_argument('--delay', type=float, default=0.8, help='请求间隔秒数')
    ap.add_argument('--cache-dir', help='HTML 缓存目录；有缓存则复用，没有则抓取后写入')
    ap.add_argument('--from-cache', action='store_true',
                    help='只使用已有 HTML 缓存，缓存缺失时直接失败')
    ap.add_argument('--out', default=OUT)
    ap.add_argument('--sources-out', default=SOURCES_OUT)
    args = ap.parse_args()

    cache = args.cache_dir
    if args.from_cache:
        if not cache or not os.path.isdir(cache):
            print('缓存目录不存在：%s' % (cache or '（未指定 --cache-dir）'), file=sys.stderr)
            return 2
    if cache:
        os.makedirs(cache, exist_ok=True)
    if args.from_cache and not os.path.isdir(cache):
        print('缓存目录不存在：%s' % cache, file=sys.stderr)
        return 2
    pages = dedupe_pages(collect(SEED_URLS, args.max_pages, args.delay, cache))
    chunks, sources = build_chunks(pages)
    if not chunks:
        print('没有生成任何游客知识块', file=sys.stderr)
        return 1
    with open(args.out, 'w', encoding='utf-8', newline='\n') as f:
        for c in chunks:
            f.write(json.dumps(c, ensure_ascii=False) + '\n')
    with open(args.sources_out, 'w', encoding='utf-8', newline='\n') as f:
        json.dump({'generated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
                   'max_pages': args.max_pages, 'pages': sources},
                  f, ensure_ascii=False, indent=2)
    print('游客官网语料：%d 个知识块，%d 个来源页面' % (len(chunks), len(sources)))
    print('输出：%s' % args.out)
    print('来源：%s' % args.sources_out)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
