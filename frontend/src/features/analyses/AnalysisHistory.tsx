import { useEffect, useState } from 'react';
import { Alert, Badge, Button, Group, Loader, Pagination, Paper, Progress, Stack, Table, Text, Title } from '@mantine/core';
import { analysisApi, type Analysis } from '../../api/analyses';
import { AnalysisResults } from './AnalysisResults';
import { hasAnalysisResults, analysisProvider } from './results';
import { EmptyState, StatusBadge } from '../../components/ui';
import { ApiError } from '../../api/client';
import type { Page } from '../../api/files';

const labels = { queued: 'В очереди', running: 'Выполняется', succeeded: 'Завершён', failed: 'Ошибка' };
const colors = { queued: 'gray', running: 'blue', succeeded: 'teal', failed: 'red' };

export function AnalysisHistory({ workspace, refresh, csrf, onUnauthorized, onReport }: { onReport?: (opened:boolean)=>void; workspace: string; refresh: number; csrf: string; onUnauthorized: () => void }) {
  const [resuming, setResuming] = useState(false);
  const [selected, setSelected] = useState<Analysis | null>(null);
  useEffect(()=>{onReport?.(Boolean(selected));},[selected,onReport]);
  const [page, setPage] = useState(1);
  const [data, setData] = useState<Page<Analysis> | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [reload, setReload] = useState(0);
  useEffect(() => { setPage(1); }, [refresh]);
  useEffect(() => {
    if (selected) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof window.setTimeout> | undefined;
    setLoading(true); setError('');
    async function load() {
      if (document.hidden) { timer = window.setTimeout(() => void load(), 2000); return; }
      try {
        const value = await analysisApi.list(workspace, page, controller.signal);
        if (controller.signal.aborted) return;
        setData(value); setError('');
        if (value.items.some((item) => item.status === 'queued' || item.status === 'running')) {
          timer = window.setTimeout(() => void load(), 2000);
        }
      } catch (reason) {
        if (controller.signal.aborted) return;
        if (reason instanceof ApiError && reason.status === 401) { onUnauthorized(); return; }
        setError(reason instanceof Error ? reason.message : 'Не удалось загрузить историю анализов.');
        timer = window.setTimeout(() => void load(), 5000);
      } finally { if (!controller.signal.aborted) setLoading(false); }
    }
    void load();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [workspace, page, refresh, reload, onUnauthorized, selected]);

  async function resume(item: Analysis) {
    if (resuming) return false;
    if (item.uncertain_calls && !window.confirm('Предыдущий LLM-вызов мог быть выполнен и оплачен без сохранения ответа. Продолжение может повторить такой вызов. Продолжить?')) return false;
    setResuming(true); setError('');
    try { await analysisApi.resume(workspace, item.analysis_id, csrf, Boolean(item.uncertain_calls)); setReload((value) => value + 1); return true; }
    catch (reason) { if (reason instanceof ApiError && reason.status === 401) onUnauthorized(); else setError(reason instanceof Error ? reason.message : 'Не удалось продолжить анализ'); return false; }
    finally { setResuming(false); }
  }
  if (selected) return <AnalysisResults key={selected.analysis_id} workspace={workspace} analysis={selected} onBack={() => setSelected(null)} onUnauthorized={onUnauthorized} csrf={csrf} actionError={error} onResume={async()=>{if(selected && await resume(selected))setSelected(null);}} />;

  return <Paper withBorder mt="xl" className="history-panel">
    <Group justify="space-between" p="lg"><div><Title order={2} size="h4">История анализов</Title><Text size="xs" c="dimmed" mt={4}>Сохранённые отчёты и текущие задачи</Text></div><Button size="xs" variant="default" onClick={()=>setReload(value=>value+1)}>Обновить историю</Button></Group>
    {error && <Alert m="md" color="red" role="alert">{error}</Alert>}
    {loading ? <Loader m="lg" aria-label="Загрузка анализов"/> : data && <>
      {data.total===0 ? <EmptyState title="Запусков пока нет" description="Выберите файл и задайте вопрос, чтобы получить первый отчёт." icon="analytics"/> : <Table.ScrollContainer minWidth={1000}><Table highlightOnHover>
        <Table.Thead><Table.Tr><Table.Th>Файл</Table.Th><Table.Th>Вопрос</Table.Th><Table.Th>Модель</Table.Th><Table.Th>Статус</Table.Th><Table.Th>Прогресс</Table.Th><Table.Th>Дата</Table.Th><Table.Th>Действия</Table.Th></Table.Tr></Table.Thead>
        <Table.Tbody>{data.items.map(item=><Table.Tr key={item.analysis_id}>
          <Table.Td className="table-file"><Text fw={500} size="sm">{item.file_name}</Text></Table.Td>
          <Table.Td className="table-question"><Text size="xs" lineClamp={2} title={item.question || undefined}>{item.question || 'Не указан'}</Text>{item.error && <Text size="xs" c="red" mt={4}>{item.error}</Text>}</Table.Td>
          <Table.Td className="table-model"><Text size="xs" fw={500}>{analysisProvider(item)}</Text><Text size="xs" c="dimmed">{item.model ?? 'Модель не сохранена'}</Text></Table.Td>
          <Table.Td><StatusBadge status={item.status}/></Table.Td>
          <Table.Td miw={110}><Group justify="space-between" mb={4}><Text size="xs">{item.progress}%</Text></Group><Progress value={item.progress} color={colors[item.status]} size={5} aria-label={`Прогресс анализа: ${item.progress}%`}/></Table.Td>
          <Table.Td><Text size="xs" style={{whiteSpace:'nowrap'}}>{new Date(item.created_at).toLocaleDateString()}</Text><Text size="xs" c="dimmed">{new Date(item.created_at).toLocaleTimeString()}</Text></Table.Td>
          <Table.Td><Stack gap={5}>{(hasAnalysisResults(item) || (item.status==='failed' && Boolean(item.question))) ? <Button size="xs" variant="light" onClick={()=>setSelected(item)}>Посмотреть результаты</Button> : <Button size="xs" variant="subtle" onClick={()=>setSelected(item)}>Открыть</Button>}
          {item.status==='failed' && <Button size="xs" variant="subtle" disabled={resuming} onClick={()=>void resume(item)}>Продолжить анализ</Button>}</Stack></Table.Td>
        </Table.Tr>)}</Table.Tbody>
      </Table></Table.ScrollContainer>}
      <Group justify="space-between" className="table-pagination"><Text size="xs" c="dimmed">Всего запусков: {data.total}</Text><Pagination total={Math.max(1,Math.ceil(data.total/20))} value={page} onChange={setPage}/></Group>
    </>}
  </Paper>;
}
