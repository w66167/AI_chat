# -*- coding: utf-8 -*-
"""审计模块的最小单测：追加写入且不落敏感正文。"""
import json
import tempfile
import unittest
from pathlib import Path

from app import audit


class AuditRecordTest(unittest.TestCase):
    def test_jsonl_event_redacts_sensitive_details(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'audit.jsonl'
            event = audit.record(
                event_type='ask.decision',
                action='answer_question',
                outcome='answer',
                subject='session:test',
                target='hb-510',
                request_id='trace-1',
                details={
                    'confidence': 0.91,
                    'citation_count': 1,
                    'question': '宿舍几点熄灯',
                    'answer': '不应进入审计的完整回答',
                },
                log_path=str(path),
            )

            rows = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
            self.assertEqual(1, len(rows))
            self.assertEqual(event['event_id'], rows[0]['event_id'])
            self.assertEqual('answer', rows[0]['outcome'])
            self.assertEqual('hb-510', rows[0]['target'])
            self.assertEqual('<redacted>', rows[0]['details']['question'])
            self.assertEqual('<redacted>', rows[0]['details']['answer'])
            self.assertEqual(0.91, rows[0]['details']['confidence'])


if __name__ == '__main__':
    unittest.main()
