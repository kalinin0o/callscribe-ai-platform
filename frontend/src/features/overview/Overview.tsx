import { useEffect, useState } from 'react';
import { Alert, Anchor, Button, Group, Loader, Paper, SimpleGrid, Stack, Table, Text, Title } from '@mantine/core';
import { analysisProvider } from '../analyses/results';
import { analysisApi, type Analysis } from '../../api/analyses';
import { fileApi } from '../../api/files';
import { knowledgeApi } from '../../api/knowledge';
import { ApiError } from '../../api/client';
import { EmptyState, Metric, PageHeading, StatusBadge } from '../../components/ui';
import { sectionPath } from '../../components/navigation';
import type { Workspace } from '../../api/workspaces';
export function Overview({workspaces,workspace,onUnauthorized,ready=true}:{workspaces:Workspace[];workspace?:string;ready?:boolean;onUnauthorized:()=>void}) {
  const [data,setData]=useState<{files:number|null;analyses:number|null;bases:number|null;jobs:Analysis[]}|null>(null);
  const [error,setError]=useState('');const [revision,setRevision]=useState(0);
  useEffect(()=>{
    setData(null);setError('');if(!workspace)return;const c=new AbortController();
    void Promise.allSettled([fileApi.list(workspace,1,c.signal),analysisApi.list(workspace,1,c.signal),knowledgeApi.list(workspace,1,c.signal)]).then(([files,analyses,bases])=>{
      if(c.signal.aborted)return;
      if([files,analyses,bases].some(x=>x.status==='rejected' && x.reason instanceof ApiError && x.reason.status===401)){onUnauthorized();return;}
      if([files,analyses,bases].some(x=>x.status==='rejected'))setError('Часть показателей недоступна. Показаны только полученные данные.');
      setData({files:files.status==='fulfilled'?files.value.total:null,analyses:analyses.status==='fulfilled'?analyses.value.total:null,bases:bases.status==='fulfilled'?bases.value.total:null,jobs:analyses.status==='fulfilled'?analyses.value.items.slice(0,5):[]});
    });return()=>c.abort();
  },[workspace,revision,onUnauthorized]);
  return <Stack gap="lg"><PageHeading title="Обзор платформы" description={workspace?`Данные пространства «${workspaces.find(x=>x.id===workspace)?.name ?? 'Текущее'}»`:'Ваши рабочие пространства и AI-инструменты'} action={<Button variant="default" onClick={()=>setRevision(x=>x+1)}>Обновить</Button>}/>
    {error && <Alert color="yellow">{error}</Alert>}
    <SimpleGrid cols={{base:1,xs:2,lg:4}}><Metric label="Рабочие пространства" value={ready?workspaces.length:'—'} description="Всего доступно вашему аккаунту" icon="workspaces"/><Metric label="Excel-файлы" value={data?.files ?? '—'} description="В выбранном пространстве" icon="analytics"/><Metric label="Анализы" value={data?.analyses ?? '—'} description="Все сохранённые запуски" icon="overview"/><Metric label="Базы знаний" value={data?.bases ?? '—'} description="В выбранном пространстве" icon="knowledge"/></SimpleGrid>
    {!ready ? <Loader aria-label="Загрузка рабочих пространств"/> : !workspace ? <Paper withBorder><EmptyState title="Начните с рабочего пространства" description="Создайте пространство, чтобы загружать диалоги и документы."/><Group justify="center" pb="xl"><Button component="a" href="/app/workspaces">Создать пространство</Button></Group></Paper> : <>
      <SimpleGrid cols={{base:1,md:2}}>{[{title:'Анализ диалогов',description:'Из Excel — в структурированные ответы, категории и статистику.',section:'analytics' as const,icon:'analytics'},{title:'Знания вашей команды',description:'Документы, семантический поиск и ответы с источниками.',section:'knowledge' as const,icon:'knowledge'}].map(x=><Paper withBorder p="xl" key={x.section}><Stack><Title order={3}>{x.title}</Title><Text size="sm" c="dimmed">{x.description}</Text><Anchor href={sectionPath(x.section,workspace)}>Перейти →</Anchor></Stack></Paper>)}</SimpleGrid>
      <Paper withBorder p="lg"><Group justify="space-between" mb="md"><Title order={3}>Последние задачи</Title><Anchor size="sm" href={sectionPath('analytics',workspace)}>Все анализы →</Anchor></Group>
        {!data ? <Loader aria-label="Загрузка обзора"/> : data.analyses===null ? <Text c="dimmed">История временно недоступна.</Text> : data.jobs.length===0 ? <EmptyState title="Задач пока нет" description="После запуска анализа здесь появятся его статус и результат." icon="analytics"/> : <Table.ScrollContainer minWidth={600}><Table highlightOnHover><Table.Thead><Table.Tr><Table.Th>Файл / вопрос</Table.Th><Table.Th>Модель</Table.Th><Table.Th>Статус</Table.Th><Table.Th>Дата</Table.Th></Table.Tr></Table.Thead><Table.Tbody>{data.jobs.map(job=><Table.Tr key={job.analysis_id}><Table.Td><Text fw={500} size="sm">{job.file_name}</Text><Text c="dimmed" size="xs" lineClamp={1}>{job.question || 'Вопрос не указан'}</Text></Table.Td><Table.Td><Text size="xs">{analysisProvider(job)} / {job.model ?? 'не сохранена'}</Text></Table.Td><Table.Td><StatusBadge status={job.status}/></Table.Td><Table.Td><Text size="xs">{new Date(job.created_at).toLocaleString()}</Text></Table.Td></Table.Tr>)}</Table.Tbody></Table></Table.ScrollContainer>}
      </Paper>
    </>}
  </Stack>;
}
