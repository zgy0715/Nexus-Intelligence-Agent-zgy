"""Offline regression coverage for pipeline lifecycle and truthful outcomes."""
import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import Column, JSON, MetaData, String, Table, create_engine, select
from sqlalchemy.pool import StaticPool

from nia.api import crawl as api
from nia.crawler import engine as pipeline
from nia.crawler.extractor import StructuredExtractor
from nia.crawler.models import CrawlConfig, FetchResult, Finding, PageContent, PagePersistenceResult


class Fetcher:
    responses = {}
    def __init__(self, config):
        pass
    async def __aenter__(self):
        return self
    async def __aexit__(self, *args):
        pass
    async def fetch_many(self, urls):
        return [self.responses.get(url, FetchResult(url=url, html=f'<html><title>{url}</title><p>正文 {url}</p></html>', success=True)) for url in urls]


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(pipeline, 'AsyncFetcher', Fetcher)
    monkeypatch.setattr(Fetcher, 'responses', {})


def run(**kwargs):
    return asyncio.run(pipeline.CrawlEngine(CrawlConfig(max_depth=0, html_cache_ttl=0)).crawl(['https://example.org/a'], **kwargs))


def test_disabled_html_cache_fetches_instead_of_crashing():
    result = run()
    assert result['stats']['pages_crawled'] == 1
    assert result['stats']['cache_hits'] == 0
    assert result['status'] == 'completed'


def test_extraction_finishes_and_is_saved_before_client_closes(monkeypatch):
    order = []
    class Extractor:
        def __init__(self, config):
            self.closed = False
        async def extract_many(self, pages, instruction):
            await asyncio.sleep(0)
            assert not self.closed
            order.append('extract')
            return [Finding(url=p.url, data={'title': p.title}) for p in pages]
        async def aclose(self):
            self.closed = True
            order.append('close')
    async def save(finding):
        assert finding.data
        order.append('save')
    monkeypatch.setattr(pipeline, 'StructuredExtractor', Extractor)
    assert run(instruction='标题', on_finding=save)['stats']['findings'] == 1
    assert order == ['extract', 'save', 'close']


@pytest.mark.parametrize('html', [None, '<html></html>'])
def test_failed_or_empty_pages_are_not_successful_documents(html):
    Fetcher.responses = {'https://example.org/a': FetchResult(url='https://example.org/a', html=html or '', success=html is not None, error='HTTP 404')}
    result = run()
    assert result['status'] == 'failed'
    assert result['stats']['page_errors'] == 1


@pytest.mark.parametrize(('saved', 'status', 'counter'), [
    (PagePersistenceResult(error='database down'), 'failed', 'storage_errors'),
    (PagePersistenceResult(data_id='1', stored=True, error='index down'), 'partial', 'index_errors'),
    (PagePersistenceResult(data_id='1', stored=True, indexed=True), 'completed', 'pages_indexed'),
])
def test_persistence_outcomes_reach_final_status_and_events(saved, status, counter):
    events = []
    async def save(page):
        return saved
    async def event(ev):
        events.append(ev)
    result = run(on_page=save, progress_cb=event)
    assert result['status'] == status and result['stats'][counter] == 1
    page = next(e for e in events if e['event'] == 'page')
    assert (page['stored'], page['indexed']) == (saved.stored, saved.indexed)
    assert next(e for e in events if e['event'] == 'done')['status'] == status


def test_extraction_failures_are_counted(monkeypatch):
    class Extractor:
        def __init__(self, config):
            pass
        async def extract_many(self, pages, instruction):
            return [Finding(url=p.url, summary='模型不可用') for p in pages]
        async def aclose(self):
            pass
    monkeypatch.setattr(pipeline, 'StructuredExtractor', Extractor)
    result = run(instruction='标题')
    assert result['status'] == 'partial' and result['stats']['extraction_errors'] == 1


def test_insert_failure_does_not_return_a_phantom_document(monkeypatch):
    monkeypatch.setattr(api, '_detect_change', lambda *args: '')
    monkeypatch.setattr(api, '_get_db', lambda: SimpleNamespace(insert=Mock(side_effect=RuntimeError('offline'))))
    result = api._persist_page('https://example.org', 'title', 'body')
    assert not result.stored and not result.indexed and not result.data_id


def test_index_failure_keeps_raw_document_and_reports_warning(monkeypatch):
    from nia.rag import rag_engine
    docs = []
    monkeypatch.setattr(api, '_detect_change', lambda *args: '')
    monkeypatch.setattr(api, '_get_db', lambda: SimpleNamespace(insert=lambda table, doc: docs.append(doc)))
    monkeypatch.setattr(rag_engine, 'get_rag_engine', lambda: SimpleNamespace(index_data=Mock(side_effect=RuntimeError('offline'))))
    result = api._persist_page('https://example.org', 'title', 'body', '<p>body</p>')
    assert result.stored and not result.indexed and result.data_id == docs[0]['id']
    assert docs[0]['raw_html'] == '<p>body</p>'


def test_structured_fields_update_only_this_task_document(monkeypatch):
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    table = Table('pages', MetaData(), Column('id', String, primary_key=True), Column('extracted_data', JSON))
    table.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(table.insert(), [{'id': 'current', 'extracted_data': {}}, {'id': 'other', 'extracted_data': {'old': True}}])
    monkeypatch.setattr(api, '_get_db', lambda: SimpleNamespace(engine=engine, table=lambda _: table))
    sink = api.PageSink('run', 'batch')
    sink.page_ids['https://example.org'] = 'current'
    asyncio.run(sink.on_finding(Finding(url='https://example.org', data={'title': 'new'})))
    with engine.connect() as conn:
        rows = dict(conn.execute(select(table.c.id, table.c.extracted_data)).all())
    assert rows == {'current': {'title': 'new'}, 'other': {'old': True}}
    engine.dispose()


def test_page_sink_keeps_html_for_detail_preview(monkeypatch):
    calls = []
    def persist(*args):
        calls.append(args)
        return PagePersistenceResult(data_id='1', stored=True, indexed=True)
    monkeypatch.setattr(api, '_persist_page', persist)
    sink = api.PageSink('run', 'batch')
    page = PageContent(url='https://example.org', text='正文', html='<p>正文</p>')
    asyncio.run(sink.on_page(page))
    assert calls[0][3] == page.html and sink.page_ids[page.url] == '1'


def test_extraction_cache_is_invalidated_by_content_changes():
    class Cache:
        def __init__(self):
            self.data = {}
        async def get(self, url, instruction):
            return self.data.get((url, instruction))
        async def set(self, url, instruction, data):
            self.data[url, instruction] = data
    class LLM:
        calls = 0
        async def achat_json(self, messages, **kwargs):
            self.calls += 1
            return {'revision': self.calls}
    async def check():
        llm = LLM()
        extractor = StructuredExtractor(CrawlConfig(), llm=llm, cache=Cache())
        first = await extractor.extract(PageContent(url='https://example.org', text='旧'), '标题')
        cached = await extractor.extract(PageContent(url='https://example.org', text='旧'), '标题')
        changed = await extractor.extract(PageContent(url='https://example.org', text='新'), '标题')
        assert first.data == cached.data == {'revision': 1}
        assert changed.data == {'revision': 2} and llm.calls == 2
    asyncio.run(check())


def test_fetch_batch_does_not_exceed_remaining_page_budget(monkeypatch):
    calls = []
    original = Fetcher.fetch_many
    async def fetch(self, urls):
        calls.extend(urls)
        return await original(self, urls)
    monkeypatch.setattr(Fetcher, 'fetch_many', fetch)
    config = CrawlConfig(max_depth=0, max_pages=1, concurrency=8, html_cache_ttl=0)
    result = asyncio.run(pipeline.CrawlEngine(config).crawl(['https://example.org/a', 'https://example.org/b', 'https://example.org/c']))
    assert len(calls) == result['stats']['pages_crawled'] == 1
