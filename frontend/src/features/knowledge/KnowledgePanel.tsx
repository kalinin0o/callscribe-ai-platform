import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
import { Alert, Badge, Button, FileInput, Group, Loader, Modal, Pagination, Paper, Stack, Table, Tabs, Text, Textarea, TextInput, Title } from '@mantine/core';
import { EmptyState, Icon } from '../../components/ui';
import { ApiError } from '../../api/client';
import { KnowledgeSearch } from './KnowledgeSearch';
import { KnowledgeAsk } from './KnowledgeAsk';
import { knowledgeApi, type KnowledgeBase, type KnowledgeDocument } from '../../api/knowledge';
import type { Page } from '../../api/files';

interface Props { workspace: string; csrf: string; onUnauthorized: () => void; agentOnly?: boolean }

export function KnowledgeState({ loading, error, onRetry, children }: {
  loading: boolean; error: string; onRetry: () => void; children: ReactNode;
}) {
  if (loading) return <Loader aria-label="Загрузка базы знаний" />;
  if (error) return <Stack><Alert color="red" role="alert">{error}</Alert><Button onClick={onRetry}>Повторить</Button></Stack>;
  return children;
}

export function KnowledgeListContent({ data, busy, onOpen, onRemove }: {
  data: Page<KnowledgeBase>; busy: boolean; onOpen: (item: KnowledgeBase) => void; onRemove: (item: KnowledgeBase) => void;
}) {
  return <div className="knowledge-grid">
    {data.total === 0 && <EmptyState title="Баз знаний пока нет" description="Создайте первую базу и добавьте документы вашей команды." icon="knowledge"/>}
    {data.items.map((item) => <Paper withBorder p="lg" className="knowledge-card" key={item.id}><Stack gap="xs">
      <Group gap="sm"><Icon name="knowledge"/><Text fw={600} style={{ overflowWrap: 'anywhere' }}>{item.name}</Text></Group>
      <Text size="sm" style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{item.description || 'Описание не добавлено'}</Text>
      <Text size="xs" c="dimmed">Создана: {new Date(item.created_at).toLocaleDateString()}</Text>
      {item.deleting && <Alert color="yellow">Удаление не завершено. Повторите удаление базы.</Alert>}
      <Group><Button variant="light" disabled={busy || item.deleting} onClick={() => onOpen(item)}>Открыть</Button>
        <Button variant="subtle" color="red" disabled={busy} onClick={() => onRemove(item)}>Удалить базу</Button></Group>
    </Stack></Paper>)}
  </div>;
}

export function KnowledgeCreateForm({name,description,busy,onName,onDescription,onSubmit}:{name:string;description:string;busy:boolean;onName:(value:string)=>void;onDescription:(value:string)=>void;onSubmit:(event:FormEvent)=>void}) {
  return <form onSubmit={onSubmit}><Stack gap="sm"><TextInput label="Название базы знаний" value={name} required maxLength={120} disabled={busy} onChange={event=>onName(event.currentTarget.value)}/><Textarea label="Описание" value={description} maxLength={2000} disabled={busy} onChange={event=>onDescription(event.currentTarget.value)}/><Button type="submit" loading={busy} disabled={busy || !name.trim()}>Создать базу</Button></Stack></form>;
}

export function KnowledgePanel({ workspace, csrf, onUnauthorized, agentOnly=false }: Props) {
  const [creating,setCreating]=useState(false);
  const [selected, setSelected] = useState<KnowledgeBase | null>(null);
  const [data, setData] = useState<Page<KnowledgeBase> | null>(null);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [actionError, setActionError] = useState('');
  const [busy, setBusy] = useState(false);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [remove, setRemove] = useState<KnowledgeBase | null>(null);
  const [reload, setReload] = useState(0);
  function fail(reason: unknown) {
    if (reason instanceof ApiError && reason.status === 401) onUnauthorized();
    else setActionError(reason instanceof Error ? reason.message : 'Не удалось выполнить операцию.');
  }
  useEffect(() => {
    if (selected) return;
    const controller = new AbortController(); setLoading(true); setError('');
    void knowledgeApi.list(workspace, page, controller.signal).then((value) => { if (!controller.signal.aborted) setData(value); })
      .catch((reason: unknown) => {
        if (controller.signal.aborted) return;
        if (reason instanceof ApiError && reason.status === 401) onUnauthorized();
        else setError(reason instanceof Error ? reason.message : 'Не удалось загрузить базы знаний.');
      }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [workspace, page, reload, selected, onUnauthorized]);
  async function create(event: FormEvent) {
    event.preventDefault(); if (busy || !name.trim()) return;
    setBusy(true); setActionError('');
    try {
      await knowledgeApi.create(workspace, name.trim(), description.trim(), csrf);
      setName(''); setDescription(''); setCreating(false); setPage(1); setReload((value) => value + 1);
    } catch (reason) { fail(reason); } finally { setBusy(false); }
  }
  async function confirmDelete() {
    if (!remove || busy) return; setBusy(true); setActionError('');
    try {
      await knowledgeApi.remove(workspace, remove.id, csrf); setRemove(null); setPage(1); setReload((value) => value + 1);
    } catch (reason) { fail(reason); } finally { setBusy(false); }
  }
  if (selected) return <KnowledgeDetails workspace={workspace} csrf={csrf} onUnauthorized={onUnauthorized}
    knowledge={selected} agentOnly={agentOnly} onBack={() => { setSelected(null); setActionError(''); }} />;
  return <Stack mt="lg">
    <Group justify="space-between"><div><Title order={2} size="h4">{agentOnly ? 'Выберите базу для AI-агента' : 'AI Knowledge — базы знаний'}</Title><Text size="sm" c="dimmed" mt={4}>Загружайте и индексируйте документы для поиска по содержимому.</Text></div><Button onClick={()=>setCreating(true)}>Новая база знаний</Button></Group>
    {actionError && !creating && <Alert color="red" role="alert">{actionError}</Alert>}
    <Modal opened={creating} onClose={()=>{if(!busy)setCreating(false);}} title="Новая база знаний">{actionError && <Alert color="red" role="alert" mb="sm">{actionError}</Alert>}<KnowledgeCreateForm name={name} description={description} busy={busy} onName={setName} onDescription={setDescription} onSubmit={event=>void create(event)}/></Modal>
    <KnowledgeState loading={loading} error={error} onRetry={() => setReload((value) => value + 1)}>
      {data && <><KnowledgeListContent data={data} busy={busy} onOpen={setSelected} onRemove={(item) => { setRemove(item); setActionError(''); }} />
        <Pagination value={page} total={Math.max(1, Math.ceil(data.total / 20))} onChange={setPage} disabled={busy} /></>}
    </KnowledgeState>
    <Button variant="subtle" disabled={busy} onClick={() => setReload((value) => value + 1)}>Обновить базы знаний</Button>
    <Modal opened={!!remove} onClose={() => { if (!busy) setRemove(null); }} title="Удалить базу знаний?"
      closeOnClickOutside={!busy} closeOnEscape={!busy} withCloseButton={!busy}>
      <Stack><Text>«{remove?.name}» и все её документы и оригиналы файлов будут удалены. Действие нельзя отменить.</Text>
        {actionError && <Alert color="red">{actionError}</Alert>}
        <Group justify="flex-end"><Button variant="default" disabled={busy} onClick={() => setRemove(null)}>Отмена</Button>
          <Button color="red" loading={busy} onClick={() => void confirmDelete()}>Удалить</Button></Group>
      </Stack>
    </Modal>
  </Stack>;
}

const statusLabels = { uploaded: 'Загружен', processing: 'Обрабатывается', indexed: 'Индексирован', failed: 'Ошибка' };
export function KnowledgeDocumentsContent({ data, busy, onRemove, onIndex }: {
  data: Page<KnowledgeDocument>; busy: boolean; onRemove: (item: KnowledgeDocument) => void; onIndex?: (item: KnowledgeDocument) => void;
}) {
  if (data.total === 0) return <Text c="dimmed">Документов пока нет. Загрузите первый документ.</Text>;
  return <Table.ScrollContainer minWidth={750}><Table highlightOnHover>
    <Table.Thead><Table.Tr><Table.Th>Файл</Table.Th><Table.Th>Размер</Table.Th><Table.Th>Дата</Table.Th><Table.Th>Статус</Table.Th><Table.Th>Действия</Table.Th></Table.Tr></Table.Thead>
    <Table.Tbody>{data.items.map((item) => <Table.Tr key={item.id}>
      <Table.Td style={{ overflowWrap: 'anywhere' }}>{item.filename}</Table.Td><Table.Td>{(item.size / 1024).toFixed(1)} КБ</Table.Td>
      <Table.Td>{new Date(item.created_at).toLocaleString()}</Table.Td><Table.Td><Stack gap={4}><Badge variant="light" color={{uploaded:'gray',processing:'blue',indexed:'teal',failed:'red'}[item.status]}>{statusLabels[item.status]}</Badge>
        {item.status === 'processing' && <Text size="xs">{item.index_progress ?? 0}%</Text>}
        <Text size="xs">Чанков: {item.chunk_count ?? 0}</Text>
        {item.index_duration_seconds != null && <Text size="xs">{item.index_duration_seconds.toFixed(1)} с</Text>}
        {item.index_cleanup_pending && <Text size="xs">Ожидается очистка частичного индекса</Text>}
        {item.index_error && <Text size="xs" c="red">{item.index_error}</Text>}
      </Stack></Table.Td>
      <Table.Td><Group gap="xs">
        <Button size="xs" variant="light" disabled={busy || item.status === 'processing' || item.index_cleanup_pending || !onIndex}
          onClick={() => onIndex?.(item)}>{item.status === 'indexed' ? 'Переиндексировать' : 'Индексировать'}</Button>
        <Button size="xs" color="red" variant="subtle" disabled={busy || item.status === 'processing' || item.index_cleanup_pending} onClick={() => onRemove(item)}>Удалить</Button>
      </Group></Table.Td>
    </Table.Tr>)}</Table.Tbody>
  </Table></Table.ScrollContainer>;
}

function KnowledgeDetails({ workspace, csrf, onUnauthorized, knowledge, onBack, agentOnly=false }: Props & { knowledge: KnowledgeBase; onBack: () => void }) {
  const [base, setBase] = useState(knowledge);
  const [data, setData] = useState<Page<KnowledgeDocument> | null>(null);
  const [page, setPage] = useState(1);
  const [file, setFile] = useState<File | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [actionError, setActionError] = useState('');
  const [remove, setRemove] = useState<KnowledgeDocument | null>(null);
  const [reload, setReload] = useState(0);
  function fail(reason: unknown) {
    if (reason instanceof ApiError && reason.status === 401) onUnauthorized();
    else setActionError(reason instanceof Error ? reason.message : 'Не удалось выполнить операцию.');
  }
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setError('');
    void Promise.all([knowledgeApi.get(workspace, knowledge.id, controller.signal), knowledgeApi.documents(workspace, knowledge.id, page, controller.signal)])
      .then(([item, documents]) => { if (!controller.signal.aborted) { setBase(item); setData(documents); } })
      .catch((reason: unknown) => {
        if (controller.signal.aborted) return;
        if (reason instanceof ApiError && reason.status === 401) onUnauthorized();
        else setError(reason instanceof Error ? reason.message : 'Не удалось загрузить документы.');
      }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [workspace, knowledge.id, page, reload, onUnauthorized]);
  useEffect(() => {
    if (!data?.items.some((item) => item.status === 'processing' || item.index_cleanup_pending)) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      if (document.hidden) { timer = setTimeout(() => void poll(), 3000); return; }
      try {
        const value = await knowledgeApi.documents(workspace, knowledge.id, page, controller.signal);
        if (controller.signal.aborted) return;
        setData(value);
      } catch (reason) { if (!controller.signal.aborted) fail(reason); }
      if (!controller.signal.aborted) timer = setTimeout(() => void poll(), 5000);
    }
    timer = setTimeout(() => void poll(), 2000);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [data, workspace, knowledge.id, page]);
  async function startIndex(item: KnowledgeDocument) {
    if (busy) return; setBusy(true); setActionError('');
    try {
      const value = await knowledgeApi.index(workspace, base.id, item.id, csrf);
      setData((current) => current ? { ...current, items: current.items.map((entry) => entry.id === value.id ? value : entry) } : current);
    } catch (reason) { fail(reason); } finally { setBusy(false); }
  }
  async function upload(event: FormEvent) {
    event.preventDefault(); if (!file || busy) return; setBusy(true); setActionError('');
    try {
      await knowledgeApi.upload(workspace, base.id, file, csrf); setFile(null); setPage(1); setReload((value) => value + 1);
    } catch (reason) { fail(reason); } finally { setBusy(false); }
  }
  async function confirmDelete() {
    if (!remove || busy) return; setBusy(true); setActionError('');
    try {
      await knowledgeApi.removeDocument(workspace, base.id, remove.id, csrf); setRemove(null); setPage(1); setReload((value) => value + 1);
    } catch (reason) { fail(reason); } finally { setBusy(false); }
  }
  return <Stack mt="lg">
    <Button variant="subtle" w="fit-content" disabled={busy} onClick={onBack}>← Все базы знаний</Button>
    <Title order={2} style={{ overflowWrap: 'anywhere' }}>{base.name}</Title>
    <Text style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{base.description}</Text>
    {actionError && <Alert color="red" role="alert">{actionError}</Alert>}
    <Tabs defaultValue={agentOnly?'agent':'documents'} keepMounted={false}>
      <Tabs.List className="section-tabs">
        {!agentOnly && <><Tabs.Tab value="documents">Документы {data ? `· ${data.total}` : ''}</Tabs.Tab><Tabs.Tab value="search">Поиск по документам</Tabs.Tab><Tabs.Tab value="rag">Спросить AI</Tabs.Tab></>}
        <Tabs.Tab value="agent">AI-агент</Tabs.Tab>
      </Tabs.List>
      <Tabs.Panel value="rag"><KnowledgeAsk key={`ask-${base.id}`} workspace={workspace} knowledge={base.id} csrf={csrf} disabled={base.deleting} onUnauthorized={onUnauthorized} fixedMode="rag"/></Tabs.Panel>
      <Tabs.Panel value="agent"><KnowledgeAsk key={`agent-${base.id}`} workspace={workspace} knowledge={base.id} csrf={csrf} disabled={base.deleting} onUnauthorized={onUnauthorized} fixedMode="agent"/></Tabs.Panel>
      <Tabs.Panel value="search"><KnowledgeSearch key={base.id} workspace={workspace} knowledge={base.id} csrf={csrf} disabled={base.deleting} onUnauthorized={onUnauthorized}/></Tabs.Panel>
      <Tabs.Panel value="documents"><Paper withBorder p="lg"><Stack gap="lg">
        {base.deleting && <Alert color="yellow">База удаляется. Вернитесь к списку и повторите удаление при необходимости.</Alert>}
        <form onSubmit={event=>void upload(event)}><Group align="end" className="file-upload"><FileInput style={{flex:1,minWidth:200}} label="Документ (PDF, DOCX, TXT, MD)" accept=".pdf,.docx,.txt,.md" value={file} clearable disabled={busy || base.deleting} onChange={setFile}/><Button type="submit" loading={busy && !remove} disabled={busy || !file || base.deleting}>Загрузить документ</Button></Group></form>
        <KnowledgeState loading={loading} error={error} onRetry={()=>setReload(value=>value+1)}>{data && <><KnowledgeDocumentsContent data={data} busy={busy || base.deleting} onIndex={item=>void startIndex(item)} onRemove={item=>{setRemove(item);setActionError('');}}/><Group justify="space-between"><Text size="xs" c="dimmed">Всего документов: {data.total}</Text><Pagination value={page} total={Math.max(1,Math.ceil(data.total/20))} onChange={setPage} disabled={busy}/></Group></>}</KnowledgeState>
        <Button variant="subtle" disabled={busy} onClick={()=>setReload(value=>value+1)}>Обновить документы</Button>
      </Stack></Paper></Tabs.Panel>
    </Tabs>
    <Modal opened={!!remove} onClose={() => { if (!busy) setRemove(null); }} title="Удалить документ?"
      closeOnClickOutside={!busy} closeOnEscape={!busy} withCloseButton={!busy}>
      <Stack><Text>«{remove?.filename}» и оригинальный файл будут удалены.</Text>
        {actionError && <Alert color="red">{actionError}</Alert>}
        <Group justify="flex-end"><Button variant="default" disabled={busy} onClick={() => setRemove(null)}>Отмена</Button>
          <Button color="red" loading={busy} onClick={() => void confirmDelete()}>Удалить</Button></Group>
      </Stack>
    </Modal>
  </Stack>;
}
