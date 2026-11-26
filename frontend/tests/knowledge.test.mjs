import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { createServer } from 'vite';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MantineProvider } from '@mantine/core';

const server = await createServer({ server: { middlewareMode: true, hmr: false, ws: false }, appType: 'custom' });
after(() => server.close());
const { KnowledgeCreateForm, KnowledgePanel, KnowledgeState, KnowledgeListContent, KnowledgeDocumentsContent } = await server.ssrLoadModule('/src/features/knowledge/KnowledgePanel.tsx');
const { knowledgeApi } = await server.ssrLoadModule('/src/api/knowledge.ts');
const render = (component, props) => renderToStaticMarkup(React.createElement(MantineProvider, {}, React.createElement(component, props)));
const base = { id: 'base', workspace_id: 'workspace', name: 'Synthetic KB', description: '<script>unsafe</script>', deleting: false,
  created_at: '2026-01-01T12:00:00Z', updated_at: '2026-01-01T12:00:00Z' };
const document = { id: 'document', workspace_id: 'workspace', knowledge_base_id: 'base', filename: 'synthetic.md', content_type: 'text/markdown',
  size: 2048, status: 'uploaded', created_at: '2026-01-01T12:00:00Z' };
const page = (items) => ({ items, total: items.length, offset: 0, limit: 20 });

test('Knowledge has independent create form and explicit loading/error states', () => {
  const html = render(KnowledgePanel, { workspace: 'workspace', csrf: 'synthetic', onUnauthorized() {} });
  assert.ok(html.includes('AI Knowledge') && html.includes('Новая база знаний'));
  const form = render(KnowledgeCreateForm, {name:'',description:'',busy:false,onName(){},onDescription(){},onSubmit(){}});
  assert.ok(form.includes('Название базы знаний') && form.includes('Описание') && form.includes('Создать базу'));
  assert.ok(!html.includes('Запустить анализ') && !html.includes('LLM-провайдер'));
  const loading = render(KnowledgeState, { loading: true, error: '', children: 'STALE' });
  assert.ok(loading.includes('Загрузка базы знаний') && !loading.includes('STALE'));
  const failed = render(KnowledgeState, { loading: false, error: 'Ошибка загрузки', onRetry() {}, children: 'STALE' });
  assert.ok(failed.includes('Ошибка загрузки') && failed.includes('Повторить') && !failed.includes('STALE'));
});
test('bases render safe text, empty state and incomplete deletion', () => {
  const props = { busy: false, onOpen() {}, onRemove() {} };
  assert.ok(render(KnowledgeListContent, { ...props, data: page([]) }).includes('Баз знаний пока нет'));
  const html = render(KnowledgeListContent, { ...props, data: page([base, { ...base, id: 'deleting', deleting: true }]) });
  assert.ok(html.includes('Synthetic KB') && html.includes('&lt;script&gt;unsafe&lt;/script&gt;'));
  assert.ok(!html.includes('<script>unsafe</script>') && html.includes('Повторите удаление базы'));
});
test('documents render filename, size, date, status and delete action', () => {
  const html = render(KnowledgeDocumentsContent, { data: page([document]), busy: false, onRemove() {} });
  for (const value of ['synthetic.md', '2.0', '2026', 'Загружен', 'Удалить']) assert.ok(html.includes(value), value);
  assert.ok(render(KnowledgeDocumentsContent, { data: page([]), busy: false, onRemove() {} }).includes('Документов пока нет'));
  for (const [status, label] of Object.entries({ processing: 'Обрабатывается', indexed: 'Индексирован', failed: 'Ошибка' })) {
    assert.ok(render(KnowledgeDocumentsContent, { data: page([{ ...document, status }]), busy: false, onRemove() {} }).includes(label));
  }
});
test('CRUD API scopes workspace/base, keeps cookies/CSRF and server pagination', async () => {
  const previous = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options });
    return options.method === 'DELETE' ? new Response(null, { status: 204 }) : new Response(JSON.stringify(base), { status: 200 });
  };
  try {
    const controller = new AbortController();
    await knowledgeApi.list('workspace', 3, controller.signal);
    await knowledgeApi.get('workspace', 'base');
    await knowledgeApi.create('workspace', 'Name', 'Description', 'csrf');
    await knowledgeApi.update('workspace', 'base', { description: 'Changed' }, 'csrf');
    await knowledgeApi.remove('workspace', 'base', 'csrf');
    assert.equal(calls[0].url, '/api/workspaces/workspace/knowledge-bases?offset=40&limit=20');
    assert.equal(calls[0].options.signal, controller.signal);
    assert.equal(calls[1].url, '/api/workspaces/workspace/knowledge-bases/base');
    assert.deepEqual(JSON.parse(calls[2].options.body), { name: 'Name', description: 'Description' });
    assert.deepEqual(JSON.parse(calls[3].options.body), { description: 'Changed' });
    assert.equal(calls[4].options.method, 'DELETE');
    for (const call of calls) assert.equal(call.options.credentials, 'include');
    for (const call of calls.slice(2)) assert.equal(call.options.headers.get('X-CSRF-Token'), 'csrf');
  } finally { globalThis.fetch = previous; }
});
test('document upload uses multipart, deletion and listing are base-scoped', async () => {
  const previous = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options });
    return options.method === 'DELETE' ? new Response(null, { status: 204 }) : new Response(JSON.stringify(document), { status: 200 });
  };
  try {
    const file = new File(['# Synthetic'], 'synthetic.md', { type: 'text/markdown' });
    await knowledgeApi.upload('workspace', 'base', file, 'csrf');
    await knowledgeApi.documents('workspace', 'base', 2);
    await knowledgeApi.removeDocument('workspace', 'base', 'document', 'csrf');
    assert.equal(calls[0].url, '/api/workspaces/workspace/knowledge-bases/base/documents');
    assert.ok(calls[0].options.body instanceof FormData);
    assert.equal(calls[0].options.body.get('file').name, 'synthetic.md');
    assert.equal(calls[0].options.headers.has('Content-Type'), false);
    assert.equal(calls[0].options.headers.get('X-CSRF-Protection'), '1');
    assert.match(calls[1].url, /documents\?offset=20&limit=20$/);
    assert.equal(calls[2].url, '/api/workspaces/workspace/knowledge-bases/base/documents/document');
  } finally { globalThis.fetch = previous; }
});
test('API access errors propagate without fake success', async () => {
  const previous = globalThis.fetch;
  globalThis.fetch = async () => new Response(JSON.stringify({ detail: 'Ресурс не найден' }), { status: 404 });
  try { await assert.rejects(knowledgeApi.get('foreign', 'base'), (error) => error.status === 404); }
  finally { globalThis.fetch = previous; }
});


test('indexing controls show progress, chunks/errors and block concurrent operations', () => {
  const indexed = { ...document, status: 'indexed', chunk_count: 7, index_duration_seconds: 2.5 };
  const html = render(KnowledgeDocumentsContent, { data: page([indexed]), busy: false, onRemove() {}, onIndex() {} });
  for (const text of ['Переиндексировать', 'Чанков:', '7', '2.5']) assert.ok(html.includes(text));
  const failed = render(KnowledgeDocumentsContent, { data: page([{ ...document, status: 'failed', index_error: 'Требуется OCR', index_cleanup_pending: true }]),
    busy: false, onRemove() {}, onIndex() {} });
  assert.ok(failed.includes('Требуется OCR') && failed.includes('очистка частичного индекса'));
  const active = render(KnowledgeDocumentsContent, { data: page([{ ...document, status: 'processing', index_progress: 25 }]),
    busy: false, onRemove() {}, onIndex() {} });
  assert.ok(active.includes('25%') && active.includes('disabled'));
});
test('index API is document/workspace scoped, uses cookies and CSRF; status is read-only', async () => {
  const previous = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, options) => { calls.push({ url, options }); return new Response(JSON.stringify({ ...document, status: 'processing' }), { status: 202 }); };
  try {
    await knowledgeApi.index('workspace', 'base', 'document', 'csrf');
    await knowledgeApi.indexStatus('workspace', 'base', 'document');
    assert.equal(calls[0].url, '/api/workspaces/workspace/knowledge-bases/base/documents/document/index');
    assert.equal(calls[0].options.method, 'POST');
    assert.equal(calls[0].options.headers.get('X-CSRF-Token'), 'csrf');
    assert.equal(calls[0].options.credentials, 'include');
    assert.equal(calls[1].options.method, 'GET');
  } finally { globalThis.fetch = previous; }
});
