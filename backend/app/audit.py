# -*- coding: utf-8 -*-
"""追加式操作审计。

当前先覆盖问答决策，满足 FR-34 的最小闭环：记录事件、主体、动作、对象、
时间、结果和请求标识。审计不保存完整问题、回答正文、原因或凭据。
"""
import json
import os
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
AUDIT_LOG = os.environ.get('CAMPUS_QA_AUDIT_LOG',
                           str(BACKEND_DIR / 'data' / 'audit.jsonl'))
BEIJING_TZ = timezone(timedelta(hours=8))
_LOCK = threading.Lock()
_SENSITIVE_DETAIL_KEYS = {
    'question', 'answer', 'reason', 'content', 'body', 'text', 'conversation',
    'password', 'token', 'secret', 'credential',
}


def _safe_details(details):
    """只保留标量元数据，敏感字段一律替换为 redacted。"""
    safe = {}
    for key, value in (details or {}).items():
        key = str(key)
        if key.lower() in _SENSITIVE_DETAIL_KEYS:
            safe[key] = '<redacted>'
        elif value is None or isinstance(value, (str, int, float, bool)):
            safe[key] = value
        else:
            safe[key] = '<redacted>'
    return safe


def record(event_type, action, outcome, subject='', target='', request_id='',
           details=None, log_path=None):
    """追加一条审计事件并同步落盘，返回实际写入的事件。"""
    event = {
        'event_id': uuid.uuid4().hex[:16],
        'ts': datetime.now(BEIJING_TZ).isoformat(timespec='seconds'),
        'event_type': event_type,
        'action': action,
        'subject': subject,
        'target': target,
        'outcome': outcome,
        'request_id': request_id,
        'details': _safe_details(details),
    }
    path = Path(log_path or AUDIT_LOG)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(event, ensure_ascii=False, separators=(',', ':')) + '\n'
    with _LOCK:
        with path.open('a', encoding='utf-8', newline='') as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
    return event
