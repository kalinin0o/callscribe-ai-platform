from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.modules.knowledge.reranker import model_designations, rerank, rerank_score
from app.modules.knowledge.schemas import KnowledgeSearchHit
from test_knowledge_search import search_app, add_document, add_point, no_network
from test_knowledge import knowledge_app, integration

TABLE = """Технические данные горелки
Горелка KP-250 T KP-280 T
Мощность, кг/ч
кВт
55 - 270
650 - 3200
76 - 295
900 - 3500
Двигатель горелки
3~, 400 В, 50 Гц
Мощность, кВт
7,5
7,5"""
GENERAL = 'Общее. Горелки Oilon KP-250 T и KP-280 T предназначены для сжигания топлива.'


def hit(identifier, text, score, filename='Oilon KP - 250 Т, KP - 280 Т.pdf'):
    return KnowledgeSearchHit(document_id='document',filename=filename,page_number=7,text=text,score=score,chunk_id=identifier)


@pytest.mark.parametrize('designation',['KP-250 T','kp250t','KP 250 T','КР‑250 Т','кp – 250 т','KP_250_T'])
def test_normalize_model_spaces_dashes_case_and_visual_homoglyphs(designation):
    assert model_designations(designation)=={'KP-250T'}


@pytest.mark.parametrize('designation',['RP-250 T','KP-250 M','GKP-250 T','KP-2500 T','KP-250 T2','KP-250 T-II'])
def test_model_normalization_never_matches_different_series_or_suffix(designation):
    assert 'KP-250T' not in model_designations(designation)


@pytest.mark.parametrize('model,expected',[('KP-250 T','650 - 3200'),('KP-280 T','900 - 3500')])
def test_power_table_wins_for_both_models_without_modifying_similarity(model,expected):
    general=hit('general',GENERAL,0.8877844)
    table=hit('table',TABLE,0.7215113)
    wrong=hit('wrong','RP-250 T. Мощность горелки 800–3000 кВт.',0.95,'RP-250 T.pdf')
    motor=hit('motor','KP-250 T. Мощность двигателя 7,5 кВт.',0.96)
    before=deepcopy([general,table,wrong,motor])
    result=rerank(f'Какая мощность у горелки Oilon {model}?',[general,table,wrong,motor])
    assert result[0].chunk_id=='table' and expected in result[0].text
    assert table.score==0.7215113
    assert [general,table,wrong,motor]==before


def test_motor_power_intent_is_separate_from_equipment_power():
    equipment=hit('equipment','KP-250 T. Мощность горелки: 650–3200 кВт.',0.96)
    motor=hit('motor','KP-250 T. Мощность электродвигателя: 7,5 кВт.',0.82)
    assert rerank('Мощность горелки KP-250 T?',[motor,equipment])[0] is equipment
    assert rerank('Мощность электродвигателя KP-250 T?',[motor,equipment])[0] is motor


def test_explicit_wrong_model_penalty_even_if_filename_mentions_requested_model():
    exact=hit('exact','KP-250 T. Мощность: 650–3200 кВт.',0.6)
    wrong=hit('wrong','RP-250 T. Мощность: 900–3500 кВт.',0.99)
    other_suffix=hit('suffix','KP-250 M. Мощность: 650–3200 кВт.',0.99)
    ordered=rerank('Мощность KP-250 T?',[wrong,other_suffix,exact])
    assert ordered[0] is exact


def test_metadata_model_match_units_and_non_vendor_specific_pressure():
    metadata=hit('meta','Давление: 6 бар.',0.7,'Инструкция.pdf')
    prose=hit('prose','Описание установки и варианты применения.',0.9,'Инструкция.pdf')
    models={'meta':{'equipment_models':['abc – 42 т']}}
    assert rerank('Какое давление у ABC-42 T?',[prose,metadata],models)[0] is metadata
    assert rerank_score('Давление ABC-42 T?',metadata,models['meta'])>rerank_score('Давление ABC-42 T?',metadata)


def test_unrelated_part_number_does_not_trigger_equipment_mismatch():
    ordinary=hit('ordinary','Устройство KP-250 T: техническое обслуживание.',0.8)
    part=hit('part','Запасная часть TA2: техническое обслуживание.',0.8)
    assert rerank_score('Обслуживание KP-250 T?',part)==pytest.approx(0.9)
    assert rerank_score('Обслуживание KP-250 T?',ordinary)>rerank_score('Обслуживание KP-250 T?',part)


def test_generic_query_falls_back_to_original_similarity_and_stable_ties():
    first=hit('b','Полезный фрагмент.',0.9,'Manual.pdf')
    second=hit('a','Другой фрагмент.',0.9,'Manual.pdf')
    low=hit('c','Третий фрагмент.',0.7,'Manual.pdf')
    assert [item.chunk_id for item in rerank('Расскажите подробнее',[first,low,second])]==['a','b','c']


@pytest.mark.parametrize('value',[19,201])
def test_candidate_limit_is_bounded(value):
    with pytest.raises(ValidationError):Settings(_env_file=None,knowledge_search_candidates=value)


@integration
@pytest.mark.parametrize('model',['KP-250 T','KP-280 T'])
def test_api_fetches_expanded_pool_reranks_preserves_contract_and_scope(search_app,model):
    app,path,kb,qdrant,sdk=search_app;http,_,_,headers=app
    source=add_document(search_app,'Oilon KP-250 T KP-280 T.pdf')
    # The correct table is 32nd by raw cosine, beyond public top_k=5/20.
    for number in range(31):add_point(search_app,source,0.8878-number*0.003,GENERAL)
    table=add_point(search_app,source,0.7215,TABLE)
    # Hostile backend payloads cannot bypass post-validation and enter the reranker.
    foreign=add_point(search_app,source,0.99,TABLE,workspace_id='foreign')
    qdrant.ignore_filter=True
    before_count=len(qdrant.points)
    response=http.post(path+'/search',json={'query':f'Какая мощность у горелки Oilon {model}?','top_k':5},headers=headers)
    assert response.status_code==200
    items=response.json()['items']
    assert len(items)==5 and items[0]['chunk_id']==table.id and items[0]['score']==0.7215
    assert foreign.id not in {item['chunk_id'] for item in items}
    assert set(items[0])=={'document_id','filename','page_number','text','score','chunk_id'}
    assert qdrant.calls[0]['limit']==50 and len(qdrant.points)==before_count
    sdk.embed.assert_awaited_once()


@integration
def test_configured_pool_limit_and_public_top_k_stay_separate(search_app):
    app,path,_,qdrant,_=search_app;http,_,_,headers=app
    source=add_document(search_app)
    http.app.state.settings.knowledge_search_candidates=25
    for number in range(30):add_point(search_app,source,0.9-number*0.01,'Generic fragment')
    response=http.post(path+'/search',json={'query':'Question','top_k':3},headers=headers)
    assert response.status_code==200 and len(response.json()['items'])==3
    assert qdrant.calls[0]['limit']==25


def test_requested_parameter_and_correct_unit_are_independent_signals():
    with_unit=hit('unit','ABC-42 T. Давление: 6 бар.',0.75,'ABC-42 T.pdf')
    no_unit=hit('no-unit','ABC-42 T. Давление зависит от режима.',0.8,'ABC-42 T.pdf')
    unrelated=hit('other','ABC-42 T. Температура: 100 °C.',0.85,'ABC-42 T.pdf')
    assert rerank('Какое давление ABC-42 T?',[unrelated,no_unit,with_unit])[0] is with_unit
    assert rerank_score('Давление ABC-42 T?',with_unit,{'equipment_models':None})>with_unit.score
