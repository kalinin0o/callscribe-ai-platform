import asyncio
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import os
from threading import Event
from unittest.mock import AsyncMock, patch
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

import pytest
from fastapi.testclient import TestClient
from pymongo import AsyncMongoClient
from app.config import Settings
from app.main import create_app
from app.modules.knowledge.repository import KnowledgeRepository
from app.modules.knowledge.storage import KnowledgeStorage, InvalidDocument, validate_document

HEADERS = {"Origin": "http://127.0.0.1:5174", "X-CSRF-Protection": "1"}
integration = pytest.mark.skipif(os.getenv("CALLSCRIBE_RUN_INTEGRATION") != "1", reason="MongoDB opt-in")


def docx(extra=None):
    result = BytesIO()
    with ZipFile(result, 'w', ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body/></w:document>')
        if extra: archive.writestr(*extra)
    return result.getvalue()


def login(http, email):
    http.cookies.clear()
    data = {"email": email, "password": "Synthetic-password-42"}
    assert http.post('/auth/register', json=data, headers=HEADERS).status_code == 201
    response = http.post('/auth/login', json=data, headers=HEADERS)
    assert response.status_code == 200
    return {**HEADERS, "X-CSRF-Token": response.json()['csrf_token']}


@pytest.fixture
def knowledge_app(tmp_path):
    name = 'callscribe_knowledge_test_' + uuid4().hex
    settings = Settings(mongodb_database=name, storage_root=tmp_path/'excel', knowledge_storage_root=tmp_path/'knowledge')
    async def action(function):
        async with AsyncMongoClient(settings.mongodb_uri.get_secret_value(), tz_aware=True) as client:
            return await function(client[name])
    try:
        with TestClient(create_app(settings)) as http:
            headers = login(http, 'knowledge-owner@example.com')
            workspace = http.post('/workspaces', json={'name':'Knowledge workspace'}, headers=headers).json()['id']
            yield http, lambda function: asyncio.run(action(function)), workspace, headers
    finally:
        async def cleanup(db):
            assert db.name == name and name.startswith('callscribe_knowledge_test_')
            for collection in ('users','sessions','workspaces','knowledge_bases','knowledge_documents','files','dialogues','utterances','analyses','analysis_results'):
                await db[collection].delete_many({})
        asyncio.run(action(cleanup))


def create(context):
    http, _, workspace, headers = context
    base = f'/workspaces/{workspace}/knowledge-bases'
    response = http.post(base, json={'name':'  Synthetic KB  ','description':'Description'}, headers=headers)
    assert response.status_code == 201
    return base+'/'+response.json()['id'], response.json()


def upload(context, path, name='synthetic.txt', content=b'Synthetic text\nSecond line'):
    return context[0].post(path+'/documents', files={'file':(name,content,'application/octet-stream')}, headers=context[3])


@integration
def test_base_crud_validation_dates_and_workspace_reservation(knowledge_app):
    http, inspect, workspace, headers = knowledge_app
    path, created = create(knowledge_app)
    assert created['name'] == 'Synthetic KB' and created['description'] == 'Description'
    assert created['created_at'] == created['updated_at'] and not created['deleting']
    assert not {'_id','owner_id','active_operations','state'}.intersection(created)
    assert http.get(path).json() == created
    listing = http.get(f'/workspaces/{workspace}/knowledge-bases?limit=1').json()
    assert listing['total'] == 1 and len(listing['items']) == 1
    for body in ({'name':''},{'name':' '*3},{'name':'x'*121},{'name':'ok','description':'x'*2001},{'name':'ok','owner_id':'bad'}):
        assert http.post(f'/workspaces/{workspace}/knowledge-bases',json=body,headers=headers).status_code == 422
    for body in ({}, {'name':None}, {'description':None}, {'name':' '}):
        assert http.patch(path,json=body,headers=headers).status_code == 422
    edited = http.patch(path,json={'description':'New description'},headers=headers).json()
    assert edited['name'] == created['name'] and edited['description'] == 'New description'
    assert edited['updated_at'] >= created['created_at']
    assert http.patch(path,json={'name':' Renamed '},headers=headers).json()['name'] == 'Renamed'
    assert http.delete(f'/workspaces/{workspace}',headers=headers).status_code == 409
    assert http.delete(path,headers=headers).status_code == 204
    assert http.get(path).status_code == 404
    assert inspect(lambda db: db.knowledge_bases.count_documents({})) == 0
    assert http.delete(f'/workspaces/{workspace}',headers=headers).status_code == 204


@integration
@pytest.mark.parametrize('filename,content,content_type', [('sample.txt', b'UTF-8 text\nNext line', 'text/plain'),
    ('sample.md', '# Test\nСинтетический текст'.encode(), 'text/markdown'),
    ('sample.pdf', b'%PDF-1.7\n1 0 obj <</Type /Catalog>> endobj\n%%EOF', 'application/pdf'),
    ('sample.docx', docx(), 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')])
def test_document_formats_metadata_and_originals(knowledge_app, filename, content, content_type):
    http, inspect, workspace, headers = knowledge_app
    path, kb = create(knowledge_app)
    response = upload(knowledge_app,path,filename,content)
    assert response.status_code == 201
    document = response.json()
    assert document['status'] == 'uploaded' and document['content_type'] == content_type and document['size'] == len(content)
    assert document['workspace_id'] == workspace and document['knowledge_base_id'] == kb['id']
    assert not {'_id','storage_state','extension','content','text'}.intersection(document)
    root = http.app.state.settings.knowledge_storage_root
    files = list(root.rglob('*.*'))
    assert len(files) == 1 and files[0].read_bytes() == content
    assert files[0].name.startswith(document['id']) and filename not in str(files[0])
    stored = inspect(lambda db: db.knowledge_documents.find_one({'_id':document['id']}))
    assert set(stored) == {'_id','workspace_id','knowledge_base_id','filename','extension','content_type','size','status','storage_state','created_at'}
    assert http.get(path+'/documents?offset=0&limit=1').json()['items'] == [document]
    assert http.delete(path+'/documents/'+document['id'],headers=headers).status_code == 204
    assert not files[0].exists()
    assert http.get(path+'/documents').json()['total'] == 0
    assert http.delete(path,headers=headers).status_code == 204


@integration
@pytest.mark.parametrize('filename,content', [('bad.exe',b'MZ'),('bad.xlsx',b'PK'),('bad.pdf',b'not a pdf'),
    ('bad.docx',b'not a zip'),('empty.txt',b''),('blank.md',b'  '),('binary.txt',b'\x00\xff'),
    ('bad.docx',docx(('../escape.txt','bad')))])
def test_invalid_uploads_leave_no_metadata_files_or_reservations(knowledge_app,filename,content):
    http, inspect, _, _ = knowledge_app
    path, kb = create(knowledge_app)
    assert upload(knowledge_app,path,filename,content).status_code == 422
    assert http.get(path+'/documents').json()['total'] == 0
    assert inspect(lambda db: db.knowledge_documents.count_documents({})) == 0
    assert inspect(lambda db: db.knowledge_bases.find_one({'_id':kb['id']}))['active_operations'] == []
    assert not list(http.app.state.settings.knowledge_storage_root.rglob('*.*'))


@integration
def test_size_limit_safe_filename_and_cascade_leaves_other_base_intact(knowledge_app):
    http, inspect, _, headers = knowledge_app
    path, kb = create(knowledge_app)
    other, _ = create(knowledge_app)
    http.app.state.settings.max_upload_bytes = 4
    assert upload(knowledge_app,path,'large.txt',b'12345').status_code == 413
    http.app.state.settings.max_upload_bytes = 10485760
    response = upload(knowledge_app,path,'../../unsafe.txt')
    assert response.status_code == 201 and response.json()['filename'] == 'unsafe.txt'
    assert upload(knowledge_app,path,'other.md',b'# Another').status_code == 201
    preserved = upload(knowledge_app,other).json()
    assert http.delete(path,headers=headers).status_code == 204
    assert http.get(path).status_code == 404
    assert inspect(lambda db: db.knowledge_documents.count_documents({'knowledge_base_id':kb['id']})) == 0
    assert http.get(other+'/documents').json()['items'] == [preserved]
    assert len(list(http.app.state.settings.knowledge_storage_root.rglob('*.*'))) == 1


@integration
def test_owner_workspace_document_isolation_anonymous_and_csrf(knowledge_app):
    http, _, workspace, headers = knowledge_app
    path, kb = create(knowledge_app)
    document = upload(knowledge_app,path).json()
    docpath = path+'/documents/'+document['id']
    bad = {**headers,'X-CSRF-Token':'wrong'}
    assert http.post(f'/workspaces/{workspace}/knowledge-bases',json={'name':'New'},headers=bad).status_code == 403
    assert http.patch(path,json={'name':'Other'},headers=bad).status_code == 403
    assert http.delete(path,headers=bad).status_code == 403
    assert http.post(path+'/documents',files={'file':('file.txt',b'text')},headers=bad).status_code == 403
    assert http.delete(docpath,headers=bad).status_code == 403
    other_workspace = http.post('/workspaces',json={'name':'Other'},headers=headers).json()['id']
    wrongpath = path.replace(workspace,other_workspace)
    assert http.get(wrongpath).status_code == 404
    assert http.get(wrongpath+'/documents').status_code == 404
    assert http.delete(wrongpath+'/documents/'+document['id'],headers=headers).status_code == 404
    otherpath, _ = create(knowledge_app)
    assert http.delete(otherpath+'/documents/'+document['id'],headers=headers).status_code == 404
    foreign = login(http,'knowledge-other@example.com')
    for target in (path,path+'/documents'):
        assert http.get(target).status_code == 404
    assert http.patch(path,json={'name':'Stolen'},headers=foreign).status_code == 404
    assert http.delete(path,headers=foreign).status_code == 404
    assert http.delete(docpath,headers=foreign).status_code == 404
    assert http.post(path+'/documents',files={'file':('file.txt',b'text')},headers=foreign).status_code == 404
    http.cookies.clear()
    assert http.get(path).status_code == 401
    assert http.get(path+'/documents').status_code == 401
    assert http.delete(docpath,headers=HEADERS).status_code == 401


@integration
@pytest.mark.parametrize('stage', ['open','begin','publish'])
def test_upload_failure_compensates(knowledge_app,stage):
    http, inspect, _, _ = knowledge_app
    path, _ = create(knowledge_app)
    original = KnowledgeRepository.begin_document
    async def begin_then_fail(self,document):
        await original(self,document)
        raise OSError('Synthetic Mongo failure')
    patches = {'open':patch.object(KnowledgeStorage,'open_new',side_effect=OSError('Synthetic disk failure')),
        'begin':patch.object(KnowledgeRepository,'begin_document',begin_then_fail),
        'publish':patch.object(KnowledgeRepository,'publish_document',new=AsyncMock(side_effect=OSError('Synthetic publish failure')))}
    with patches[stage], pytest.raises(OSError):
        upload(knowledge_app,path)
    assert inspect(lambda db: db.knowledge_documents.count_documents({})) == 0
    assert http.get(path+'/documents').json()['total'] == 0
    assert not list(http.app.state.settings.knowledge_storage_root.rglob('*.*'))


@integration
def test_parallel_uploads_block_base_delete_then_cascade(knowledge_app):
    http, _, _, headers = knowledge_app
    path, _ = create(knowledge_app)
    entered, release = Event(), Event()
    def validate(*args):
        entered.set(); assert release.wait(5); return validate_document(*args)
    with patch('app.modules.knowledge.service.validate_document',validate), ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(upload,knowledge_app,path,'file'+str(i)+'.txt',b'Synthetic text') for i in range(2)]
        try:
            assert entered.wait(5)
            assert http.delete(path,headers=headers).status_code == 409
        finally:
            release.set()
        documents = [future.result(timeout=5).json() for future in futures]
    assert len({document['id'] for document in documents}) == 2
    assert http.get(path+'/documents').json()['total'] == 2
    assert http.delete(path,headers=headers).status_code == 204
    assert not list(http.app.state.settings.knowledge_storage_root.rglob('*.*'))


@integration
def test_failed_cascade_can_be_retried_without_data_outside_base(knowledge_app):
    http, _, _, headers = knowledge_app
    path, _ = create(knowledge_app)
    assert upload(knowledge_app,path).status_code == 201
    with patch.object(KnowledgeStorage,'remove',side_effect=OSError('Synthetic failure')), pytest.raises(OSError):
        http.delete(path,headers=headers)
    assert http.get(path).json()['deleting'] is True
    assert upload(knowledge_app,path).status_code == 409
    assert http.delete(path,headers=headers).status_code == 204


def test_storage_paths_and_docx_resource_limits(tmp_path):
    storage = KnowledgeStorage(tmp_path)
    valid = 'a'*32
    for ids in [('../escape',valid,valid,'.txt'),(valid,valid,'bad','.txt'),(valid,valid,valid,'.exe')]:
        with pytest.raises(ValueError): storage.path(*ids)
    path = tmp_path/'bomb.docx';path.write_bytes(docx(('word/large.xml','x'*10000)))
    with pytest.raises(InvalidDocument): validate_document(path,'.docx',1000)


@integration
def test_multipart_body_limit_and_missing_resources(knowledge_app):
    http, _, workspace, headers = knowledge_app
    path, _ = create(knowledge_app)
    assert http.post(path+'/documents', content=b'x' * (http.app.state.settings.max_upload_bytes + 65537),
        headers={**headers, 'Content-Type':'multipart/form-data; boundary=test'}).status_code == 413
    assert http.get(f'/workspaces/{workspace}/knowledge-bases/missing').status_code == 404
    assert http.delete(path+'/documents/missing', headers=headers).status_code == 404
    assert http.get(path+'/documents?limit=101').status_code == 422


def test_docx_rejects_dtd(tmp_path):
    path = tmp_path/'unsafe.docx'
    with ZipFile(path,'w') as archive:
        archive.writestr('[Content_Types].xml','<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        archive.writestr('word/document.xml','<!DOCTYPE document><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"/>')
    with pytest.raises(InvalidDocument): validate_document(path,'.docx',65536)


def test_knowledge_multipart_limit_with_chunked_body():
    from fastapi import FastAPI, UploadFile, File
    from app.infrastructure.upload_limit import UploadLimitMiddleware
    app = FastAPI()
    app.add_middleware(UploadLimitMiddleware, max_bytes=256)
    url = '/workspaces/example/knowledge-bases/example/documents'
    @app.post(url)
    async def receive(file: UploadFile = File(...)):
        return {'size':len(await file.read())}
    body = b'--boundary\r\nContent-Disposition: form-data; name="file"; filename="test.txt"\r\n\r\n' + b'x'*512 + b'\r\n--boundary--\r\n'
    with TestClient(app) as http:
        assert http.post(url, content=iter([body[:100],body[100:]]),headers={'Content-Type':'multipart/form-data; boundary=boundary'}).status_code == 413
