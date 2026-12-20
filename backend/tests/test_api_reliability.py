import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy.exc import SQLAlchemyError

from nia.api import agent, crawl, query, schedules
from nia.api.app import app
from nia.utils.config import Config, LLMProvider


def request(method, path, **kwargs):
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            return await client.request(method, path, **kwargs)
    return asyncio.run(run())


@pytest.fixture(autouse=True)
def local_app(monkeypatch):
    monkeypatch.setattr(Config, 'API_AUTH_TOKEN', '')


def test_missing_key_fails_before_models_or_background_work(monkeypatch):
    monkeypatch.setattr(Config, 'LLM_PROVIDER', LLMProvider.DEEPSEEK)
    monkeypatch.setattr(Config, 'DEEPSEEK_API_KEY', '')
    response = request('POST', '/api/query/stream', json={'question': '总结知识库'})
    assert response.status_code == 503 and 'DEEPSEEK_API_KEY' in response.json()['detail']
    monkeypatch.setattr(agent, 'is_safe_url', lambda *a, **kw: (True, ''))
    before = len(agent._runs)
    response = request('POST', '/api/agent', json={'goal': '测试', 'seeds': ['https://example.org']})
    assert response.status_code == 503 and len(agent._runs) == before


@pytest.mark.parametrize('path', ['/api/agent', '/api/query/history', '/api/schedules'])
def test_database_failure_is_not_a_successful_empty_list(monkeypatch, path):
    from nia.storage import database
    def offline():
        raise SQLAlchemyError('database unavailable')
    monkeypatch.setattr(database, 'get_db', offline)
    monkeypatch.setattr(query, '_get_db', offline)
    monkeypatch.setattr(schedules, 'get_db', offline)
    assert request('GET', path).status_code == 503


def test_stream_failure_is_terminal_and_never_starts_a_second_model(monkeypatch):
    from nia.rag import rag_engine
    class Engine:
        async def aquery_stream(self, *args, **kwargs):
            yield {'type': 'delta', 'text': '部分回答'}
            yield {'type': 'error', 'message': '模型断开'}
    monkeypatch.setattr(query, 'require_llm_configured', lambda: None)
    monkeypatch.setattr(query, '_recent_history', AsyncMock(return_value=[]))
    save = AsyncMock(return_value=[])
    monkeypatch.setattr(query, '_save_history', save)
    monkeypatch.setattr(rag_engine, 'aget_rag_engine', AsyncMock(return_value=Engine()))
    monkeypatch.setattr(query, '_get_ai_client', lambda: pytest.fail('unexpected fallback'))
    response = request('POST', '/api/query/stream', json={'question': '问题'})
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: {')]
    assert [e['type'] for e in events] == ['delta', 'error', 'done']
    assert events[-1]['mode'] == 'error' and not events[-1]['history_saved']
    save.assert_not_called()


def test_stream_success_preserves_model_metadata_and_message_ids(monkeypatch):
    from nia.rag import rag_engine
    class Engine:
        async def aquery_stream(self, *args, **kwargs):
            yield {'type': 'sources', 'sources': [], 'models': {'answer': 'test-model'}}
            yield {'type': 'delta', 'text': '答案'}
            yield {'type': 'done', 'mode': 'chat'}
    monkeypatch.setattr(query, 'require_llm_configured', lambda: None)
    monkeypatch.setattr(query, '_recent_history', AsyncMock(return_value=[]))
    monkeypatch.setattr(query, '_save_history', AsyncMock(return_value=['user-id', 'answer-id']))
    monkeypatch.setattr(rag_engine, 'aget_rag_engine', AsyncMock(return_value=Engine()))
    response = request('POST', '/api/query/stream', json={'question': '问题'})
    assert 'test-model' in response.text and '"history_saved": true' in response.text
    assert 'answer-id' in response.text


def test_batch_reconnect_uses_absolute_ids_after_buffer_trimming(monkeypatch):
    batch = {'status': 'running', 'events': []}
    monkeypatch.setitem(crawl._batches, 'test-resume', batch)
    monkeypatch.setattr(crawl, '_MAX_HISTORY', 3)
    for i in range(6):
        crawl._batch_emit('test-resume', {'event': 'page', 'url': str(i)})
    crawl._batch_emit('test-resume', {'event': '_eof'})
    batch['status'] = 'partial'
    response = request('GET', '/api/crawl/batch/test-resume/stream', headers={'Last-Event-ID': '5'})
    assert 'id: 6' in response.text and 'id: 5' not in response.text and '[DONE]' in response.text


def test_agent_reconnect_uses_absolute_ids_after_buffer_trimming():
    from nia.agent.events import AgentEvent
    from nia.agent.state import AgentState
    from nia.crawler.models import CrawlConfig
    run = agent.AgentRun(AgentState(run_id='test', goal='目标', seeds=[]), CrawlConfig())
    for i in range(11, 15):
        event = AgentEvent('thought', {'text': str(i)})
        event.seq = i
        run.events.append(event)
    run.dropped = 10
    run.finished = True
    async def read():
        return ''.join([chunk async for chunk in agent._stream_from_memory(run, 12)])
    result = asyncio.run(read())
    assert 'id: 13' in result and 'id: 14' in result
    assert 'id: 11' not in result and 'id: 12' not in result


def test_schedules_fetch_fresh_content_and_keep_partial_status(monkeypatch):
    import nia.crawler
    configs, writes = [], []
    class Engine:
        def __init__(self, config):
            configs.append(config)
        async def crawl(self, *args, **kwargs):
            assert kwargs['on_finding'] is not None
            return {'stats': {'pages_crawled': 1}, 'status': 'partial'}
    monkeypatch.setattr(nia.crawler, 'CrawlEngine', Engine)
    monkeypatch.setattr(schedules, 'get_db', lambda: SimpleNamespace(upsert=lambda table, doc: writes.append(doc)))
    asyncio.run(schedules._run_schedule({'id': 'test', 'seeds': ['https://example.org']}))
    assert configs[0].html_cache_ttl == 0 and writes[-1]['last_status'] == 'partial'


def test_monitor_counts_agent_batch_and_scheduled_work(monkeypatch):
    from nia.api import monitor
    monkeypatch.setattr(crawl, '_active_tasks', lambda project_id=None: 2)
    monkeypatch.setattr(agent, '_active_runs', lambda project_id=None: 1)
    monkeypatch.setattr(schedules, '_running', {'scheduled-work'})
    assert monitor._queue_pending() == 4
