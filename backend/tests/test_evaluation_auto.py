import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from app.config import Settings
from app.modules.knowledge.evaluation import __main__ as cli
from app.modules.knowledge.evaluation.auto import discover_base, auto_bindings, is_oilon_manual, save_bindings, DiscoveryError
from app.modules.knowledge.evaluation.models import load_dataset, DocumentBinding
from app.modules.knowledge.evaluation.runner import resolve_documents
from test_knowledge_evaluation import no_network, FakeKnowledge, DATASET, IDENTITIES

KEY='oilon-kp-250-280-t-manual'

class Collection:
    def __init__(self,rows):self.rows=rows;self.queries=[]
    def find(self,query,projection=None):
        self.queries.append(query)
        def matches(row):
            return all(row.get(key) in value['$in'] if isinstance(value,dict) else row.get(key)==value for key,value in query.items())
        rows=[{key:value for key,value in row.items() if projection is None or projection.get(key)} for row in self.rows if matches(row)]
        class Cursor:
            def limit(self,count):self.count=count;return self
            async def to_list(self):return rows[:self.count]
        return Cursor()
    async def find_one(self,query,projection=None):return next(iter(await self.find(query,projection).limit(1).to_list()),None)


def database():
    return SimpleNamespace(knowledge_bases=Collection([{'_id':'kb','workspace_id':'ws','name':'горелки','state':'active'}]),
        workspaces=Collection([{'_id':'ws','name':'Workspace','owner_id':'owner'}]),users=Collection([{'_id':'owner','email':'owner@example.invalid'}]))


def arguments(tmp_path,extra=()):
    return cli.parser().parse_args(['--auto','--knowledge-name','горелки','--reports-dir',str(tmp_path),*extra])


def service(tmp_path):
    fake=FakeKnowledge();fake.settings=Settings(_env_file=None)
    fake.require_base=AsyncMock(return_value={'_id':'kb','name':'горелки','state':'active'})
    pdf=tmp_path/'original.pdf';pdf.write_bytes(b'Synthetic original')
    fake.storage=SimpleNamespace(path=lambda *args:pdf)
    fake.document['status']='indexed'
    fake.repository.get_document=AsyncMock(return_value=fake.document)
    return fake


def test_discover_base_owner_is_from_workspace_and_existing_user(tmp_path):
    db=database();fake=service(tmp_path)
    base,workspace,owner=asyncio.run(discover_base(db,fake,arguments(tmp_path)))
    assert base['name']=='горелки' and (workspace,owner)==('ws','owner')
    fake.require_base.assert_awaited_once_with('ws','owner','kb')
    assert db.knowledge_bases.queries==[{'name':'горелки','state':'active'}]

@pytest.mark.parametrize('missing',['base','workspace','user'])
def test_missing_base_or_broken_owner_never_selects(tmp_path,missing):
    db=database();fake=service(tmp_path)
    getattr(db,{'base':'knowledge_bases','workspace':'workspaces','user':'users'}[missing]).rows=[]
    with pytest.raises(DiscoveryError):asyncio.run(discover_base(db,fake,arguments(tmp_path)))
    fake.require_base.assert_not_called()


def test_ambiguous_base_gives_actionable_choice_and_filters(tmp_path,monkeypatch):
    db=database();db.workspaces.rows.append({'_id':'otherws','name':'Other workspace','owner_id':'owner'})
    db.knowledge_bases.rows.append({'_id':'otherkb','workspace_id':'otherws','name':'горелки','state':'active'})
    with pytest.raises(DiscoveryError,match='--choose'):
        asyncio.run(discover_base(db,service(tmp_path),arguments(tmp_path)))
    result=asyncio.run(discover_base(db,service(tmp_path),arguments(tmp_path,['--workspace-name','Workspace','--owner-email','owner@example.invalid'])))
    assert result[0]['_id']=='kb'
    monkeypatch.setattr('builtins.input',lambda prompt:'1')
    assert asyncio.run(discover_base(db,service(tmp_path),arguments(tmp_path,['--choose'])))[0]['_id']=='otherkb'


def test_production_owner_check_is_not_bypassed(tmp_path):
    fake=service(tmp_path);fake.require_base=AsyncMock(side_effect=HTTPException(404,'Private'))
    with pytest.raises(HTTPException):asyncio.run(discover_base(database(),fake,arguments(tmp_path)))
    fake.repository.get_document.assert_not_called()

@pytest.mark.parametrize('text,match',[
 ('OILON Инструкция по эксплуатации\nKP-250 T\nKP-280 T',True),
 ('OILON Инструкция по эксплуатации RP-250 T KP-280 T',False),
 ('OILON Инструкция по эксплуатации KP-250 M KP-280 T',False),
 ('Other manufacturer Инструкция KP-250 T KP-280 T',False),
 ('OILON Product catalog KP-250 T KP-280 T',False),
])
def test_pdf_matching_uses_exact_models_manufacturer_and_manual_not_filename(tmp_path,monkeypatch,text,match):
    path=tmp_path/'unrelated-name.pdf';path.write_bytes(b'Synthetic')
    monkeypatch.setattr('pypdf.PdfReader',lambda stream:SimpleNamespace(is_encrypted=False,pages=[SimpleNamespace(extract_text=lambda:text)]))
    assert is_oilon_manual(path,1024) is match


def test_auto_binding_pins_sha_and_cached_run_does_not_rescan(tmp_path,monkeypatch):
    fake=service(tmp_path)
    calls=[]
    monkeypatch.setattr('app.modules.knowledge.evaluation.auto.is_oilon_manual',lambda *args:calls.append(args) or True)
    bindings,cache=asyncio.run(auto_bindings(fake,'ws','owner','kb',DATASET,arguments(tmp_path)))
    assert bindings[KEY].sha256==hashlib.sha256(b'Synthetic original').hexdigest() and len(calls)==1
    save_bindings(cache,bindings)
    fake.repository.searchable_documents.reset_mock()
    assert asyncio.run(auto_bindings(fake,'ws','owner','kb',DATASET,arguments(tmp_path)))[0]==bindings
    fake.repository.searchable_documents.assert_not_called()
    assert len(calls)==1


def test_no_indexed_documents_is_explicit(tmp_path):
    fake=service(tmp_path);fake.repository.searchable_documents=AsyncMock(return_value=[])
    with pytest.raises(DiscoveryError,match='индексированных PDF'):
        asyncio.run(auto_bindings(fake,'ws','owner','kb',DATASET,arguments(tmp_path)))


def test_ambiguous_documents_and_one_time_manual_selection(tmp_path,monkeypatch):
    fake=service(tmp_path)
    docs=[{**fake.document,'_id':'one','filename':'one.pdf'},{**fake.document,'_id':'two','filename':'two.pdf'}]
    fake.repository.searchable_documents=AsyncMock(return_value=docs)
    fake.repository.get_document=AsyncMock(side_effect=lambda ws,kb,id:next(doc for doc in docs if doc['_id']==id))
    monkeypatch.setattr('app.modules.knowledge.evaluation.auto.is_oilon_manual',lambda *args:True)
    with pytest.raises(DiscoveryError,match='--choose'):
        asyncio.run(auto_bindings(fake,'ws','owner','kb',DATASET,arguments(tmp_path)))
    monkeypatch.setattr('builtins.input',lambda prompt:'2')
    bindings,_=asyncio.run(auto_bindings(fake,'ws','owner','kb',DATASET,arguments(tmp_path,['--choose'])))
    assert bindings[KEY].filename=='two.pdf'
    # No automatic match: never silently select by a suggestive filename.
    monkeypatch.setattr('app.modules.knowledge.evaluation.auto.is_oilon_manual',lambda *args:False)
    with pytest.raises(DiscoveryError,match='не определена по содержимому'):
        asyncio.run(auto_bindings(fake,'ws','owner','kb',DATASET,arguments(tmp_path)))
    bindings,_=asyncio.run(auto_bindings(fake,'ws','owner','kb',DATASET,arguments(tmp_path,['--document-name','one.pdf'])))
    assert bindings[KEY].filename=='one.pdf'


def test_full_scoped_metadata_lookup_fixes_missing_extension_projection(tmp_path):
    fake=service(tmp_path)
    projected={key:value for key,value in fake.document.items() if key!='extension'}
    fake.repository.searchable_documents=AsyncMock(return_value=[projected])
    identities,_=asyncio.run(resolve_documents(fake,'ws','owner','kb',{KEY:DocumentBinding(filename='manual.pdf')},DATASET))
    assert identities==IDENTITIES
    fake.repository.get_document.assert_awaited_once_with('ws','kb','runtime-document')


def test_summary_distinguishes_retrieval_from_llm_and_question_status(capsys,tmp_path):
    report={'knowledge_base':'горелки','mode':'retrieval-only','metrics':{'questions':5,'errors':1,'retrieval_labeled_questions':3,'hit_at_5':2/3,'mrr_at_5':0.5},
        'results':[{'id':str(i),'error':error,'retrieval':{'eligible':eligible,'hit_at_5':hit}} for i,(error,eligible,hit) in enumerate([(None,True,1),(None,True,0),(None,False,None),({'code':'timeout'},True,0)])]}
    cli.print_summary(report,tmp_path/'report.json')
    output=capsys.readouterr().out
    for text in ['Knowledge Base: горелки','Mode: retrieval-only','Questions: 5','Reviewed retrieval questions: 3','Hit@5: 0.6667','MRR@5: 0.5000','0: PASS','1: FAIL','2: NOT_REVIEWED','3: ERROR','LLM answer not evaluated']:
        assert text in output


def test_auto_cli_saves_report_without_overwriting_and_legacy_still_works(tmp_path,monkeypatch):
    report={'knowledge_base':'горелки','mode':'retrieval-only','metrics':{'questions':5,'errors':0},'results':[]}
    runner=AsyncMock(return_value=report);monkeypatch.setattr(cli,'run',runner)
    path=tmp_path/'result.json'
    args=['--auto','--knowledge-name','горелки','--output',str(path)]
    assert cli.main(args)==0 and json.loads(path.read_text(encoding='utf-8'))==report
    assert cli.main(args)==2 and runner.call_count==1
    legacy=['--workspace-id','ws','--knowledge-id','kb','--owner-id','owner','--document-map','map.json','--output',str(tmp_path/'old.json')]
    assert cli.main(legacy)==0 and runner.call_count==2
    assert cli.parser().parse_args(args).mode=='retrieval-only'


def test_auto_run_wires_existing_runner_with_discovered_scope_and_durable_pin(tmp_path,monkeypatch):
    db=database();fake=service(tmp_path)
    class Client:
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
        def __getitem__(self,key):return db
    monkeypatch.setattr(cli,'AsyncMongoClient',lambda *args,**kwargs:Client())
    monkeypatch.setattr(cli,'KnowledgeRepository',lambda db:fake.repository)
    monkeypatch.setattr(cli,'WorkspaceRepository',lambda db:None)
    monkeypatch.setattr(cli,'KnowledgeService',lambda *args:fake)
    monkeypatch.setattr('app.modules.knowledge.evaluation.auto.is_oilon_manual',lambda *args:True)
    evaluate=AsyncMock(return_value={'metrics':{'questions':5,'errors':0}});monkeypatch.setattr(cli,'evaluate',evaluate)
    result=asyncio.run(cli.run(arguments(tmp_path)))
    assert result['knowledge_base']=='горелки' and result['documents'][KEY]['checksum_pinned']
    call=evaluate.await_args
    assert call.args[3:6]==('ws','owner','kb') and call.kwargs['mode']=='retrieval-only'
    assert len(list((tmp_path/'.document-bindings').glob('*.json')))==1


def test_identical_pdf_duplicates_are_not_randomly_chosen(tmp_path,monkeypatch):
    fake=service(tmp_path)
    rows=[{**fake.document,'_id':identifier} for identifier in ('first','second')]
    fake.repository.searchable_documents=AsyncMock(return_value=rows)
    fake.repository.get_document=AsyncMock(side_effect=lambda ws,kb,id:next(row for row in rows if row['_id']==id))
    monkeypatch.setattr('app.modules.knowledge.evaluation.auto.is_oilon_manual',lambda *args:True)
    with pytest.raises(DiscoveryError,match='дубликаты PDF'):
        asyncio.run(auto_bindings(fake,'ws','owner','kb',DATASET,arguments(tmp_path,['--choose'])))


def test_corrupt_pin_has_actionable_error_without_raw_json(tmp_path,monkeypatch):
    fake=service(tmp_path)
    monkeypatch.setattr('app.modules.knowledge.evaluation.auto.is_oilon_manual',lambda *args:True)
    _,cache=asyncio.run(auto_bindings(fake,'ws','owner','kb',DATASET,arguments(tmp_path)))
    cache.parent.mkdir(parents=True);cache.write_text('PRIVATE invalid JSON',encoding='utf-8')
    with pytest.raises(DiscoveryError,match='--choose') as caught:
        asyncio.run(auto_bindings(fake,'ws','owner','kb',DATASET,arguments(tmp_path)))
    assert 'PRIVATE' not in str(caught.value)


def test_explicit_legacy_run_uses_original_mapping_and_runner(tmp_path,monkeypatch):
    fake=service(tmp_path)
    class Client:
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
        def __getitem__(self,key):return database()
    monkeypatch.setattr(cli,'AsyncMongoClient',lambda *a,**k:Client())
    monkeypatch.setattr(cli,'KnowledgeRepository',lambda db:fake.repository)
    monkeypatch.setattr(cli,'WorkspaceRepository',lambda db:None)
    monkeypatch.setattr(cli,'KnowledgeService',lambda *a:fake)
    monkeypatch.setattr(cli,'discover_base',AsyncMock(side_effect=AssertionError('No automatic discovery for legacy CLI')))
    evaluate=AsyncMock(return_value={'metrics':{'questions':5,'errors':0}});monkeypatch.setattr(cli,'evaluate',evaluate)
    mapping=tmp_path/'map.json';mapping.write_text(json.dumps({KEY:{'filename':'manual.pdf'}}),encoding='utf-8')
    args=cli.parser().parse_args(['--workspace-id','ws','--knowledge-id','kb','--owner-id','owner','--document-map',str(mapping)])
    report=asyncio.run(cli.run(args))
    assert report['knowledge_base']=='горелки' and not report['documents'][KEY]['checksum_pinned']
    assert evaluate.await_args.args[3:6]==('ws','owner','kb')


def test_changed_cached_pdf_checksum_never_runs_evaluation(tmp_path,monkeypatch):
    fake=service(tmp_path)
    class Client:
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
        def __getitem__(self,key):return database()
    monkeypatch.setattr(cli,'AsyncMongoClient',lambda *a,**k:Client())
    monkeypatch.setattr(cli,'KnowledgeRepository',lambda db:fake.repository)
    monkeypatch.setattr(cli,'WorkspaceRepository',lambda db:None)
    monkeypatch.setattr(cli,'KnowledgeService',lambda *a:fake)
    monkeypatch.setattr('app.modules.knowledge.evaluation.auto.is_oilon_manual',lambda *args:True)
    bindings,cache=asyncio.run(auto_bindings(fake,'ws','owner','kb',DATASET,arguments(tmp_path)))
    save_bindings(cache,bindings)
    fake.storage.path().write_bytes(b'Different revision')
    evaluate=AsyncMock();monkeypatch.setattr(cli,'evaluate',evaluate)
    with pytest.raises(DiscoveryError,match='SHA-256 не подменён'):
        asyncio.run(cli.run(arguments(tmp_path)))
    evaluate.assert_not_called()


def test_rag_summary_labels_answer_checks_separately(capsys,tmp_path):
    report={'mode':'rag','metrics':{'questions':2,'errors':0},'results':[
        {'id':'reviewed','error':None,'answer_evaluation':{'reviewed':True,'passed':True}},
        {'id':'pending','error':None,'answer_evaluation':{'reviewed':False,'passed':True}}]}
    cli.print_summary(report,tmp_path/'report.json')
    output=capsys.readouterr().out
    assert 'reviewed: PASS [RAG deterministic checks; not factual verification]' in output
    assert 'pending: NOT_REVIEWED' in output and 'LLM answer not evaluated' not in output
