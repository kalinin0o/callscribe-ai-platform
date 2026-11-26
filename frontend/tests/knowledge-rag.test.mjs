import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { createServer } from 'vite';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MantineProvider } from '@mantine/core';
const server = await createServer({ server: { middlewareMode: true, hmr: false, ws: false }, appType: 'custom' });
after(() => server.close());
const { KnowledgeAsk, KnowledgeAnswer } = await server.ssrLoadModule('/src/features/knowledge/KnowledgeAsk.tsx');
const { knowledgeApi } = await server.ssrLoadModule('/src/api/knowledge.ts');
const render = (component, props) => renderToStaticMarkup(React.createElement(MantineProvider, {}, React.createElement(component, props)));
const source = { source_id: 'S_0123456789abcdef', document_id: 'doc', filename: 'Manual.pdf', page_number: 7, chunk_id: 'chunk', text: '<script>unsafe</script> 650–3200 кВт' };
const data = { answer: 'Мощность 650–3200 кВт [S_0123456789abcdef] <script>unsafe</script>', sources: [source], insufficient_context: false };
test('RAG form is independent and bounded, defaults to 5 and disables empty submission', () => {
  const html = render(KnowledgeAsk, { workspace:'ws', knowledge:'kb', csrf:'csrf', disabled:false, onUnauthorized(){} });
  for (const text of ['Спросить AI', 'Вопрос для AI', 'Количество фрагментов', 'value="5"', 'maxLength="1000"', 'disabled']) assert.ok(html.includes(text),text);
});
test('answer references only internal fragments, displays document and page, escapes markup', () => {
  const html = render(KnowledgeAnswer,{ data,loading:false,error:'' });
  for (const text of ['650–3200', 'Manual.pdf', 'стр. 7', 'href="#rag-S_0123456789abcdef"', 'не гарантируют правильность', '&lt;script&gt;unsafe&lt;/script&gt;', 'aria-expanded="false"']) assert.ok(html.includes(text),text);
  assert.ok(!html.includes('<script>unsafe</script>'));
});
test('loading, initial, insufficient and error states do not display stale answer', () => {
  assert.ok(render(KnowledgeAnswer,{data:null,loading:false,error:''}).includes('Задайте вопрос'));
  const loading=render(KnowledgeAnswer,{data,loading:true,error:''});
  assert.ok(loading.includes('формируем ответ') && !loading.includes('650–3200'));
  const empty=render(KnowledgeAnswer,{data:{answer:'Информация не найдена',sources:[],insufficient_context:true},loading:false,error:''});
  assert.ok(empty.includes('Информация не найдена') && !empty.includes('Использованные источники'));
  const error=render(KnowledgeAnswer,{data,loading:false,error:'Ollama недоступна'});
  assert.ok(error.includes('Ollama недоступна') && !error.includes('650–3200'));
});
test('ask sends scoped POST, top_k, cookies, CSRF and cancellation', async () => {
  const previous=globalThis.fetch; let call;
  globalThis.fetch=async (url,options)=>{call={url,options};return new Response(JSON.stringify(data),{status:200});};
  try {
    const controller=new AbortController();
    assert.deepEqual(await knowledgeApi.ask('ws','kb','Мощность?',7,'csrf',controller.signal),data);
    assert.equal(call.url,'/api/workspaces/ws/knowledge-bases/kb/ask');
    assert.equal(call.options.method,'POST');
    assert.deepEqual(JSON.parse(call.options.body),{query:'Мощность?',top_k:7});
    assert.equal(call.options.credentials,'include');
    assert.equal(call.options.headers.get('X-CSRF-Token'),'csrf');
    assert.equal(call.options.headers.get('X-CSRF-Protection'),'1');
    assert.equal(call.options.signal,controller.signal);
  } finally {globalThis.fetch=previous;}
});
test('failed generation is not automatically retried', async () => {
  const previous=globalThis.fetch;let count=0;
  globalThis.fetch=async ()=>{count++;return new Response(JSON.stringify({detail:'Ollama недоступна'}),{status:503});};
  try {await assert.rejects(knowledgeApi.ask('ws','kb','Q?',5,'csrf'),/Ollama недоступна/);assert.equal(count,1);}
  finally {globalThis.fetch=previous;}
});
