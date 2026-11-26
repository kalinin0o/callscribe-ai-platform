import { useEffect, useState } from 'react';
export type Section = 'overview' | 'analytics' | 'knowledge' | 'agent' | 'transcription' | 'workspaces';
export function route(path: string): { section: Section; workspace?: string } {
  const match = /^\/workspaces\/([^/]+)(?:\/(overview|analytics|knowledge|agent|transcription))?$/.exec(path);
  if (match) return { workspace: match[1], section: (match[2] || 'analytics') as Section };
  const section = path.split('/')[2];
  return { section: ['analytics', 'knowledge', 'agent', 'transcription', 'workspaces'].includes(section) ? section as Section : 'overview' };
}
export function sectionPath(section: Section, workspace?: string): string {
  if (section === 'workspaces') return '/app/workspaces';
  return workspace ? `/workspaces/${encodeURIComponent(workspace)}/${section}` : section === 'overview' ? '/app' : `/app/${section}`;
}
export function navigate(path: string) {
  window.history.pushState(null, '', path);
  window.dispatchEvent(new PopStateEvent('popstate'));
}
export function usePath() {
  const [path, setPath] = useState(window.location.pathname);
  useEffect(() => { const update = () => setPath(window.location.pathname); window.addEventListener('popstate', update); return () => window.removeEventListener('popstate', update); }, []);
  return path;
}
