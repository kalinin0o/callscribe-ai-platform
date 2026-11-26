import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Alert, Button, FileInput, Group, Loader, Modal, Pagination, Paper, Stack, Text, Textarea, Title } from '@mantine/core';
import { analysisApi } from '../../api/analyses';
import { defaultSelection, llmApi, selectedModel, type LLMSelection, type ModelCatalog } from '../../api/llm';
import { LLMSelectionFields } from '../analyses/LLMSelection';
import { Icon, EmptyState } from '../../components/ui';
import { ApiError } from '../../api/client';
import { fileApi, type ImportedFile, type Page } from '../../api/files';
import { FilePreview } from './FilePreview';

export function FilePanel({ workspace, csrf, onUnauthorized, onAnalysisCreated }: { workspace: string; csrf: string; onUnauthorized: () => void; onAnalysisCreated: () => void }) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const pending = useRef<{ fingerprint: string; key: string } | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [data, setData] = useState<Page<ImportedFile> | null>(null);
  const [preview, setPreview] = useState<ImportedFile | null>(null);
  const [remove, setRemove] = useState<ImportedFile | null>(null);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [starting, setStarting] = useState<string | null>(null);
  const [notice, setNotice] = useState('');
  const [question, setQuestion] = useState('');
  const [selection, setSelection] = useState<LLMSelection>(defaultSelection);
  const [catalog, setCatalog] = useState<ModelCatalog | null>(null);
  const [modelsError, setModelsError] = useState('');
  const [modelsReload, setModelsReload] = useState(0);
  useEffect(() => {
    const controller = new AbortController(); setModelsError(''); setCatalog(null);
    void llmApi.models(controller.signal).then((value) => { if (!controller.signal.aborted) setCatalog(value); })
      .catch((reason: unknown) => {
        if (controller.signal.aborted) return;
        if (reason instanceof ApiError && reason.status === 401) onUnauthorized();
        else setModelsError('Не удалось загрузить список LLM-моделей.');
      });
    return () => controller.abort();
  }, [onUnauthorized, modelsReload]);
  const [reload, setReload] = useState(0);
  function fail(reason: unknown) {
    if (reason instanceof ApiError && reason.status === 401) onUnauthorized();
    else setError(reason instanceof Error ? reason.message : 'Не удалось выполнить запрос.');
  }
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setError('');
    void fileApi.list(workspace, page, controller.signal).then((value) => {
      if (!controller.signal.aborted) setData(value);
    }).catch((reason: unknown) => {
      if (controller.signal.aborted) return;
      if (reason instanceof ApiError && reason.status === 401) onUnauthorized();
      else setError('Не удалось загрузить список файлов.');
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [workspace, page, reload, onUnauthorized]);
  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (!file || busy) return;
    setBusy(true); setError('');
    try {
      await fileApi.upload(workspace, file, csrf); setFile(null); setPage(1); setReload((value) => value + 1);
    } catch (reason) { fail(reason); }
    finally { setBusy(false); }
  }
  async function confirmRemove() {
    if (!remove || busy) return; setBusy(true); setError('');
    try {
      await fileApi.remove(workspace, remove.id, csrf); setRemove(null);
      setPage(1); setReload((value) => value + 1);
    } catch (reason) { fail(reason); }
    finally { setBusy(false); }
  }
  async function startAnalysis(item: ImportedFile) {
    if (busy || !question.trim() || !selectedModel(catalog, selection)?.configured) return; setBusy(true); setStarting(item.id); setError(''); setNotice('');
    try {
      const fingerprint = JSON.stringify([workspace, item.id, question.trim(), selection]);
      if (pending.current?.fingerprint !== fingerprint) pending.current = { fingerprint, key: crypto.randomUUID() };
      await analysisApi.create(workspace, item.id, csrf, question.trim(), selection, pending.current.key);
      pending.current = null;
      setNotice('Задача создана. Статус отображается в истории анализов.');
      onAnalysisCreated();
    } catch (reason) { fail(reason); }
    finally { setBusy(false); setStarting(null); }
  }
  async function download(item: ImportedFile) {
    if (busy) return; setBusy(true); setError('');
    try { await fileApi.download(workspace, item); }
    catch (reason) { fail(reason); }
    finally { setBusy(false); }
  }
  if (preview) return <Stack>
    <Button variant="subtle" onClick={() => setPreview(null)}>← Все файлы</Button>
    <FilePreview key={preview.id} workspace={workspace} file={preview} onUnauthorized={onUnauthorized} />
  </Stack>;
  const selected = data?.items.find(item=>item.id===selectedId) ?? data?.items[0];
  return <Stack gap="lg">
    {error && <Alert color="red" role="alert">{error}</Alert>}
    {notice && <Alert color="blue" role="status">{notice}</Alert>}
    <div className="analytics-workbench"><section className="panel-card">
      <Group justify="space-between" mb="md"><Title order={2} size="h4">Excel-файлы</Title><Text size="xs" c="dimmed">{data ? `${data.total} файлов` : 'Загрузка…'}</Text></Group>
      <form onSubmit={(event)=>void upload(event)}><Stack gap="sm" className="file-upload" onDragOver={event=>event.preventDefault()} onDrop={event=>{event.preventDefault();if(busy)return;const incoming=event.dataTransfer.files[0];if(incoming?.name.toLowerCase().endsWith('.xlsx'))setFile(incoming);else setError('Поддерживаются только файлы .xlsx');}}>
        <Group wrap="nowrap"><Icon name="upload" size={26}/><div><Text fw={600} size="sm">Перетащите Excel сюда</Text><Text size="xs" c="dimmed">или выберите файл на компьютере · XLSX</Text></div></Group>
        <FileInput label="Excel (.xlsx)" accept=".xlsx" value={file} onChange={setFile} disabled={busy} clearable/>
        <Button type="submit" loading={busy && remove===null && starting===null} disabled={!file || busy || loading}>Загрузить и обработать</Button>
      </Stack></form>
      <Text size="xs" c="dimmed" mt="sm" mb="lg">УТ / Диалог · УТ клиента / Реплика / Роль · Infinity</Text>
      {loading ? <Loader aria-label="Загрузка списка файлов"/> : data && <>
        {data.total===0 && <EmptyState title="Файлов пока нет" description="Загрузите Excel с диалогами. После обработки он появится здесь." icon="analytics"/>}
        <div className="file-list">{data.items.map(item=><div key={item.id} className={`file-row ${selected?.id===item.id?'file-selected':''}`}>
          <Group justify="space-between" align="flex-start"><div><Text fw={600} size="sm" style={{overflowWrap:'anywhere'}}>{item.name}</Text><Text size="xs" c="dimmed" mt={4}>{(item.size_bytes/1024).toFixed(1)} КБ · диалогов: {item.dialogue_count} · реплик: {item.utterance_count}</Text></div><Button size="xs" variant={selected?.id===item.id?'light':'default'} disabled={busy} onClick={()=>setSelectedId(item.id)}>{selected?.id===item.id?'Выбран':'Выбрать'}</Button></Group>
          <Group gap="xs" mt="sm"><Button size="xs" variant="subtle" disabled={busy} onClick={()=>setPreview(item)}>Предпросмотр</Button><Button size="xs" variant="subtle" disabled={busy} onClick={()=>void download(item)}>Скачать</Button><Button size="xs" color="red" variant="subtle" disabled={busy} onClick={()=>{setRemove(item);setError('');}}>Удалить</Button></Group>
        </div>)}</div>
        <Group justify="space-between" mt="lg"><Pagination total={Math.max(1,Math.ceil(data.total/20))} value={page} onChange={setPage} disabled={busy}/><Button size="xs" variant="subtle" disabled={busy} onClick={()=>setReload(value=>value+1)}>Обновить список</Button></Group>
      </>}
    </section>
    <section className="panel-card config-panel"><Stack gap="md">
      <Group gap="sm"><Icon name="agent"/><Title order={2} size="h4">Новый анализ</Title></Group>
      <Text size="sm" c="dimmed">Один вопрос — структурированный ответ по каждому диалогу.</Text>
      <Paper withBorder p="sm"><Text size="xs" c="dimmed">Выбран файл</Text><Text fw={500} size="sm">{selected ? `Файл: ${selected.name}` : 'Сначала загрузите Excel'}</Text></Paper>
      <Textarea label="Вопрос для анализа файла" description="Один вопрос, до 2000 символов." placeholder="Например, предлагал ли оператор дополнительные услуги?" autosize minRows={4} maxRows={10} value={question} maxLength={2000} disabled={busy} onChange={event=>setQuestion(event.currentTarget.value)}/>
      {modelsError ? <Alert color="red">{modelsError}<Button variant="subtle" onClick={()=>setModelsReload(value=>value+1)}>Повторить</Button></Alert> : catalog ? <LLMSelectionFields catalog={catalog} value={selection} disabled={busy} onChange={setSelection}/> : <Loader aria-label="Загрузка LLM-моделей"/>}
      {catalog && <Button size="xs" variant="subtle" disabled={busy} onClick={()=>setModelsReload(value=>value+1)}>Обновить модели</Button>}
      <Button fullWidth size="md" loading={starting!==null} disabled={!selected || busy || !question.trim() || !selectedModel(catalog,selection)?.configured} onClick={()=>{if(selected)void startAnalysis(selected);}}>Запустить анализ</Button>
    </Stack></section></div>
    <Modal opened={remove!==null} onClose={()=>{if(!busy)setRemove(null);}} title="Удалить файл и диалоги?" closeOnClickOutside={!busy} closeOnEscape={!busy} withCloseButton={!busy}>
      <Stack><Text>«{remove?.name}»: исходник и импортированные диалоги будут удалены. Действие нельзя отменить.</Text>{error && <Alert color="red" role="alert">{error}</Alert>}<Group justify="flex-end"><Button variant="default" disabled={busy} onClick={()=>setRemove(null)}>Отмена</Button><Button color="red" loading={busy} onClick={()=>void confirmRemove()}>Удалить</Button></Group></Stack>
    </Modal>
  </Stack>;
}
