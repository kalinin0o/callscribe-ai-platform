import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { createServer } from 'vite';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MantineProvider } from '@mantine/core';

const server = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
after(() => server.close());
const { LLMSelectionFields } = await server.ssrLoadModule('/src/features/analyses/LLMSelection.tsx');
const { llmApi, defaultSelection, selectedModel } = await server.ssrLoadModule('/src/api/llm.ts');
const { analysisApi } = await server.ssrLoadModule('/src/api/analyses.ts');
const catalog = { providers: [
  { id: 'mock', models: [{ id: 'mock-v1', configured: true, paid: false, availability: 'local', reason: null }] },
  { id: 'gemini', models: [{ id: 'server-chosen-model', configured: true, paid: true, availability: 'not_checked', reason: null }] },
  { id: 'openai', models: [{ id: 'server-unconfigured', configured: false, paid: true, availability: 'not_checked', reason: 'API-ключ не настроен' }] },
] };
const props = { catalog, value: defaultSelection, disabled: false, onChange() {} };
const render = (value) => renderToStaticMarkup(React.createElement(MantineProvider, {}, React.createElement(LLMSelectionFields, { ...props, value })));

test('default Mock and server catalogue selection; unconfigured provider cannot be chosen', () => {
  assert.deepEqual(defaultSelection, { provider: 'mock', model: 'mock-v1' });
  let selected;
  const tree = LLMSelectionFields({ ...props, onChange: (value) => { selected = value; } });
  const providerSelect = tree.props.children[0];
  assert.equal(providerSelect.props.data[2].disabled, true);
  providerSelect.props.onChange('gemini');
  assert.deepEqual(selected, { provider: 'gemini', model: 'server-chosen-model' });
  providerSelect.props.onChange('openai');
  assert.equal(selected.provider, 'gemini');
  providerSelect.props.onChange('unlisted');
  assert.equal(selected.provider, 'gemini');
  assert.equal(selectedModel(catalog, selected).configured, true);
});
test('model selection uses server models and rejects unknown/disabled entries', () => {
  const dynamic = structuredClone(catalog);
  dynamic.providers[1].models.push({ ...dynamic.providers[1].models[0], id: 'second-server-model' });
  let selected;
  const tree = LLMSelectionFields({ ...props, catalog: dynamic,
    value: { provider: 'gemini', model: 'server-chosen-model' }, onChange: (value) => { selected = value; } });
  tree.props.children[1].props.onChange('second-server-model');
  assert.deepEqual(selected, { provider: 'gemini', model: 'second-server-model' });
  tree.props.children[1].props.onChange('unlisted');
  assert.equal(selected.model, 'second-server-model');
});
test('paid selection warns about cost and unverified availability; mock is explicitly local', () => {
  assert.match(render(defaultSelection), /локальные тестовые результаты/);
  const html = render({ provider: 'gemini', model: 'server-chosen-model' });
  assert.ok(html.includes('платным запросам') && html.includes('не проверялась'));
  assert.ok(html.includes('server-chosen-model'));
  const tree = LLMSelectionFields(props);
  assert.match(tree.props.children[0].props.data[2].label, /API-ключ не настроен/);
});
test('catalogue API loads via cookie; selected provider/model are sent with CSRF', async () => {
  const previous = globalThis.fetch;
  const seen = [];
  globalThis.fetch = async (url, options) => {
    seen.push({ url, options });
    return new Response(JSON.stringify(url.endsWith('/llm/models') ? catalog : { analysis_id: 'synthetic', status: 'queued' }), { status: 200 });
  };
  try {
    assert.deepEqual(await llmApi.models(), catalog);
    assert.equal(seen[0].url, '/api/llm/models');
    assert.equal(seen[0].options.credentials, 'include');
    await analysisApi.create('workspace', 'file', 'synthetic-csrf', 'Вопрос?', { provider: 'gemini', model: 'server-chosen-model' });
    assert.deepEqual(JSON.parse(seen[1].options.body), { file_id: 'file', question: 'Вопрос?', provider: 'gemini', model: 'server-chosen-model' });
    assert.equal(seen[1].options.headers.get('X-CSRF-Token'), 'synthetic-csrf');
  } finally { globalThis.fetch = previous; }
});
test('catalogue failure is surfaced to caller without choosing a paid fallback', async () => {
  const previous = globalThis.fetch;
  globalThis.fetch = async () => new Response(JSON.stringify({ detail: 'Недоступно' }), { status: 503 });
  try { await assert.rejects(llmApi.models(), /Недоступно/); }
  finally { globalThis.fetch = previous; }
});


test('Ollama models are supplied by API and are clearly local', async () => {
  const localCatalog = structuredClone(catalog);
  localCatalog.providers.push({ id: 'ollama', models: [
    { id: 'qwen2.5:7b', configured: true, paid: false, availability: 'local', reason: null },
    { id: 'llama3.1:latest', configured: true, paid: false, availability: 'local', reason: null },
  ], reason: null });
  let selected;
  const tree = LLMSelectionFields({ ...props, catalog: localCatalog, onChange: (value) => { selected = value; } });
  tree.props.children[0].props.onChange('ollama');
  assert.deepEqual(selected, { provider: 'ollama', model: 'qwen2.5:7b' });
  const html = renderToStaticMarkup(React.createElement(MantineProvider, {}, React.createElement(LLMSelectionFields, {
    ...props, catalog: localCatalog, value: selected,
  })));
  assert.ok(html.includes('Локальная модель Ollama') && html.includes('qwen2.5:7b'));
  assert.ok(!html.includes('Mock:') && !html.includes('платным запросам'));
  const previous = globalThis.fetch;
  let sent;
  globalThis.fetch = async (url, options) => {
    sent = JSON.parse(options.body);
    return new Response(JSON.stringify({ analysis_id: 'synthetic', status: 'queued' }), { status: 200 });
  };
  try {
    await analysisApi.create('workspace', 'file', 'csrf', 'Question?', selected);
    assert.equal(sent.provider, 'ollama'); assert.equal(sent.model, 'qwen2.5:7b');
  } finally { globalThis.fetch = previous; }
});
test('Ollama unavailable and empty models are explained without disabling other providers', () => {
  for (const reason of ['Ollama недоступна: проверьте подключение', 'Ollama: локальных моделей нет']) {
    const localCatalog = structuredClone(catalog);
    localCatalog.providers.push({ id: 'ollama', models: [], reason });
    const tree = LLMSelectionFields({ ...props, catalog: localCatalog });
    const providers = tree.props.children[0].props.data;
    assert.equal(providers.find((item) => item.value === 'ollama').disabled, true);
    assert.equal(providers.find((item) => item.value === 'mock').disabled, false);
    assert.ok(providers.find((item) => item.value === 'ollama').label.includes(reason));
    const html = renderToStaticMarkup(React.createElement(MantineProvider, {}, React.createElement(LLMSelectionFields, {
      ...props, catalog: localCatalog,
    })));
    assert.ok(html.includes(reason));
  }
});
