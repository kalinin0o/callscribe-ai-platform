import { useState, type FormEvent } from 'react';
import { Alert, Anchor, Button, PasswordInput, Stack, TextInput, Title } from '@mantine/core';
import { authApi, type Session } from '../../api/auth';

export function AuthForm({ onLogin }: { onLogin: (session: Session) => void }) {
  const [register, setRegister] = useState(window.location.pathname === '/register');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (loading) return;
    setLoading(true);
    setError('');
    setMessage('');
    try {
      if (register) {
        await authApi.register(email, password);
        setRegister(false);
        window.history.replaceState(null, '', '/login');
        setMessage('Аккаунт создан. Войдите с вашим email и паролем.');
      } else {
        onLogin(await authApi.login(email, password));
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Не удалось связаться с сервером.');
    } finally {
      setPassword('');
      setLoading(false);
    }
  }

  return (
    <form onSubmit={(event) => void submit(event)}>
      <Stack gap="md">
        <Title order={1}>{register ? 'Регистрация' : 'Вход'}</Title>
        {error && <Alert color="red" role="alert">{error}</Alert>}
        {message && <Alert color="green" role="status">{message}</Alert>}
        <TextInput label="Email" type="email" autoComplete="username" required maxLength={254}
          value={email} onChange={(event) => setEmail(event.currentTarget.value)} disabled={loading} />
        <PasswordInput label="Пароль" autoComplete={register ? 'new-password' : 'current-password'}
          description={register ? 'От 12 до 128 символов' : undefined}
          required minLength={register ? 12 : 1} maxLength={128}
          value={password} onChange={(event) => setPassword(event.currentTarget.value)} disabled={loading} />
        <Button type="submit" loading={loading}>{register ? 'Создать аккаунт' : 'Войти'}</Button>
        <Anchor href={register ? '/login' : '/register'}>
          {register ? 'Уже есть аккаунт? Войти' : 'Создать аккаунт'}
        </Anchor>
      </Stack>
    </form>
  );
}
