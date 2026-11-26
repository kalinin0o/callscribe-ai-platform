import { useCallback, useEffect, useState } from 'react';
import { Alert, Button, Loader, Paper, Stack, Text } from '@mantine/core';
import { authApi, type Session } from './api/auth';
import { ApiError } from './api/client';
import { WorkspaceList } from './features/workspaces/WorkspaceList';
import { WorkspaceDetails } from './features/workspaces/WorkspaceDetails';
import { AuthForm } from './features/auth/AuthForm';
import { PlatformShell } from './components/PlatformShell';
import { Brand } from './components/ui';
import { route, usePath } from './components/navigation';
import { Overview } from './features/overview/Overview';

export function App() {
  const path = usePath();
  const current = route(path);
  const [session, setSession] = useState<Session | null>(null);
  const [checking, setChecking] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const checkSession = useCallback(async (signal?: AbortSignal) => {
    setChecking(true);
    setError('');
    try {
      const current = await authApi.me(signal);
      if (signal?.aborted) return;
      setSession(current);
      if (!/^\/(?:workspaces|app)(?:\/|$)/.test(window.location.pathname)) window.history.replaceState(null, '', '/app');
    } catch (reason) {
      if (signal?.aborted) return;
      if (reason instanceof ApiError && reason.status === 401) {
        setSession(null);
        if (window.location.pathname !== '/register') window.history.replaceState(null, '', '/login');
      } else {
        setError('Не удалось проверить сессию. Проверьте подключение и повторите попытку.');
      }
    } finally {
      if (!signal?.aborted) setChecking(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void checkSession(controller.signal);
    return () => controller.abort();
  }, [checkSession]);

  function onLogin(value: Session) {
    setSession(value);
    setError('');
    window.history.replaceState(null, '', '/app');
    window.dispatchEvent(new PopStateEvent('popstate'));
  }

  const onUnauthorized = useCallback(() => {
    setSession(null);
    setError('');
    window.history.replaceState(null, '', '/login');
  }, []);

  async function logout() {
    if (!session || busy) return;
    setBusy(true);
    setError('');
    try {
      await authApi.logout(session.csrf_token);
      setSession(null);
      window.history.replaceState(null, '', '/login');
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) {
        setSession(null);
        window.history.replaceState(null, '', '/login');
      } else {
        setError('Не удалось выйти. Повторите попытку.');
      }
    } finally {
      setBusy(false);
    }
  }

  if (!checking && session) return <PlatformShell path={path} session={session} error={error} logoutBusy={busy} onLogout={() => void logout()} onUnauthorized={onUnauthorized}>
    {(workspaces, selected, ready) => current.section === 'overview' ? <Overview workspaces={workspaces} workspace={selected} ready={ready} onUnauthorized={onUnauthorized}/>
      : current.section === 'workspaces' ? <WorkspaceList csrf={session.csrf_token} onUnauthorized={onUnauthorized}/>
      : selected ? <WorkspaceDetails key={`${selected}-${current.section}`} id={selected} section={current.section} csrf={session.csrf_token} onUnauthorized={onUnauthorized}/>
      : <Stack><Text>Создайте рабочее пространство, чтобы начать работу.</Text><Button component="a" href="/app/workspaces">Рабочие пространства</Button></Stack>}
  </PlatformShell>;
  return <div className="auth-layout"><aside className="auth-story"><Brand/><div><Text className="auth-eyebrow">ВАША КОМАНДА. ВАШИ ДАННЫЕ.</Text><h1>Из разговоров<br/>и документов —<br/><span>в ясные ответы.</span></h1><Text c="dimmed" size="lg" maw={440}>Анализируйте диалоги, находите знания и работайте с AI в едином пространстве.</Text></div><Text size="xs" c="dimmed">CallScribe 2.0 · AI-платформа для команд</Text></aside>
    <main className="auth-main"><Paper withBorder p={{base:'lg',sm:40}} radius="lg" w="100%" maw={440}><Stack gap="lg"><div className="auth-mobile-brand"><Brand/></div>
      {checking ? <Loader aria-label="Проверка сессии"/> : <>{error && <Alert color="red" role="alert">{error}</Alert>}{error ? <Button onClick={()=>void checkSession()}>Повторить проверку сессии</Button> : <AuthForm onLogin={onLogin}/>}</>}
    </Stack></Paper></main>
  </div>;
}
