import { useEffect, useState, type FormEvent } from 'react';
import { Alert, Anchor, Button, Group, Loader, Modal, Paper, SimpleGrid, Stack, Text, TextInput, Title } from '@mantine/core';
import { EmptyState, PageHeading } from '../../components/ui';
import { ApiError } from '../../api/client';
import { workspaceApi, type Workspace } from '../../api/workspaces';

interface Props { csrf: string; onUnauthorized: () => void }

export function WorkspaceList({ csrf, onUnauthorized }: Props) {
  const [items, setItems] = useState<Workspace[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [name, setName] = useState('');
  const [rename, setRename] = useState<Workspace | null>(null);
  const [renamed, setRenamed] = useState('');
  const [remove, setRemove] = useState<Workspace | null>(null);
  const [reload, setReload] = useState(0);

  function fail(reason: unknown) {
    if (reason instanceof ApiError && reason.status === 401) onUnauthorized();
    else setError(reason instanceof Error ? reason.message : 'Не удалось связаться с сервером.');
  }

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError('');
    void workspaceApi.list(controller.signal).then((data) => {
      if (!controller.signal.aborted) setItems(data);
    }).catch((reason: unknown) => {
      if (!controller.signal.aborted) {
        if (reason instanceof ApiError && reason.status === 401) onUnauthorized();
        else setError('Не удалось загрузить рабочие пространства.');
      }
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [reload, onUnauthorized]);

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !name.trim()) return;
    setBusy(true); setError('');
    try {
      const item = await workspaceApi.create(name.trim(), csrf);
      setItems((current) => [item, ...current]); setName('');window.dispatchEvent(new Event('workspaces-changed'));
    } catch (reason) { fail(reason); }
    finally { setBusy(false); }
  }

  async function saveRename(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!rename || busy || !renamed.trim()) return;
    setBusy(true); setError('');
    try {
      const item = await workspaceApi.rename(rename.id, renamed.trim(), csrf);
      setItems((current) => current.map((value) => value.id === item.id ? item : value));
      setRename(null);window.dispatchEvent(new Event('workspaces-changed'));
    } catch (reason) { fail(reason); }
    finally { setBusy(false); }
  }

  async function confirmDelete() {
    if (!remove || busy) return;
    setBusy(true); setError('');
    try {
      await workspaceApi.remove(remove.id, csrf);
      setItems((current) => current.filter((value) => value.id !== remove.id));
      setRemove(null);window.dispatchEvent(new Event('workspaces-changed'));
    } catch (reason) { fail(reason); }
    finally { setBusy(false); }
  }

  return <Stack>
    <PageHeading title="Рабочие пространства" description="Отдельный контекст для данных, документов и анализов вашей команды."/>
    {error && <Alert color="red" role="alert">{error}</Alert>}
    <Paper withBorder p="lg"><form onSubmit={(event) => void create(event)}>
      <Group align="end">
        <TextInput label="Название нового пространства" placeholder="Например, отдел продаж"
          required maxLength={120} value={name} disabled={busy || loading}
          onChange={(event) => setName(event.currentTarget.value)} style={{ flex: 1 }} />
        <Button type="submit" loading={busy && !rename && !remove} disabled={loading || busy || !name.trim()}>Создать</Button>
      </Group>
    </form></Paper>
    {loading ? <Loader aria-label="Загрузка рабочих пространств" /> : <>
      {!items.length && !error && <EmptyState title="Рабочих пространств пока нет" description="Создайте первое пространство, чтобы начать анализировать диалоги и документы."/>}
      <Button variant="subtle" onClick={() => setReload((value) => value + 1)} disabled={busy}>Обновить список</Button>
      <SimpleGrid cols={{base:1,md:2,xl:3}}>{items.map((item) => <Paper key={item.id} withBorder p="md" radius="md">
        <Stack gap="xs">
          <Anchor href={`/workspaces/${item.id}`} style={{ overflowWrap: 'anywhere' }}>{item.name}</Anchor>
          <Text size="xs" c="dimmed">Создано: {new Date(item.created_at).toLocaleString()}</Text>
          <Group>
            <Button variant="light" size="xs" disabled={busy} onClick={() => { setRename(item); setRenamed(item.name); setError(''); }}>Переименовать</Button>
            <Button color="red" variant="subtle" size="xs" disabled={busy} onClick={() => { setRemove(item); setError(''); }}>Удалить</Button>
          </Group>
        </Stack>
      </Paper>)}</SimpleGrid>
    </>}
    <Modal opened={rename !== null} onClose={() => { if (!busy) setRename(null); }} title="Переименовать пространство"
      closeOnClickOutside={!busy} closeOnEscape={!busy} withCloseButton={!busy}>
      <form onSubmit={(event) => void saveRename(event)}><Stack>
        {error && <Alert color="red" role="alert">{error}</Alert>}
        <TextInput label="Название" required maxLength={120} value={renamed} disabled={busy}
          onChange={(event) => setRenamed(event.currentTarget.value)} />
        <Button type="submit" loading={busy} disabled={!renamed.trim()}>Сохранить</Button>
      </Stack></form>
    </Modal>
    <Modal opened={remove !== null} onClose={() => { if (!busy) setRemove(null); }} title="Удалить пространство?"
      closeOnClickOutside={!busy} closeOnEscape={!busy} withCloseButton={!busy}>
      <Stack>
        <Text style={{ overflowWrap: 'anywhere' }}>Пространство «{remove?.name}» будет удалено. Это действие нельзя отменить.</Text>
        {error && <Alert color="red" role="alert">{error}</Alert>}
        <Group justify="flex-end">
          <Button variant="default" disabled={busy} onClick={() => setRemove(null)}>Отмена</Button>
          <Button color="red" loading={busy} onClick={() => void confirmDelete()}>Удалить</Button>
        </Group>
      </Stack>
    </Modal>
  </Stack>;
}
