# -*- coding: utf-8 -*-
"""生成层与模板降级路径的最小单测；全部使用假响应，不访问真实模型接口。"""
import json
import os
import unittest
from unittest import mock
from urllib.error import HTTPError

from app import answer, generator, libraries, llm
from app.schemas import AskRequest


class FakeChunk:
    def __init__(self, chunk_id, text, source='《测试规定》第一条', doc='测试规定'):
        self.id = chunk_id
        self.text = text
        self.source = source
        self.doc = doc
        self.article = '第一条'
        self.page_start = 1
        self.page_end = 1


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self, _limit=-1):
        return self.payload

    def close(self):
        pass


class FakeConfig:
    def __init__(self, generator_settings):
        self.kb = {
            'corpus': {'version': 'test-v1'},
            'retrieval': {'top_k': 3},
        }
        self.data = {
            'answer_policy': {
                'version': 'test-policy',
                'refuse_below': 0.35,
                'clarify_below': 0.40,
                'max_suggestions': 3,
            },
            'generator': generator_settings,
        }

    def __getitem__(self, key):
        if key in self.data:
            return self.data[key]
        return self.kb[key]

    def get(self, key, default=None):
        try:
            return self[key]
        except (KeyError, TypeError):
            return default


class FakeRetriever:
    def __init__(self, hits=None):
        self.chunks = {
            'c1': FakeChunk('c1', '第一条测试规定：办理前应提交申请。'),
            'c2': FakeChunk('c2', '第二条测试规定：申请材料应真实完整。'),
        }
        self.hits = hits if hits is not None else [('c1', 6.0), ('c2', 3.0)]

    def search(self, _query, k=3):
        return self.hits[:k]


def generator_settings(api_key_env='TEST_MODEL_KEY'):
    return {
        'enabled': True,
        'provider': 'openai_compatible',
        'base_url': 'https://model.example/v1',
        'model': 'test-model',
        'api_key_env': api_key_env,
        'timeout_seconds': 2,
        'max_tokens': 100,
        'temperature': 0.2,
        'max_context_chars': 4000,
    }


class GeneratorHttpTest(unittest.TestCase):
    def test_generate_parses_openai_compatible_response(self):
        requests = []

        def opener(request, timeout):
            requests.append((request, timeout))
            payload = {
                'choices': [{'message': {'content': '请先提交申请，材料要真实完整。'}}]
            }
            return FakeResponse(json.dumps(payload).encode('utf-8'))

        with mock.patch.dict(os.environ, {'TEST_MODEL_KEY': 'secret'}, clear=False):
            text, error = generator.generate(
                '测试怎么办？', [FakeChunk('c1', '第一条测试规定：办理前应提交申请。')],
                cfg={'generator': generator_settings()}, opener=opener)

        self.assertEqual('请先提交申请，材料要真实完整。', text)
        self.assertEqual('', error)
        request, timeout = requests[0]
        self.assertEqual('https://model.example/v1/chat/completions', request.full_url)
        self.assertEqual('Bearer secret', request.get_header('Authorization'))
        self.assertEqual(2, timeout)
        body = json.loads(request.data.decode('utf-8'))
        self.assertEqual('test-model', body['model'])
        self.assertIn('第一条测试规定', body['messages'][1]['content'])

    def test_missing_key_falls_back_without_network(self):
        called = []

        def opener(_request, timeout):
            called.append(timeout)
            raise AssertionError('不应发起网络请求')

        with mock.patch.dict(os.environ, {}, clear=True):
            text, error = generator.generate(
                '测试怎么办？', [FakeChunk('c1', '测试原文')],
                cfg={'generator': generator_settings()}, opener=opener)

        self.assertIsNone(text)
        self.assertIn('TEST_MODEL_KEY', error)
        self.assertEqual([], called)

    def test_http_and_empty_response_fall_back(self):
        def unauthorized(_request, timeout):
            raise HTTPError('https://model.example/v1/chat/completions',
                            401, 'Unauthorized', {}, None)

        def empty(_request, timeout):
            return FakeResponse(json.dumps(
                {'choices': [{'message': {'content': ''}}]}).encode('utf-8'))

        with mock.patch.dict(os.environ, {'TEST_MODEL_KEY': 'secret'}, clear=False):
            text, error = generator.generate(
                '测试怎么办？', [FakeChunk('c1', '测试原文')],
                cfg={'generator': generator_settings()}, opener=unauthorized)
            self.assertIsNone(text)
            self.assertIn('HTTP 401', error)

            text, error = generator.generate(
                '测试怎么办？', [FakeChunk('c1', '测试原文')],
                cfg={'generator': generator_settings()}, opener=empty)
            self.assertIsNone(text)
            self.assertIn('空内容', error)


class AnswerGenerationTest(unittest.TestCase):
    """生成层现为 llm.generate：返回 {'answerable','answer','cited','followups','model'}，
    失败抛 LLMError。respond 的 generate 参数是测试注入点。
    假条文要登记知识库归属，否则会被身份过滤掉（默认身份是游客）。"""

    def setUp(self):
        self._owner = libraries._CHUNK_OWNER
        libraries._CHUNK_OWNER = {'c1': 'public-guide', 'c2': 'public-guide'}

    def tearDown(self):
        libraries._CHUNK_OWNER = self._owner

    def test_successful_generation_keeps_response_contract(self):
        cfg = FakeConfig(generator_settings())
        retriever = FakeRetriever()
        generate = mock.Mock(return_value={
            'answerable': True, 'answer': '请提交真实完整的申请材料。',
            'cited': ['c1', 'c2'], 'followups': [], 'model': 'test-model'})
        response = answer.respond(
            AskRequest(question='测试怎么办？'), cfg=cfg, retriever=retriever, generate=generate)

        self.assertEqual('answer', response['behavior'])
        self.assertEqual('请提交真实完整的申请材料。', response['answer'])
        self.assertEqual(['c1', 'c2'], [c['chunk_id'] for c in response['citations']])
        self.assertEqual('generated', response['answer_mode'])
        self.assertEqual('test-model', response['model'])
        self.assertFalse(response['degraded'])
        generate.assert_called_once()

    def test_generation_failure_returns_template_and_marks_degraded(self):
        cfg = FakeConfig(generator_settings())
        retriever = FakeRetriever()
        generate = mock.Mock(side_effect=llm.LLMError('timeout'))
        response = answer.respond(
            AskRequest(question='测试怎么办？'), cfg=cfg, retriever=retriever, generate=generate)

        self.assertEqual('answer', response['behavior'])
        self.assertIn('第一条测试规定', response['answer'])
        self.assertIn('出处：', response['answer'])
        self.assertEqual('excerpt', response['answer_mode'])
        self.assertTrue(response['degraded'])
        self.assertEqual(['c1', 'c2'], [c['chunk_id'] for c in response['citations']])

    def test_model_says_unanswerable_refuses(self):
        cfg = FakeConfig(generator_settings())
        generate = mock.Mock(return_value={
            'answerable': False, 'answer': '', 'cited': [], 'followups': [], 'model': 'test-model'})
        response = answer.respond(
            AskRequest(question='测试怎么办？'), cfg=cfg, retriever=FakeRetriever(), generate=generate)

        self.assertEqual('refuse_noanswer', response['behavior'])
        self.assertEqual([], response['citations'])

    def test_non_answer_paths_do_not_call_generator(self):
        cfg = FakeConfig(generator_settings())
        generate = mock.Mock(side_effect=AssertionError('非作答路径不应调用生成层'))
        boundary = answer.respond(
            AskRequest(question='帮我报修宿舍漏水'), cfg=cfg,
            retriever=FakeRetriever(), generate=generate)
        clarify = answer.respond(
            AskRequest(question='宿舍'), cfg=cfg, retriever=FakeRetriever(), generate=generate)
        refused = answer.respond(
            AskRequest(question='图书馆几点开门？'), cfg=cfg,
            retriever=FakeRetriever(hits=[]), generate=generate)

        self.assertEqual('refuse_boundary', boundary['behavior'])
        self.assertEqual('clarify', clarify['behavior'])
        self.assertEqual('refuse_noanswer', refused['behavior'])
        generate.assert_not_called()


if __name__ == '__main__':
    unittest.main()
