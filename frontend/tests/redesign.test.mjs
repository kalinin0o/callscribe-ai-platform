import assert from 'node:assert/strict';
import {after,test} from 'node:test';
import {createServer} from 'vite';
import React from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import {MantineProvider} from '@mantine/core';
const server=await createServer({server:{middlewareMode:true,hmr:false,ws:false},appType:'custom'});
after(()=>server.close());
const {route,sectionPath}=await server.ssrLoadModule('/src/components/navigation.ts');
const {filterResults,analysisProvider}=await server.ssrLoadModule('/src/features/analyses/results.ts');
const {PlatformShell}=await server.ssrLoadModule('/src/components/PlatformShell.tsx');
const {Overview}=await server.ssrLoadModule('/src/features/overview/Overview.tsx');
const {KnowledgeAsk,KnowledgeAnswer}=await server.ssrLoadModule('/src/features/knowledge/KnowledgeAsk.tsx');
const render=(component,props)=>renderToStaticMarkup(React.createElement(MantineProvider,{},React.createElement(component,props)));
test('routes preserve legacy workspace links and scope product navigation',()=>{
  assert.deepEqual(route('/workspaces/owned'),{workspace:'owned',section:'analytics'});
  assert.deepEqual(route('/workspaces/owned/agent'),{workspace:'owned',section:'agent'});
  assert.equal(route('/app/workspaces').section,'workspaces');
  assert.equal(sectionPath('knowledge','owned'),'/workspaces/owned/knowledge');
  assert.equal(sectionPath('overview'),'/app');
});
test('page filters search confirmed rows without inventing records or changing scores',()=>{
  const rows=[{dialogue_id:'internal',external_id:'CONNECTION-1',category:'yes',explanation:'Дополнительная услуга'}, {dialogue_id:'other',category:'no',explanation:'Нет предложения'}];
  assert.deepEqual(filterResults(rows,'connection','yes'),[rows[0]]);
  assert.deepEqual(filterResults(rows,' услуга ','all'),[rows[0]]);
  assert.deepEqual(filterResults(rows,'','unknown'),[]);
  assert.equal(rows.length,2);
});
test('shell provides real product navigation, theme, workspace selection and logout',()=>{
  const html=render(PlatformShell,{path:'/app',session:{user:{email:'synthetic@example.com'},csrf_token:'synthetic'},error:'',logoutBusy:false,onLogout(){},onUnauthorized(){},children(){return 'SYNTHETIC CONTENT';}});
  for(const text of ['CallScribe','Обзор','Анализ диалогов','Базы знаний','AI-агент','Рабочие пространства','Выйти','Переключить тему','SYNTHETIC CONTENT'])assert.ok(html.includes(text),text);
  assert.ok(!html.includes('Настройки'));
});
test('overview does not substitute zero for unavailable workspace metrics',()=>{
  const html=render(Overview,{workspaces:[],ready:false,onUnauthorized(){}});
  assert.ok(html.includes('Загрузка рабочих пространств'));
  assert.ok(html.includes('—'));
});
test('dedicated agent and chat explain local history without inventing MCP transport',()=>{
  const html=render(KnowledgeAsk,{workspace:'ws',knowledge:'kb',csrf:'synthetic',disabled:false,fixedMode:'agent',onUnauthorized(){}});
  assert.ok(html.includes('AI-агент') && html.includes('Запустить агента'));
  assert.ok(html.includes('Каждый запрос независим'));
  assert.ok(!html.includes('MCP'));
});
test('repeated chat sources have scoped DOM anchors',()=>{
  const data={answer:'Ответ [S_0123456789abcdef]',insufficient_context:false,sources:[{source_id:'S_0123456789abcdef',document_id:'doc',filename:'Synthetic.pdf',page_number:1,chunk_id:'chunk',text:'Synthetic'}]};
  const html=render(KnowledgeAnswer,{data,loading:false,error:'',prefix:'answer-42'});
  assert.ok(html.includes('#answer-42-S_0123456789abcdef'));
});

test('legacy provider labels use saved handler instead of inventing Mock',()=>{
  assert.equal(analysisProvider({result:{handler:'openai-llm'}}),'openai');
  assert.equal(analysisProvider({result:{handler:'gemini-llm'}}),'gemini');
  assert.equal(analysisProvider({result:null}),'не сохранён');
});
