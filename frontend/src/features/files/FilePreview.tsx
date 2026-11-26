import { useEffect, useState } from 'react';
import { Alert, Button, Group, Loader, Pagination, Paper, Stack, Text, Title } from '@mantine/core';
import { ApiError } from '../../api/client';
import { fileApi, type Dialogue, type DialogueDetail, type ImportedFile, type Page } from '../../api/files';

interface Props { workspace: string; file: ImportedFile; onUnauthorized: () => void }

export function DialogueView({ workspace, file, dialogue, onUnauthorized }: Props & { dialogue: Dialogue }) {
  const [page, setPage] = useState(1);
  const [data, setData] = useState<DialogueDetail | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [reload, setReload] = useState(0);
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setError('');
    void fileApi.dialogue(workspace, file.id, dialogue.id, page, controller.signal).then((value) => {
      if (!controller.signal.aborted) setData(value);
    }).catch((reason: unknown) => {
      if (controller.signal.aborted) return;
      if (reason instanceof ApiError && reason.status === 401) onUnauthorized();
      else setError(reason instanceof Error ? reason.message : 'Ошибка загрузки реплик.');
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [workspace, file.id, dialogue.id, page, reload, onUnauthorized]);
  return <Stack>
    <Title order={3}>Диалог: {dialogue.external_id}</Title>
    {loading ? <Loader aria-label="Загрузка реплик" /> : error ? <>
      <Alert color="red" role="alert">{error}</Alert><Button variant="light" onClick={() => setReload((value) => value + 1)}>Повторить</Button>
    </> : data && <>
      {data.utterances.map((line) => <Paper withBorder p="sm" key={line.position}>
        {line.role && <Text fw={600}>{line.role}</Text>}
        {line.metadata && <details><summary>Метаданные реплики</summary>
          {Object.entries(line.metadata).map(([key, value]) => <Text key={key} size="xs" c="dimmed" style={{ overflowWrap: 'anywhere' }}>
            {key}: {typeof value === 'object' ? JSON.stringify(value) : String(value)}
          </Text>)}
        </details>}
        <Text style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{line.text}</Text>
      </Paper>)}
      <Pagination total={Math.max(1, Math.ceil(data.utterance_count / 50))} value={page} onChange={setPage} />
    </>}
  </Stack>;
}

export function FilePreview({ workspace, file, onUnauthorized }: Props) {
  const [page, setPage] = useState(1);
  const [data, setData] = useState<Page<Dialogue> | null>(null);
  const [selected, setSelected] = useState<Dialogue | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [reload, setReload] = useState(0);
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setError('');
    void fileApi.dialogues(workspace, file.id, page, controller.signal).then((value) => {
      if (!controller.signal.aborted) setData(value);
    }).catch((reason: unknown) => {
      if (controller.signal.aborted) return;
      if (reason instanceof ApiError && reason.status === 401) onUnauthorized();
      else setError(reason instanceof Error ? reason.message : 'Ошибка загрузки диалогов.');
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [workspace, file.id, page, reload, onUnauthorized]);
  return <Stack>
    <Title order={2} style={{ overflowWrap: 'anywhere' }}>{file.name}</Title>
    {selected ? <>
      <Button variant="subtle" onClick={() => setSelected(null)}>← Все диалоги файла</Button>
      <DialogueView key={selected.id} workspace={workspace} file={file} dialogue={selected} onUnauthorized={onUnauthorized} />
    </> : loading ? <Loader aria-label="Загрузка диалогов" /> : error ? <>
      <Alert color="red" role="alert">{error}</Alert><Button variant="light" onClick={() => setReload((value) => value + 1)}>Повторить</Button>
    </> : data && <>
      <Text c="dimmed">Диалогов: {data.total}</Text>
      {data.items.map((dialogue) => <Paper key={dialogue.id} withBorder p="sm">
        <Group justify="space-between">
          <Text style={{ overflowWrap: 'anywhere' }}>{dialogue.external_id} · реплик: {dialogue.utterance_count}</Text>
          <Button size="xs" variant="light" onClick={() => setSelected(dialogue)}>Открыть</Button>
        </Group>
      </Paper>)}
      <Pagination total={Math.max(1, Math.ceil(data.total / 20))} value={page} onChange={setPage} />
    </>}
  </Stack>;
}
