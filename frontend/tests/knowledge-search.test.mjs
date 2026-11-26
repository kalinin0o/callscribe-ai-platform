import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { createServer } from 'vite';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MantineProvider } from '@mantine/core';

const server = await createServer({ server: { middlewareMode: true, hmr: false, ws: false }, appType: 'custom' });
after(() => server.close());
const { KnowledgeSearch, KnowledgeSearchResults } = await server.ssrLoadModule('/src/features/knowledge/KnowledgeSearch.tsx');
const { knowledgeApi } = await server.ssrLoadModule('/src/api/knowledge.ts');
const render = (component, props) => renderToStaticMarkup(React.createElement(MantineProvider, {}, React.createElement(component, props)));
const data = { query: 'MX-200 settings?', top_k: 5, items: [
  { document_id: 'doc1', filename: 'MX-200 manual.pdf', page_number: 3, text: 'MX-200 technical data <script>unsafe</script>', score: 0.91234, chunk_id: 'chunk1' },
  { document_id: 'doc2', filename: 'Service notes.md', page_number: null, text: 'Second passage', score: 0.51, chunk_id: 'chunk2' },
] };

test('search form is independent, defaults to top 5, limits query and disables empty submission', () => {
  const html = render(KnowledgeSearch, { workspace: 'workspace', knowledge: 'base', csrf: 'csrf', disabled: false, onUnauthorized() {} });
  for (const text of ['Поиск по документам', 'Вопрос', 'Количество результатов', 'Найти', 'value="5"', 'maxLength="1000"']) assert.ok(html.includes(text), text);
  assert.ok(html.includes('disabled') && !html.includes('LLM-провайдер'));
});
test('search results preserve ranking and show source, page, fragment, score, safe text', () => {
  const html = render(KnowledgeSearchResults, { data, loading: false, error: '' });
  for (const text of ['MX-200 settings?', 'MX-200 manual.pdf', 'Страница:', '3', '0.9123', 'chunk1', 'Second passage']) assert.ok(html.includes(text), text);
  assert.ok(html.indexOf('MX-200 manual.pdf') < html.indexOf('Service notes.md'));
  assert.ok(html.includes('&lt;script&gt;unsafe&lt;/script&gt;') && !html.includes('<script>unsafe</script>'));
});
test('loading, no results and errors do not expose stale fragments', () => {
  const loading = render(KnowledgeSearchResults, { data, loading: true, error: '' });
  assert.ok(loading.includes('Ищем подходящие фрагменты') && !loading.includes('technical data'));
  const empty = render(KnowledgeSearchResults, { data: { ...data, items: [] }, loading: false, error: '' });
  assert.ok(empty.includes('Ничего не найдено'));
  const failed = render(KnowledgeSearchResults, { data, loading: false, error: 'Ollama недоступна' });
  assert.ok(failed.includes('Ollama недоступна') && !failed.includes('technical data'));
});
test('search uses scoped POST, selected top_k, credentials, CSRF and abort signal', async () => {
  const previous = globalThis.fetch;
  let call;
  globalThis.fetch = async (url, options) => { call = { url, options }; return new Response(JSON.stringify(data), { status: 200 }); };
  try {
    const controller = new AbortController();
    assert.deepEqual(await knowledgeApi.search('workspace', 'base', 'MX-200 settings?', 7, 'csrf', controller.signal), data);
    assert.equal(call.url, '/api/workspaces/workspace/knowledge-bases/base/search');
    assert.equal(call.options.method, 'POST');
    assert.deepEqual(JSON.parse(call.options.body), { query: 'MX-200 settings?', top_k: 7 });
    assert.equal(call.options.credentials, 'include');
    assert.equal(call.options.headers.get('X-CSRF-Token'), 'csrf');
    assert.equal(call.options.headers.get('X-CSRF-Protection'), '1');
    assert.equal(call.options.signal, controller.signal);
  } finally { globalThis.fetch = previous; }
});
test('service failure reaches the UI caller without automatic repeated search', async () => {
  const previous = globalThis.fetch;
  let count = 0;
  globalThis.fetch = async () => { count++; return new Response(JSON.stringify({ detail: 'Qdrant недоступен' }), { status: 503 }); };
  try { await assert.rejects(knowledgeApi.search('workspace', 'base', 'Q?', 5, 'csrf'), /Qdrant недоступен/); assert.equal(count, 1); }
  finally { globalThis.fetch = previous; }
});
