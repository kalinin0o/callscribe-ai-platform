import { useEffect, useState } from 'react';
import { Alert, Badge, Box, Button, Drawer, Group, Loader, Pagination, Paper, Progress, Select, SimpleGrid, Stack, Table, Text, TextInput, Title } from '@mantine/core';
import { analysisApi, type Analysis, type AnalysisResultsPage, type Category } from '../../api/analyses';
import { fileApi, type ImportedFile, type DialogueDetail } from '../../api/files';
import { DialogueView } from '../files/FilePreview';
import { ApiError } from '../../api/client';
import { EmptyState, StatusBadge } from '../../components/ui';
import { categories, categoryColors, categoryGradient, categoryLabels, filterResults, analysisProvider } from './results';

interface ContentProps {
  analysis: Analysis; data: AnalysisResultsPage; page: number; onPageChange: (page: number) => void; onSource?: (id: string) => void;
}
export function AnalysisResultsContent({ analysis, data, page, onPageChange, onSource }: ContentProps) {
  const [query,setQuery]=useState('');
  const [category,setCategory]=useState('all');
  const summary=data.summary;
  const rows=filterResults(data.items,query,category);
  return <Stack gap="lg">
    <Group justify="space-between" align="flex-start"><div><Title order={2}>Результаты анализа</Title><Text c="dimmed" size="sm" mt={6}>Файл: {analysis.file_name}</Text></div><StatusBadge status={analysis.status}/></Group>
    <Paper withBorder p="lg"><Stack gap="sm"><Group justify="space-between"><Text size="xs" c="dimmed">LLM: {analysisProvider(analysis)} / {analysis.model ?? 'модель не сохранена'}</Text><Text size="xs" c="dimmed">{new Date(analysis.created_at).toLocaleString()}</Text></Group><Text fw={500} style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>Вопрос: {analysis.question || 'Не указан'}</Text><Progress value={analysis.progress} size={5}/><Text size="xs" c="dimmed">Прогресс: {analysis.progress}%</Text></Stack></Paper>
    {analysis.status!=='succeeded' && <Alert color="yellow">Частичные результаты · прогресс {analysis.progress}%. {analysis.error || 'Задача ещё не завершена.'}</Alert>}
    {(analysis.provider==='mock' || analysis.result?.handler==='mock-llm') && <Alert color="yellow" title="Тестовые результаты" role="note">Результаты mock-провайдера тестовые и не являются смысловой оценкой диалогов.</Alert>}
    {summary ? <><Text fw={600}>Обработано диалогов: {summary.total_dialogues}</Text><div className="results-summary">
      <Paper withBorder p="lg"><Text fw={600} size="sm" mb="lg">Распределение ответов</Text><Group justify="center"><Box className="distribution-chart" role="img" aria-label={`Распределение категорий: ${categories.map(key=>`${categoryLabels[key]} — ${summary.counts[key]}`).join(', ')}`} style={{background:categoryGradient(summary)}}><div className="distribution-center"><Text className="metric-value">{summary.total_dialogues}</Text><Text size="xs" c="dimmed">диалогов</Text></div></Box></Group></Paper>
      <SimpleGrid cols={{base:1,xs:3}}>{categories.map(key=><Paper key={key} withBorder p="lg"><Stack gap="xs"><Group gap="xs"><Box w={8} h={8} style={{background:categoryColors[key],borderRadius:'50%'}}/><Text size="sm" c="dimmed">{categoryLabels[key]}</Text></Group><Text className="metric-value" mt="md">{summary.counts[key]}</Text><Text size="sm" fw={500}>{summary.percentages[key].toLocaleString('ru-RU',{maximumFractionDigits:2})}%</Text><Text size="xs" c="dimmed">от обработанных диалогов</Text></Stack></Paper>)}</SimpleGrid>
    </div></> : <Alert color="blue">Для этого запуска сводка классификации отсутствует.</Alert>}
    <Paper withBorder className="history-panel"><Stack p="lg" gap="md"><Group justify="space-between"><Title order={3} size="h4">Результаты по диалогам</Title><Text size="xs" c="dimmed">Всего записей: {data.total}</Text></Group><div className="results-toolbar"><TextInput aria-label="Поиск результатов на странице" placeholder="ID диалога или текст объяснения…" value={query} onChange={event=>setQuery(event.currentTarget.value)} style={{flex:1,minWidth:200}}/><Select aria-label="Категория результатов на странице" value={category} allowDeselect={false} data={[{value:'all',label:'Все категории'},...categories.map(key=>({value:key,label:categoryLabels[key]}))]} onChange={value=>setCategory(value || 'all')}/></div><Text size="xs" c="dimmed">Поиск и фильтр применяются к текущей странице. Статистика выше относится ко всему отчёту.</Text></Stack>
      {data.total===0 ? <EmptyState title="Результатов по отдельным диалогам нет" description="Результатов по отдельным диалогам нет. Старый запуск мог только подсчитывать записи." icon="analytics"/> : <>
        <Table.ScrollContainer minWidth={700}><Table highlightOnHover><Table.Thead><Table.Tr><Table.Th>Диалог</Table.Th><Table.Th>Категория</Table.Th><Table.Th>Объяснение LLM</Table.Th></Table.Tr></Table.Thead><Table.Tbody>{rows.map(item=><Table.Tr key={item.dialogue_id} onClick={()=>onSource?.(item.dialogue_id)} style={{cursor:onSource?'pointer':undefined}}><Table.Td miw={160}><Text size="sm" fw={500}>{item.external_id ?? item.dialogue_id}</Text>{item.provider && <Text size="xs" c="dimmed">{item.provider} / {item.model}</Text>}{item.prompt_version && <Text size="xs" c="dimmed">Промпт: {item.prompt_version}</Text>}{onSource && <Button size="xs" variant="subtle" onClick={event=>{event.stopPropagation();onSource(item.dialogue_id);}}>Открыть диалог</Button>}</Table.Td><Table.Td><Badge color={categoryColors[item.category]} variant="light">{categoryLabels[item.category]}</Badge></Table.Td><Table.Td><Text size="sm" className="explanation-cell">{item.explanation}</Text></Table.Td></Table.Tr>)}</Table.Tbody></Table></Table.ScrollContainer>
        {rows.length===0 && <Text p="lg" c="dimmed">На этой странице нет результатов, соответствующих фильтру.</Text>}
      </>}
      <Group justify="space-between" className="table-pagination"><Text size="xs" c="dimmed">Показано: {rows.length} из {data.items.length} на странице</Text><Pagination aria-label="Страницы результатов" total={Math.max(1,Math.ceil(data.total/data.limit))} value={page} onChange={value=>{setQuery('');setCategory('all');onPageChange(value);}}/></Group>
    </Paper>
  </Stack>;
}
export function ResultsState({loading,error,onRetry,children}:{loading:boolean;error:string;onRetry:()=>void;children:React.ReactNode}) {
  if(loading)return <Group role="status"><Loader aria-label="Загрузка результатов"/><Text>Загружаем результаты…</Text></Group>;
  if(error)return <Stack><Alert color="red" role="alert">{error}</Alert><Button variant="light" onClick={onRetry}>Повторить загрузку</Button></Stack>;
  return children;
}
export function AnalysisResults({workspace,analysis,onBack,onUnauthorized,onResume,actionError=''}:{actionError?:string;workspace:string;analysis:Analysis;onBack:()=>void;onUnauthorized:()=>void;csrf?:string;onResume?:()=>Promise<void>}) {
  const [current,setCurrent]=useState(analysis);
  const [source,setSource]=useState<{file:ImportedFile;dialogue:DialogueDetail}|null>(null);
  const [sourceId,setSourceId]=useState<string|null>(null);
  const [sourceError,setSourceError]=useState('');const [sourceLoading,setSourceLoading]=useState(false);
  const [data,setData]=useState<AnalysisResultsPage|null>(null);const [page,setPage]=useState(1);
  const [loading,setLoading]=useState(true);const [error,setError]=useState('');const [reload,setReload]=useState(0);const [resuming,setResuming]=useState(false);
  useEffect(()=>{
    if(!sourceId)return;const c=new AbortController();setSourceLoading(true);setSourceError('');setSource(null);
    void Promise.all([fileApi.get(workspace,analysis.file_id),fileApi.dialogue(workspace,analysis.file_id,sourceId,1,c.signal)]).then(([file,dialogue])=>{if(!c.signal.aborted)setSource({file,dialogue});}).catch(reason=>{if(c.signal.aborted)return;if(reason instanceof ApiError && reason.status===401)onUnauthorized();else setSourceError(reason instanceof ApiError && reason.status===404?'Исходный файл или диалог удалён либо недоступен.':'Не удалось открыть исходный диалог.');}).finally(()=>{if(!c.signal.aborted)setSourceLoading(false);});return()=>c.abort();
  },[sourceId,workspace,analysis.file_id,onUnauthorized]);
  useEffect(()=>{
    const c=new AbortController();let timer:ReturnType<typeof setTimeout>;setLoading(true);setError('');
    async function load(){try{
      const value=await analysisApi.get(workspace,analysis.analysis_id,c.signal);if(c.signal.aborted)return;setCurrent(value);
      const result=value.status==='queued'?{items:[],total:0,offset:0,limit:20,summary:null}:await analysisApi.results(workspace,analysis.analysis_id,page,c.signal);
      if(c.signal.aborted)return;setData(result);setError('');if(value.status==='running' || value.status==='queued')timer=setTimeout(()=>void load(),2500);
    }catch(reason){if(c.signal.aborted)return;if(reason instanceof ApiError && reason.status===401)onUnauthorized();else setError(reason instanceof Error?reason.message:'Не удалось загрузить результаты.');}finally{if(!c.signal.aborted)setLoading(false);}}
    void load();return()=>{c.abort();clearTimeout(timer);};
  },[workspace,analysis.analysis_id,page,reload,onUnauthorized]);
  const row=data?.items.find(item=>item.dialogue_id===sourceId);
  return <Stack mt="lg" gap="lg"><Group justify="space-between"><Button variant="subtle" onClick={onBack}>← История анализов</Button><Group><Button variant="default" size="xs" onClick={()=>setReload(x=>x+1)}>Обновить отчёт</Button>{current.status==='failed' && onResume && <Button loading={resuming} onClick={()=>{setResuming(true);void onResume().finally(()=>setResuming(false));}}>Продолжить анализ</Button>}</Group></Group>
    {actionError && <Alert color="red" role="alert">{actionError}</Alert>}
    <ResultsState loading={loading} error={error} onRetry={()=>setReload(x=>x+1)}>{data && <AnalysisResultsContent analysis={current} data={data} page={page} onPageChange={setPage} onSource={setSourceId}/>}</ResultsState>
    <Drawer opened={sourceId!==null} onClose={()=>setSourceId(null)} position="right" size="lg" title="Детали диалога" padding="lg"><Stack gap="lg"><Button variant="subtle" onClick={()=>setSourceId(null)}>Закрыть исходный диалог</Button>{row && <Paper withBorder p="md"><Stack gap="sm"><Group justify="space-between"><Text fw={600}>{row.external_id ?? row.dialogue_id}</Text><Badge color={categoryColors[row.category as Category]}>{categoryLabels[row.category]}</Badge></Group><Text className="explanation-cell">{row.explanation}</Text><div className="source-metadata"><Text size="xs">ID: {row.dialogue_id}</Text><Text size="xs">Провайдер: {row.provider ?? current.provider ?? 'не сохранён'} / {row.model ?? current.model ?? 'не сохранена'}</Text><Text size="xs">Промпт: {row.prompt_version ?? 'версия не сохранена'}</Text></div></Stack></Paper>}{sourceLoading && <Loader aria-label="Загрузка исходного диалога"/>}{sourceError && <Alert color="yellow">{sourceError}</Alert>}{source && <DialogueView key={sourceId} workspace={workspace} file={source.file} dialogue={source.dialogue} onUnauthorized={onUnauthorized}/>}</Stack></Drawer>
  </Stack>;
}
