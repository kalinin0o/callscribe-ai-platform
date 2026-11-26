import asyncio
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile

import httpx
import httpx2
import pytest
from ollama import ResponseError
from pypdf import PdfWriter
from pypdf.generic import NameObject, DictionaryObject, DecodedStreamObject
from qdrant_client import models

from app.config import Settings
from app.infrastructure.embeddings import OllamaEmbeddingProvider
from app.infrastructure.vector_store import KnowledgeVectorStore
from app.modules.knowledge.extraction import extract_chunks
from app.modules.knowledge.index_errors import IndexingError
from app.modules.knowledge.index_repository import IndexRepository
from app.modules.knowledge.index_worker import KnowledgeIndexWorker
from app.modules.workspaces.service import utc_now
from test_knowledge import knowledge_app, create, upload, login, HEADERS, integration


@pytest.fixture(autouse=True)
def block_external(monkeypatch):
    for library in (httpx, httpx2):
        monkeypatch.setattr(library.AsyncHTTPTransport, 'handle_async_request',
            AsyncMock(side_effect=AssertionError('No real Ollama/Qdrant HTTP in tests')))


def pdf_bytes(texts):
    writer = PdfWriter()
    for text in texts:
        page = writer.add_blank_page(612,792)
        if text:
            font = DictionaryObject({NameObject('/Type'):NameObject('/Font'), NameObject('/Subtype'):NameObject('/Type1'), NameObject('/BaseFont'):NameObject('/Helvetica')})
            page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):writer._add_object(font)})})
            stream = DecodedStreamObject();stream.set_data(('BT /F1 12 Tf 72 720 Td ('+text+') Tj ET').encode())
            page[NameObject('/Contents')] = writer._add_object(stream)
    output=BytesIO();writer.write(output);return output.getvalue()


def document(extension):
    return {'_id':'a'*32,'workspace_id':'b'*32,'knowledge_base_id':'c'*32,'filename':'MX-200 Manual'+extension,'extension':extension}


@pytest.mark.parametrize('extension',['.txt','.md','.docx','.pdf'])
def test_llamaindex_extraction_chunks_preserve_technical_names_and_metadata(tmp_path,extension):
    text='MX-200 ABC_42 P/N-123 220V technical manual. '*12
    path=tmp_path/('original'+extension)
    if extension=='.pdf': path.write_bytes(pdf_bytes([text,'Second page ZX-77']))
    elif extension=='.docx':
        with ZipFile(path,'w') as archive:
            archive.writestr('word/document.xml','<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>'+text+'</w:t></w:r></w:p></w:body></w:document>')
    else: path.write_text(text,encoding='utf-8')
    chunks=extract_chunks(path,document(extension),128,24,10000,100)
    assert len(chunks)>1 and all(0<len(chunk['text'])<=128 for chunk in chunks)
    combined=' '.join(chunk['text'] for chunk in chunks)
    for designation in ['MX-200','ABC_42','P/N-123','220V']: assert designation in combined
    assert all(chunk['metadata']['filename']=='MX-200 Manual'+extension for chunk in chunks)
    assert all(chunk['metadata']['workspace_id']=='b'*32 and chunk['metadata']['document_id']=='a'*32 for chunk in chunks)
    if extension=='.pdf': assert {chunk['metadata']['page_number'] for chunk in chunks}=={1,2}


@pytest.mark.parametrize('extension',['.txt','.pdf'])
def test_empty_documents_and_scan_only_pdf_fail(tmp_path,extension):
    path=tmp_path/('empty'+extension)
    path.write_bytes(pdf_bytes([''])) if extension=='.pdf' else path.write_text('  ')
    with pytest.raises(IndexingError,match='OCR' if extension=='.pdf' else 'не содержит текста'):
        extract_chunks(path,document(extension),128,24,1000,100)


def test_chunk_and_text_limits(tmp_path):
    path=tmp_path/'large.txt';path.write_text('Model-MX100 technical data. '*100)
    with pytest.raises(IndexingError,match='лимит извлекаемого'):
        extract_chunks(path,document('.txt'),128,24,100,100)
    with pytest.raises(IndexingError,match='количества чанков'):
        extract_chunks(path,document('.txt'),64,16,10000,1)


@pytest.mark.parametrize('vector',[[0.1]*1023,[float('nan')]*1024])
def test_embedding_dimension_and_finiteness(vector):
    sdk=SimpleNamespace(embed=AsyncMock(return_value=SimpleNamespace(embeddings=[vector])))
    provider=OllamaEmbeddingProvider(Settings(_env_file=None),client=sdk)
    with pytest.raises(IndexingError,match='1024'):
        asyncio.run(provider.embed(['Synthetic text']))
    sdk.embed.assert_awaited_once()


@pytest.mark.parametrize('error,fragment',[(ConnectionError('PRIVATE'),'недоступна'),(TimeoutError('PRIVATE'),'время'),
    (httpx.ReadTimeout('PRIVATE'),'время'),(ResponseError('PRIVATE',404),'не установлена'),(ResponseError('PRIVATE',400),'обрезка')])
def test_embedding_errors_no_retry_no_private_text(error,fragment):
    sdk=SimpleNamespace(embed=AsyncMock(side_effect=error))
    with pytest.raises(IndexingError) as caught:
        asyncio.run(OllamaEmbeddingProvider(Settings(_env_file=None),client=sdk).embed(['Synthetic']))
    assert fragment in str(caught.value) and 'PRIVATE' not in str(caught.value)
    sdk.embed.assert_awaited_once()


class FakeQdrant:
    def __init__(self):
        self.exists=False;self.points={};self.filters=[];self.indexes=[];self.fail_delete=False
    async def collection_exists(self,name): return self.exists
    async def create_collection(self,name,vectors_config):
        assert vectors_config.size==1024 and vectors_config.distance==models.Distance.COSINE
        self.exists=True
    async def get_collection(self,name):
        return SimpleNamespace(config=SimpleNamespace(params=SimpleNamespace(vectors=models.VectorParams(size=1024,distance=models.Distance.COSINE))))
    async def create_payload_index(self,name,field,schema,wait): self.indexes.append(field)
    async def upsert(self,name,points,wait):
        assert wait
        for point in points: self.points[point.id]=point
    async def delete(self,name,points_selector,wait):
        if self.fail_delete: raise RuntimeError('PRIVATE Qdrant failure')
        scope={item.key:item.match.value for item in points_selector.filter.must};self.filters.append(scope)
        self.points={key:point for key,point in self.points.items() if not all(point.payload.get(k)==v for k,v in scope.items())}


def test_qdrant_scope_schema_idempotent_ids_and_wrong_collection():
    async def run():
        fake=FakeQdrant();store=KnowledgeVectorStore(Settings(_env_file=None),client=fake)
        await store.ensure_collection()
        assert set(fake.indexes)=={'workspace_id','knowledge_base_id','document_id'}
        job={**document('.txt'),'index_model':'mxbai-embed-large','index_job_id':'attempt'}
        chunks=[{'position':0,'text':'MX-200','metadata':{'workspace_id':'b'*32,'knowledge_base_id':'c'*32,'document_id':'a'*32}}]
        await store.upsert(job,chunks,[[0.1]*1024]);await store.upsert(job,chunks,[[0.1]*1024])
        assert len(fake.points)==1
        await store.delete('foreign','c'*32,'a'*32);assert len(fake.points)==1
        await store.delete('b'*32,'c'*32,'a'*32);assert not fake.points
        fake.get_collection=AsyncMock(return_value=SimpleNamespace(config=SimpleNamespace(params=SimpleNamespace(vectors=models.VectorParams(size=768,distance=models.Distance.COSINE)))))
        with pytest.raises(IndexingError,match='1024'):await store.ensure_collection()
    asyncio.run(run())


@pytest.fixture
def indexed_app(knowledge_app,monkeypatch):
    http,inspect,workspace,headers=knowledge_app
    fake=FakeQdrant()
    async def embed(**kwargs):
        assert kwargs['model']=='mxbai-embed-large' and kwargs['truncate'] is False
        return SimpleNamespace(embeddings=[[0.1]*1024 for text in kwargs['input']])
    sdk=SimpleNamespace(embed=AsyncMock(side_effect=embed))
    def vectors(settings,collection=None):return KnowledgeVectorStore(settings,collection,client=fake)
    def embeddings(settings,model=None):return OllamaEmbeddingProvider(settings,model,client=sdk)
    for target in ['app.modules.knowledge.index_processor.KnowledgeVectorStore','app.modules.knowledge.index_worker.KnowledgeVectorStore','app.modules.knowledge.service.KnowledgeVectorStore']:
        monkeypatch.setattr(target,vectors)
    monkeypatch.setattr('app.modules.knowledge.index_processor.OllamaEmbeddingProvider',embeddings)
    path,kb=create(knowledge_app)
    source=upload(knowledge_app,path,'manual.txt',('MX-200 ABC_42 technical specification. '*80).encode()).json()
    return knowledge_app,path,kb,source,fake,sdk


def trigger(context):
    app,path,_,source,_,_=context
    return app[0].post(path+'/documents/'+source['id']+'/index',headers=app[3])


@integration
def test_indexing_reindex_persistence_status_no_duplicates_and_document_delete(indexed_app):
    app,path,kb,source,fake,sdk=indexed_app;http,inspect,workspace,headers=app
    url=path+'/documents/'+source['id']+'/index'
    queued=trigger(indexed_app)
    assert queued.status_code==202 and queued.json()['status']=='processing'
    assert trigger(indexed_app).status_code==409
    assert http.delete(path,headers=headers).status_code==409
    assert http.delete(path+'/documents/'+source['id'],headers=headers).status_code==409
    async def run(db):assert await KnowledgeIndexWorker(db,http.app.state.settings).consume_one()
    inspect(run)
    status=http.get(url).json()
    assert status['status']=='indexed' and status['chunk_count']>1 and status['index_progress']==100
    assert status['index_started_at']<=status['index_finished_at'] and status['index_duration_seconds']>=0
    assert status['index_model']=='mxbai-embed-large' and len(fake.points)==status['chunk_count']
    assert all(point.payload['filename']=='manual.txt' for point in fake.points.values())
    ids=set(fake.points)
    assert trigger(indexed_app).status_code==202;inspect(run)
    assert set(fake.points)==ids
    assert http.delete(path+'/documents/'+source['id'],headers=headers).status_code==204
    assert not fake.points
    assert all(scope['workspace_id']==workspace and scope['knowledge_base_id']==kb['id'] for scope in fake.filters)


@integration
def test_partial_failure_cleanup_retry_restart_and_expired_claim(indexed_app):
    app,path,kb,source,fake,sdk=indexed_app;http,inspect,_,headers=app
    http.app.state.settings.knowledge_embedding_batch_size=1
    original=sdk.embed.side_effect
    calls=0
    async def fail_second(**kwargs):
        nonlocal calls
        calls+=1
        if calls==2:raise ConnectionError('PRIVATE')
        return await original(**kwargs)
    sdk.embed.side_effect=fail_second
    assert trigger(indexed_app).status_code==202
    async def run(db):await KnowledgeIndexWorker(db,http.app.state.settings).consume_one()
    inspect(run)
    url=path+'/documents/'+source['id']+'/index'
    failed=http.get(url).json()
    assert failed['status']=='failed' and failed['index_cleanup_pending'] and 'PRIVATE' not in failed['index_error']
    assert len(fake.points)==1 and calls==2
    assert trigger(indexed_app).status_code==409
    fake.fail_delete=True
    async def cleanup(db):
        await db.knowledge_documents.update_one({'_id':source['id']},{'$set':{'index_cleanup_after':utc_now()-timedelta(seconds=1),'index_lease_until':utc_now()-timedelta(seconds=1)}})
        await KnowledgeIndexWorker(db,http.app.state.settings).maintain()
    inspect(cleanup)
    assert trigger(indexed_app).status_code==409
    fake.fail_delete=False;inspect(cleanup)
    assert not fake.points and not http.get(url).json()['index_cleanup_pending']
    sdk.embed.side_effect=original
    assert trigger(indexed_app).status_code==202
    async def expire(db):
        repo=IndexRepository(db)
        claims=await asyncio.gather(repo.claim('a',30,3600),repo.claim('b',30,3600))
        jobs=[job for job in claims if job]
        assert len(jobs)==1
        job=jobs[0]
        await db.knowledge_documents.update_one({'_id':source['id']},{'$set':{'index_lease_until':utc_now()-timedelta(seconds=1)}})
        await KnowledgeIndexWorker(db,http.app.state.settings).maintain()
        assert not await repo.finish(job,99)
    inspect(expire)
    assert http.get(url).json()['status']=='failed'
    inspect(cleanup)
    assert trigger(indexed_app).status_code==202
    inspect(run)
    assert http.get(url).json()['status']=='indexed'


@integration
def test_index_ownership_csrf_and_base_delete_scopes(indexed_app):
    app,path,kb,source,fake,_=indexed_app;http,inspect,workspace,headers=app
    url=path+'/documents/'+source['id']+'/index'
    assert http.post(url,headers={**headers,'X-CSRF-Token':'wrong'}).status_code==403
    assert trigger(indexed_app).status_code==202
    async def run(db):await KnowledgeIndexWorker(db,http.app.state.settings).consume_one()
    inspect(run)
    foreign=login(http,'index-other@example.com')
    assert http.get(url).status_code==404 and http.post(url,headers=foreign).status_code==404
    http.cookies.clear();assert http.get(url).status_code==401
    # Restore owner via existing login, without changing real accounts.
    result=http.post('/auth/login',json={'email':'knowledge-owner@example.com','password':'Synthetic-password-42'},headers=HEADERS)
    owner={**HEADERS,'X-CSRF-Token':result.json()['csrf_token']}
    other_path,other=create((http,inspect,workspace,owner))
    other_doc=upload((http,inspect,workspace,owner),other_path).json()
    assert http.post(other_path+'/documents/'+other_doc['id']+'/index',headers=owner).status_code==202
    inspect(run);before=len(fake.points)
    fake.fail_delete=True
    assert http.delete(path,headers=owner).status_code==503
    assert http.get(path).json()['deleting'] is True
    fake.fail_delete=False
    assert http.delete(path,headers=owner).status_code==204
    assert 0<len(fake.points)<before and all(p.payload['knowledge_base_id']==other['id'] for p in fake.points.values())


@integration
def test_empty_pdf_transitions_to_failed(indexed_app):
    app,path,_,_,_,_=indexed_app;http,inspect,_,headers=app
    response=upload(app,path,'scan.pdf',pdf_bytes(['']))
    assert response.status_code==201
    url=path+'/documents/'+response.json()['id']+'/index'
    assert http.post(url,headers=headers).status_code==202
    async def run(db):await KnowledgeIndexWorker(db,http.app.state.settings).consume_one()
    inspect(run)
    status=http.get(url).json()
    assert status['status']=='failed' and 'OCR' in status['index_error']


def test_chunk_overlap_does_not_drop_technical_identifiers(tmp_path):
    text=' '.join(f'MX{i:04d}' for i in range(100))
    path=tmp_path/'manual.txt';path.write_text(text)
    chunks=extract_chunks(path,document('.txt'),128,32,10000,100)
    assert set(' '.join(chunk['text'] for chunk in chunks).split())==set(text.split())
    assert all(set(left['text'].split()) & set(right['text'].split()) for left,right in zip(chunks,chunks[1:]))


@pytest.mark.parametrize('failure',[IndexingError('Safe synthetic error'),RuntimeError('PRIVATE')])
def test_index_worker_sanitizes_failure_and_cancels_io_before_marking_failed(failure):
    from unittest.mock import AsyncMock
    settings=Settings(_env_file=None)
    events=[]
    async def handler(db,job,config,report):
        try:
            raise failure
        finally:
            events.append('handler stopped')
    worker=KnowledgeIndexWorker(SimpleNamespace(knowledge_documents=None,knowledge_bases=None),settings,handler)
    worker.repository=AsyncMock(spec=IndexRepository)
    async def fail(*args):
        assert events==['handler stopped']
    worker.repository.fail.side_effect=fail
    job={'_id':'synthetic'}
    asyncio.run(worker.execute(job))
    worker.repository.fail.assert_awaited_once()
    assert 'PRIVATE' not in worker.repository.fail.call_args.args[1]


def test_index_worker_timeout_and_shared_worker_fairness():
    from app.worker import run_workers
    async def timeout():
        settings=Settings(_env_file=None).model_copy(update={'knowledge_index_timeout_seconds':0.01})
        stopped=[]
        async def handler(db,job,config,report):
            try: await asyncio.Event().wait()
            finally: stopped.append(True)
        worker=KnowledgeIndexWorker(SimpleNamespace(knowledge_documents=None,knowledge_bases=None),settings,handler)
        worker.repository=AsyncMock(spec=IndexRepository)
        await worker.execute({'_id':'synthetic'})
        assert stopped==[True]
        assert 'время' in worker.repository.fail.call_args.args[1]
    asyncio.run(timeout())
    async def fair():
        stop=asyncio.Event();order=[]
        async def analysis():order.append('analysis');return True
        async def knowledge():order.append('knowledge');stop.set();return True
        await run_workers(stop,SimpleNamespace(consume_one=analysis,settings=Settings(_env_file=None)),SimpleNamespace(consume_one=knowledge))
        assert order==['analysis','knowledge']
    asyncio.run(fair())


def test_running_index_does_not_block_analysis_consumer():
    from app.worker import run_workers
    async def run():
        stop=asyncio.Event();index_started=asyncio.Event();release=asyncio.Event();seen=[]
        async def analysis():
            if index_started.is_set():
                seen.append('analysis while index running');stop.set();release.set()
            return False
        async def knowledge():
            index_started.set();await release.wait();return True
        config=Settings(_env_file=None,worker_poll_seconds=0.01)
        await asyncio.wait_for(run_workers(stop,SimpleNamespace(settings=config,consume_one=analysis),SimpleNamespace(consume_one=knowledge)),1)
        assert seen==['analysis while index running']
    asyncio.run(run())


def test_qdrant_bad_configuration_is_safe():
    with patch('app.infrastructure.vector_store.AsyncQdrantClient',side_effect=ValueError('PRIVATE')):
        with pytest.raises(IndexingError) as caught:
            KnowledgeVectorStore(Settings(_env_file=None))
    assert 'PRIVATE' not in str(caught.value) and 'Qdrant' in str(caught.value)
