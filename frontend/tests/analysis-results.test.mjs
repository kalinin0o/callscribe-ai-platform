import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { createServer } from 'vite';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MantineProvider } from '@mantine/core';

const server = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
after(() => server.close());
const { AnalysisResultsContent, ResultsState } = await server.ssrLoadModule('/src/features/analyses/AnalysisResults.tsx');
const { hasAnalysisResults, categoryGradient } = await server.ssrLoadModule('/src/features/analyses/results.ts');
const { analysisApi } = await server.ssrLoadModule('/src/api/analyses.ts');
const h = React.createElement;
const summary = { total_dialogues: 4, counts: { yes: 2, no: 1, unknown: 1 }, percentages: { yes: 50, no: 25, unknown: 25 } };
const analysis = { analysis_id: 'synthetic', status: 'succeeded', question: 'Решена ли проблема?', file_name: 'synthetic.xlsx',
  result: { handler: 'mock-llm', dialogues: 4, messages: 8, summary } };
const data = { summary, total: 4, offset: 0, limit: 20, items: [
  { dialogue_id: 'dialogue-1', category: 'yes', explanation: 'Синтетическое объяснение.' },
  { dialogue_id: 'dialogue-2', category: 'no', explanation: '<script>unsafe</script>' },
  { dialogue_id: 'dialogue-3', category: 'unknown', explanation: 'Недостаточно информации.' },
] };
const render = (component, props) => renderToStaticMarkup(h(MantineProvider, {}, h(component, props)));

test('results button eligibility preserves old history and excludes incomplete jobs', () => {
  assert.equal(hasAnalysisResults(analysis), true);
  assert.equal(hasAnalysisResults({ ...analysis, status: 'running' }), false);
  assert.equal(hasAnalysisResults({ ...analysis, result: { handler: 'local-test', dialogues: 4, messages: 8 } }), false);
  assert.equal(hasAnalysisResults({ ...analysis, result: null }), false);
});
test('pie proportions come from API counts, including single-category and empty cases', () => {
  assert.equal(categoryGradient(summary), 'conic-gradient(#12b886 0deg 180deg, #fa5252 180deg 270deg, #868e96 270deg 360deg)');
  assert.match(categoryGradient({ ...summary, counts: { yes: 4, no: 0, unknown: 0 } }), /0deg 360deg/);
  assert.equal(categoryGradient({ ...summary, counts: { yes: 0, no: 0, unknown: 0 } }), '#868e96');
});
test('renders actual question, file, summary, Russian labels and paginated rows', () => {
  const html = render(AnalysisResultsContent, { analysis, data, page: 1, onPageChange() {} });
  for (const text of ['Решена ли проблема?', 'synthetic.xlsx', 'Обработано диалогов:', '50%', '25%', 'Да', 'Нет', 'Не определено', 'dialogue-1', 'Синтетическое объяснение.', 'conic-gradient']) assert.ok(html.includes(text), text);
  assert.ok(html.includes('не являются смысловой оценкой'));
  assert.ok(html.includes('&lt;script&gt;unsafe&lt;/script&gt;'));
  assert.ok(!html.includes('<script>unsafe</script>'));
});
test('does not label OpenAI results as mock', () => {
  const html = render(AnalysisResultsContent, { analysis: { ...analysis, result: { ...analysis.result, handler: 'openai-llm' } }, data, page: 1, onPageChange() {} });
  assert.ok(!html.includes('Тестовые результаты'));
});
test('empty/legacy results render without inventing statistics', () => {
  const html = render(AnalysisResultsContent, { analysis, data: { items: [], total: 0, offset: 0, limit: 20, summary: null }, page: 1, onPageChange() {} });
  assert.ok(html.includes('Результатов по отдельным диалогам нет'));
  assert.ok(!html.includes('conic-gradient'));
});
test('loading and error states hide stale results', () => {
  const loading = render(ResultsState, { loading: true, error: '', children: 'STALE' });
  assert.ok(loading.includes('Загружаем результаты'));
  assert.ok(!loading.includes('STALE'));
  const failed = render(ResultsState, { loading: false, error: 'Ошибка запроса', onRetry() {}, children: 'STALE' });
  assert.ok(failed.includes('Ошибка запроса') && failed.includes('Повторить загрузку'));
  assert.ok(!failed.includes('STALE'));
});
test('results API uses server pagination, credentials and abort signal', async () => {
  const previous = globalThis.fetch;
  const controller = new AbortController();
  let seen;
  globalThis.fetch = async (url, options) => { seen = { url, options }; return new Response(JSON.stringify(data), { status: 200 }); };
  try {
    assert.deepEqual(await analysisApi.results('workspace', 'analysis', 3, controller.signal), data);
    assert.equal(seen.url, '/api/workspaces/workspace/analyses/analysis/results?offset=40&limit=20');
    assert.equal(seen.options.credentials, 'include');
    assert.equal(seen.options.signal, controller.signal);
  } finally { globalThis.fetch = previous; }
});


test('partial results show stop reason, provenance and source action', () => {
  const html = render(AnalysisResultsContent, { analysis: { ...analysis, status: 'failed', progress: 25, error: 'Synthetic timeout' },
    data: { ...data, items: [{ ...data.items[0], external_id: 'connection-42', prompt_version: 'test-v1', provider: 'mock', model: 'mock-v1' }] },
    page: 1, onPageChange() {}, onSource() {} });
  for (const text of ['Частичные результаты', '25', 'Synthetic timeout', 'connection-42', 'test-v1', 'Открыть диалог']) assert.ok(html.includes(text), text);
});

test('create sends an idempotency key and resume sends explicit confirmation with cookies and CSRF', async () => {
  const previous = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, options) => { calls.push({url, options}); return new Response(JSON.stringify({analysis_id:'synthetic'}), {status:202}); };
  try {
    await analysisApi.create('workspace','file','synthetic-csrf','Question?',{provider:'mock',model:'mock-v1'},'synthetic-key');
    await analysisApi.resume('workspace','synthetic','synthetic-csrf',true);
    assert.equal(calls[0].options.headers.get('Idempotency-Key'),'synthetic-key');
    assert.equal(calls[1].url,'/api/workspaces/workspace/analyses/synthetic/resume');
    assert.deepEqual(JSON.parse(calls[1].options.body),{confirm_uncertain_calls:true});
    assert.equal(calls[1].options.credentials,'include');
    assert.equal(calls[1].options.headers.get('X-CSRF-Token'),'synthetic-csrf');
  } finally { globalThis.fetch = previous; }
});
