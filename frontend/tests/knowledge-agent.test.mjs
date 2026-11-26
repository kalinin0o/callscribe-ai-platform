import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { createServer } from 'vite';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MantineProvider } from '@mantine/core';
const server=await createServer({server:{middlewareMode:true,hmr:false,ws:false},appType:'custom'});
after(()=>server.close());
const {KnowledgeAsk}=await server.ssrLoadModule('/src/features/knowledge/KnowledgeAsk.tsx');
const {AgentDetails}=await server.ssrLoadModule('/src/features/knowledge/KnowledgeAgent.tsx');
const {knowledgeApi}=await server.ssrLoadModule('/src/api/knowledge.ts');
const render=(component,props)=>renderToStaticMarkup(React.createElement(MantineProvider,{},React.createElement(component,props)));
const data={answer:'Answer',sources:[],insufficient_context:false,status:'succeeded',execution_mode:'tool_calling',retrieval_attempts:1,error:null,
  actions:[{operation:'search_knowledge',status:'completed'},{operation:'generate_answer',status:'completed'}]};
test('form offers distinct RAG and agent modes, RAG remains default',()=>{
 const html=render(KnowledgeAsk,{workspace:'ws',knowledge:'kb',csrf:'csrf',disabled:false,onUnauthorized(){}});
 for(const value of ['Спросить AI','AI-агент','Режим AI','value="rag"','maxLength="1000"'])assert.ok(html.includes(value),value);
 assert.ok(!html.includes('chain-of-thought'));
});
test('agent displays safe action labels, status, attempts and explicit fallback',()=>{
 const html=render(AgentDetails,{data});
 for(const value of ['Завершён','Поисков: 1 / 2','Поиск по документам','Сформирован ответ'])assert.ok(html.includes(value),value);
 const fallback=render(AgentDetails,{data:{...data,execution_mode:'bounded_fallback'}});
 assert.ok(fallback.includes('Инструменты выбирает сервер'));
 const failed=render(AgentDetails,{data:{...data,status:'failed',error:{code:'timeout'},actions:[{operation:'PRIVATE<script>',status:'failed'}]}});
 assert.ok(failed.includes('timeout') && failed.includes('Операция агента') && !failed.includes('PRIVATE'));
});
test('agent request is scoped, credentialed, csrf protected and cancellable',async()=>{
 const original=globalThis.fetch;let call;
 globalThis.fetch=async(url,options)=>{call={url,options};return new Response(JSON.stringify(data),{status:200});};
 try {
  const controller=new AbortController();
  assert.deepEqual(await knowledgeApi.askAgent('ws','kb','Question',5,'csrf',controller.signal),data);
  assert.equal(call.url,'/api/workspaces/ws/knowledge-bases/kb/agent/ask');
  assert.equal(call.options.method,'POST');assert.equal(call.options.credentials,'include');
  assert.equal(call.options.headers.get('X-CSRF-Token'),'csrf');
  assert.deepEqual(JSON.parse(call.options.body),{query:'Question',top_k:5});
  assert.equal(call.options.signal,controller.signal);
 }finally{globalThis.fetch=original;}
});
