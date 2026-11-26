import { useCallback, useEffect, useState } from 'react';
import { Alert, Anchor, Button, Loader, Stack, Tabs, Text, Title } from '@mantine/core';
import { PageHeading } from '../../components/ui';
import { TranscriptionPanel } from '../transcription/TranscriptionPanel';
import { KnowledgePanel } from '../knowledge/KnowledgePanel';
import { AnalysisHistory } from '../analyses/AnalysisHistory';
import { FilePanel } from '../files/FilePanel';
import { ApiError } from '../../api/client';
import { workspaceApi, type Workspace } from '../../api/workspaces';

export function WorkspaceDetails({ id, csrf, section = 'analytics', onUnauthorized }: { id: string; section?: 'analytics' | 'knowledge' | 'agent' | 'transcription'; csrf: string; onUnauthorized: () => void }) {
  const [viewingReport,setViewingReport]=useState(false);
  const [analysisRefresh, setAnalysisRefresh] = useState(0);
  const onAnalysisCreated = useCallback(() => setAnalysisRefresh((value) => value + 1), []);
  const [item, setItem] = useState<Workspace | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [reload, setReload] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setError(''); setItem(null);
    void workspaceApi.get(id, controller.signal).then((value) => {
      if (!controller.signal.aborted) setItem(value);
    }).catch((reason: unknown) => {
      if (controller.signal.aborted) return;
      if (reason instanceof ApiError && reason.status === 401) onUnauthorized();
      else setError(reason instanceof Error ? reason.message : 'Не удалось загрузить пространство.');
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [id, reload, onUnauthorized]);

  return <Stack>
    <Anchor href="/app/workspaces">← Рабочие пространства</Anchor>
    {loading ? <Loader aria-label="Загрузка рабочего пространства" /> : error ? <>
      <Alert color="red" role="alert">{error}</Alert>
      <Button variant="light" onClick={() => setReload((value) => value + 1)}>Повторить</Button>
    </> : item && <>
      <PageHeading title={section === 'transcription' ? 'Транскрибация' : section === 'analytics' ? 'Анализ диалогов' : section === 'agent' ? 'AI-агент' : 'Базы знаний'} description={`${item.name} · ${section === 'transcription' ? 'Аудиозаписи, текст и анализ диалогов' : section === 'analytics' ? 'Загрузка, анализ и результаты разговоров' : 'Документы вашей команды и ответы с источниками'}`}/>
      {section === 'analytics' ? <>
        <div hidden={viewingReport}><FilePanel workspace={id} csrf={csrf} onUnauthorized={onUnauthorized} onAnalysisCreated={onAnalysisCreated}/></div>
        <AnalysisHistory onReport={setViewingReport} workspace={id} csrf={csrf} refresh={analysisRefresh} onUnauthorized={onUnauthorized}/>
      </> : section === 'transcription' ? <TranscriptionPanel workspace={id} csrf={csrf} onUnauthorized={onUnauthorized}/> : <KnowledgePanel workspace={id} csrf={csrf} onUnauthorized={onUnauthorized} agentOnly={section === 'agent'}/>}
    </>}
  </Stack>;
}
