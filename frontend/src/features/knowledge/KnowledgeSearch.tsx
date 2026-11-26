import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Alert, Button, Group, Loader, NumberInput, Paper, Stack, Text, Textarea, Title } from '@mantine/core';
import { ApiError } from '../../api/client';
import { knowledgeApi, type KnowledgeSearchResponse } from '../../api/knowledge';

export function KnowledgeSearchResults({ data, loading, error }: {
  data: KnowledgeSearchResponse | null; loading: boolean; error: string;
}) {
  if (loading) return <Group role="status"><Loader aria-label="Поиск по документам" /><Text>Ищем подходящие фрагменты…</Text></Group>;
  if (error) return <Alert color="red" role="alert">{error}</Alert>;
  if (!data) return null;
  return <Stack gap="sm">
    <Text size="sm">Результаты для: {data.query}</Text>
    {data.items.length === 0 ? <Text c="dimmed" role="status">Ничего не найдено. Проверьте, что документы проиндексированы.</Text>
      : data.items.map((item) => <Paper withBorder p="lg" className="search-hit" key={item.chunk_id}><Stack gap="xs">
        <Group justify="space-between"><Text fw={600} style={{ overflowWrap: 'anywhere' }}>{item.filename}</Text>
          <Text size="sm">Сходство: {item.score.toFixed(4)}</Text></Group>
        {item.page_number !== null && <Text size="sm">Страница: {item.page_number}</Text>}
        <Text className="search-fragment">{item.text}</Text>
        <Text size="xs" c="dimmed" style={{ overflowWrap: 'anywhere' }}>Фрагмент: {item.chunk_id}</Text>
      </Stack></Paper>)}
  </Stack>;
}

export function KnowledgeSearch({ workspace, knowledge, csrf, disabled, onUnauthorized }: {
  workspace: string; knowledge: string; csrf: string; disabled: boolean; onUnauthorized: () => void;
}) {
  const [query, setQuery] = useState('');
  const [topK, setTopK] = useState(5);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [data, setData] = useState<KnowledgeSearchResponse | null>(null);
  const request = useRef<AbortController | null>(null);
  useEffect(() => {
    setData(null); setError(''); setLoading(false);
    return () => request.current?.abort();
  }, [workspace, knowledge]);
  async function search(event: FormEvent) {
    event.preventDefault();
    if (!query.trim() || loading || disabled || topK < 1 || topK > 20) return;
    request.current?.abort();
    const controller = new AbortController(); request.current = controller;
    setLoading(true); setError(''); setData(null);
    try {
      const value = await knowledgeApi.search(workspace, knowledge, query.trim(), topK, csrf, controller.signal);
      if (!controller.signal.aborted) setData(value);
    } catch (reason) {
      if (controller.signal.aborted) return;
      if (reason instanceof ApiError && reason.status === 401) onUnauthorized();
      else setError(reason instanceof Error ? reason.message : 'Не удалось выполнить поиск.');
    } finally { if (!controller.signal.aborted) setLoading(false); }
  }
  return <Paper withBorder p="lg"><Stack>
    <Title order={3}>Поиск по документам</Title>
    <Text size="sm" c="dimmed">Поиск возвращает фрагменты проиндексированных документов без генерации ответа.</Text>
    <form onSubmit={(event) => void search(event)}><Stack gap="sm">
      <Textarea label="Вопрос" placeholder="Например, как настроить оборудование?" value={query} maxLength={1000}
        required disabled={loading || disabled} onChange={(event) => { setQuery(event.currentTarget.value); setData(null); setError(''); }} />
      <Group align="end">
        <NumberInput label="Количество результатов" value={topK} min={1} max={20} allowDecimal={false} allowNegative={false}
          disabled={loading || disabled} onChange={(value) => { setTopK(typeof value === 'number' ? value : 0); setData(null); }} />
        <Button type="submit" loading={loading} disabled={disabled || loading || !query.trim() || topK < 1 || topK > 20}>Найти</Button>
      </Group>
    </Stack></form>
    <KnowledgeSearchResults data={data} loading={loading} error={error} />
  </Stack></Paper>;
}
