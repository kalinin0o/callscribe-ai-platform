import asyncio
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import httpx2
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.config import Settings
from app.infrastructure.llm import LLMProviderError
from app.modules.knowledge.schemas import KnowledgeSearchHit, KnowledgeSearchResponse, RAGDecision, RAGResponse, RAGSource
from app.modules.knowledge.evaluation.models import Dataset, DocumentBinding, load_bindings, load_dataset
from app.modules.knowledge.evaluation.scoring import normalize, contains, retrieval_score, answer_score, aggregate
from app.modules.knowledge.evaluation.runner import evaluate, resolve_documents, safe_error
from app.modules.knowledge.evaluation import __main__ as cli

@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    for module in (httpx,httpx2):
        monkeypatch.setattr(module.AsyncHTTPTransport,'handle_async_request',AsyncMock(side_effect=AssertionError('No network')))
        monkeypatch.setattr(module.HTTPTransport,'handle_request',lambda *a,**k: (_ for _ in ()).throw(AssertionError('No network')))

DATASET=load_dataset()
KEY='oilon-kp-250-280-t-manual'
IDENTITIES={'runtime-document':KEY}

def hit(rank=1,document='runtime-document',page=7,text='PRIVATE document text'):
    return KnowledgeSearchHit(document_id=document,filename='manual.pdf',page_number=page,text=text,score=0.8,chunk_id=f'chunk-{rank}')

def response(answer='Мощность горелки 650–3200 кВт.',page=7,document='runtime-document',insufficient=False):
    return RAGResponse(answer=answer,insufficient_context=insufficient,sources=[] if insufficient else [
        RAGSource(source_id='S1',document_id=document,filename='manual.pdf',page_number=page,chunk_id='chunk-1',text='PRIVATE source')])

@pytest.mark.parametrize('value',['650 — 3200 кВт','650–3200kW','650 - 3 200 КИЛОВАТТ','650‑3200 кВт','650−3200 KW'])
def test_ranges_spaces_hyphens_and_units(value):
    assert normalize(value)=='650-3200 квт'
    assert contains(value,'650–3200 кВт')

@pytest.mark.parametrize('value',['7,5 кВт','7.5kW','7,5 КИЛОВАТТА','7.5 КВТ'])
def test_decimal_units(value):assert normalize(value)=='7.5 квт'

@pytest.mark.parametrize('value',['1650–3200 кВт','650–32000 кВт','17,5 кВт','7,55 кВт','-7,5 кВт','650–7,5 кВт'])
def test_number_boundaries_reject_false_values(value):
    assert not contains(value,'650–3200 кВт') and not contains(value,'7,5 кВт')

def test_dataset_has_five_portable_cases_and_honest_partial_labels():
    assert len(DATASET.cases)==5
    assert [case.expected_page for case in DATASET.cases]==[7,7,None,7,None]
    assert sum(case.reviewed for case in DATASET.cases)==3
    assert DATASET.cases[-1].should_abstain and not DATASET.cases[-1].reviewed
    assert all(case.expected_document_id in {KEY,None} for case in DATASET.cases)
    assert DATASET.page_convention=='physical_pdf_1_based'

@pytest.mark.parametrize('change',['duplicate','empty_question','invalid_page','extra','invalid_abstention','empty_term'])
def test_invalid_dataset_rejected(tmp_path,change):
    data=DATASET.model_dump()
    if change=='duplicate':data['cases'].append(data['cases'][0])
    if change=='empty_question':data['cases'][0]['question']=' '
    if change=='invalid_page':data['cases'][0]['expected_page']=0
    if change=='extra':data['cases'][0]['chunk_id']='unstable'
    if change=='invalid_abstention':data['cases'][-1]['expected_page']=7
    if change=='empty_term':data['cases'][0]['expected_terms']=[' ']
    path=tmp_path/'dataset.json';path.write_text(json.dumps(data),encoding='utf-8')
    with pytest.raises(ValidationError):load_dataset(path)

def test_mapping_is_explicit_no_paths_and_checksum_validation(tmp_path):
    path=tmp_path/'map.json';path.write_text(json.dumps({KEY:{'filename':'manual.pdf'}}),encoding='utf-8')
    assert load_bindings(path)[KEY].filename=='manual.pdf'
    for name in ['../manual.pdf','C:\\manual.pdf']:
        with pytest.raises(ValidationError):DocumentBinding(filename=name)
    with pytest.raises(ValidationError):DocumentBinding(filename='manual.pdf',sha256='bad')

def test_retrieval_metrics_use_document_page_not_keywords():
    case=DATASET.cases[0]
    hits=[hit(1,document='foreign'),hit(2,page=8),hit(3,text='no keywords'),hit(4)]
    score=retrieval_score(case,hits,IDENTITIES)
    assert score=={'eligible':True,'hit_at_5':1,'recall_at_5':1,'reciprocal_rank_at_5':1/3,'relevant_chunks_at_5':2,'first_relevant_rank':3}
    missing=retrieval_score(case,[hit(1,page=8,text='650–3200 кВт')],IDENTITIES)
    assert missing['hit_at_5']==0 and missing['first_relevant_rank'] is None
    assert retrieval_score(case,[hit(i,document='foreign') for i in range(1,6)]+[hit(6)],IDENTITIES)['hit_at_5']==0
    assert retrieval_score(DATASET.cases[2],hits,IDENTITIES)['eligible'] is False
    assert retrieval_score(DATASET.cases[4],hits,IDENTITIES)['eligible'] is False

def test_aggregation_includes_misses_errors_and_conditional_rank():
    results=[]
    for hits,error in [([hit(1,document='foreign'),hit(2)],None),([],{'code':'timeout'})]:
        results.append({'retrieval':retrieval_score(DATASET.cases[0],hits,IDENTITIES),'error':error,'answer_evaluation':None})
    score=aggregate(results)
    assert score['hit_at_5']==score['recall_at_5']==0.5 and score['mrr_at_5']==0.25
    assert score['mean_first_relevant_rank_on_hits']==2 and score['errors']==1
    assert aggregate([])['mrr_at_5'] is None

@pytest.mark.parametrize('answer,passed',[
 ('Мощность горелки 650–3200 кВт.',True),
 ('Мощность горелки 7,5 кВт.',False),
 ('Мощность горелки 7,5 кВт; мощность двигателя 650–3200 кВт.',False),
 ('Мощность горелки: 7,5 кВт; мощность двигателя: 650–3200 кВт.',False),
 ('Мощность горелки 650–3200 кВт, двигателя 7,5 кВт.',True),
 ('Мощность двигателя 650–3200 кВт.',False),
])
def test_answer_burner_vs_motor(answer,passed):
    assert answer_score(DATASET.cases[0],response(answer),IDENTITIES)['passed'] is passed

@pytest.mark.parametrize('answer,passed',[
 ('Мощность электродвигателя горелки KP-250 T — 7,5 кВт.',True),
 ('Мощность электродвигателя 650–3200 кВт; горелки 7,5 кВт.',False),
 ('7.5 kW',True),
])
def test_motor_rating_and_correct_subordinate_subject(answer,passed):
    assert answer_score(DATASET.cases[3],response(answer),IDENTITIES)['passed'] is passed

def test_correct_terms_alone_do_not_pass_wrong_source_or_abstention():
    case=DATASET.cases[0]
    assert not answer_score(case,response(page=8),IDENTITIES)['passed']
    assert not answer_score(case,response(document='foreign'),IDENTITIES)['passed']
    assert not answer_score(case,response(insufficient=True),IDENTITIES)['passed']
    fuel=answer_score(DATASET.cases[2],response('Лёгкое дизельное топливо'),IDENTITIES)
    assert fuel['passed'] and not fuel['source_label_complete'] and not fuel['reviewed']

def test_abstention_checks_flag_refusal_and_no_claims_or_citations():
    case=DATASET.cases[-1]
    assert answer_score(case,response('Информация не найдена в источниках.',insufficient=True),IDENTITIES)['passed']
    for value in [response('Информация не найдена'),response('Мощность 7,5 кВт',insufficient=True),response('Да',insufficient=True)]:
        assert not answer_score(case,value,IDENTITIES)['passed']

class FakeKnowledge:
    def __init__(self,hits=None,error=None):
        self.calls=0;self.hits=hits if hits is not None else [hit()];self.error=error
        self.document={'_id':'runtime-document','filename':'manual.pdf','extension':'.pdf','index_job_id':'generation',
            'index_collection':'collection','index_model':'mxbai-embed-large'}
        self.repository=SimpleNamespace(searchable_documents=AsyncMock(side_effect=lambda *args:[self.document]))
    async def require_base(self,*args):return {'state':'active'}
    async def search(self,workspace,owner,knowledge,data):
        self.calls+=1
        assert (workspace,owner,knowledge)==('ws','owner','kb') and data.top_k==5
        if self.error:raise self.error
        return KnowledgeSearchResponse(query=data.query,top_k=5,items=self.hits)

@pytest.mark.parametrize('mode',['retrieval-only','rag'])
def test_runner_defaults_and_one_search_per_case_safe_report(monkeypatch,mode):
    class Chain:
        async def answer(self,query,sources,limited=False):
            return RAGDecision(answer='Мощность горелки 650–3200 кВт.',source_ids=[sources[0].source_id],insufficient_context=False)
        async def close(self):pass
    factory=AsyncMock(side_effect=AssertionError('Default mode must not generate'))
    monkeypatch.setattr('app.modules.knowledge.rag.OllamaRAGChain',lambda settings:Chain())
    service=FakeKnowledge()
    kwargs={'rag_factory':factory} if mode=='retrieval-only' else {'mode':mode}
    report=asyncio.run(evaluate(service,Settings(_env_file=None),Dataset(**{**DATASET.model_dump(),'cases':[DATASET.cases[0]]}),
        'ws','owner','kb',IDENTITIES,**kwargs))
    assert service.calls==1 and report['metrics']['hit_at_5']==1
    assert report['mode']==mode and report['models']['llm']==('qwen2.5:7b' if mode=='rag' else None)
    assert ('answer' in report['results'][0])==(mode=='rag')
    assert 'PRIVATE' not in json.dumps(report) and 'runtime-document' not in json.dumps(report) and 'chunk-1' not in json.dumps(report)
    assert factory.call_count==0

@pytest.mark.parametrize('error',[TimeoutError('SECRET'),HTTPException(503,'SECRET'),LLMProviderError('invalid_response','SECRET'),ValueError('SECRET')])
def test_errors_continue_and_never_serialize_raw_messages(error):
    report=asyncio.run(evaluate(FakeKnowledge(error=error),Settings(_env_file=None),DATASET,'ws','owner','kb',IDENTITIES))
    assert report['metrics']['errors']==5 and report['metrics']['hit_at_5']==0
    assert 'SECRET' not in json.dumps(report)
    assert len(report['results'])==5

def test_rag_generation_timeout_preserves_retrieval_metrics():
    class SlowRAG:
        def __init__(self,service,settings):self.service=service
        async def ask(self,*args):
            await self.service.search(*args)
            await asyncio.Event().wait()
    config=Settings(_env_file=None,rag_request_timeout_seconds=0.01)
    single=Dataset(**{**DATASET.model_dump(),'cases':[DATASET.cases[0]]})
    report=asyncio.run(evaluate(FakeKnowledge(),config,single,'ws','owner','kb',IDENTITIES,mode='rag',rag_factory=SlowRAG))
    assert report['metrics']['hit_at_5']==1 and report['metrics']['errors']==1
    assert report['results'][0]['error']['code']=='timeout'
    assert report['metrics']['reviewed_answer_check_pass_rate']==0

@pytest.mark.parametrize('failure',['owner','missing','ambiguous','checksum','success'])
def test_document_resolution_owner_scope_and_content_fingerprint(tmp_path,failure):
    service=FakeKnowledge();path=tmp_path/'original.pdf';path.write_bytes(b'Synthetic PDF')
    service.storage=SimpleNamespace(path=lambda *args:path)
    sha=hashlib.sha256(path.read_bytes()).hexdigest()
    bindings={KEY:DocumentBinding(filename='manual.pdf',sha256='0'*64 if failure=='checksum' else sha)}
    if failure=='owner':service.require_base=AsyncMock(side_effect=HTTPException(404,'Private'))
    if failure=='missing':service.repository.searchable_documents=AsyncMock(return_value=[])
    if failure=='ambiguous':service.repository.searchable_documents=AsyncMock(return_value=[service.document,service.document])
    if failure=='success':
        identities,provenance=asyncio.run(resolve_documents(service,'ws','owner','kb',bindings,DATASET))
        assert identities==IDENTITIES and provenance[KEY]['sha256']==sha
        assert 'runtime-document' not in json.dumps(provenance)
    else:
        with pytest.raises((ValueError,HTTPException)):asyncio.run(resolve_documents(service,'ws','owner','kb',bindings,DATASET))
        if failure=='owner':service.repository.searchable_documents.assert_not_called()

def test_cli_default_explicit_rag_and_json_file_no_overwrite(tmp_path,monkeypatch):
    arguments=['--workspace-id','ws','--owner-id','owner','--knowledge-id','kb','--document-map',str(tmp_path/'map.json')]
    assert cli.parser().parse_args(arguments).mode=='retrieval-only'
    assert cli.parser().parse_args(arguments+['--mode','rag']).mode=='rag'
    report={'metrics':{'questions':5,'errors':0},'mode':'retrieval-only'}
    runner=AsyncMock(return_value=report);monkeypatch.setattr(cli,'run',runner)
    output=tmp_path/'report.json'
    assert cli.main(arguments+['--output',str(output)])==0
    assert json.loads(output.read_text(encoding='utf-8'))==report
    assert cli.main(arguments+['--output',str(output)])==2
    assert json.loads(output.read_text(encoding='utf-8'))==report


def test_rag_with_no_hits_does_not_generate(monkeypatch):
    factory=AsyncMock(side_effect=AssertionError('No generation without hits'))
    monkeypatch.setattr('app.modules.knowledge.rag.OllamaRAGChain',factory)
    report=asyncio.run(evaluate(FakeKnowledge(hits=[]),Settings(_env_file=None),DATASET,'ws','owner','kb',IDENTITIES,mode='rag'))
    assert report['metrics']['errors']==0 and report['metrics']['hit_at_5']==0
    assert report['results'][-1]['answer_evaluation']['abstention_correct']
    assert factory.call_count==0


def test_rag_invalid_citation_error_is_reported_without_model_answer(monkeypatch):
    class Chain:
        async def answer(self,*args,**kwargs):return RAGDecision(answer='PRIVATE fabricated answer',source_ids=['S_missing'],insufficient_context=False)
        async def close(self):pass
    monkeypatch.setattr('app.modules.knowledge.rag.OllamaRAGChain',lambda settings:Chain())
    report=asyncio.run(evaluate(FakeKnowledge(),Settings(_env_file=None),DATASET,'ws','owner','kb',IDENTITIES,mode='rag'))
    assert report['metrics']['errors']==5
    assert all(row['error']['http_status']==502 for row in report['results'])
    assert report['metrics']['hit_at_5']==1 and 'PRIVATE' not in json.dumps(report)
