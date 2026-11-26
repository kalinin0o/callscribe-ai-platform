import { Badge, Box, Group, Paper, Stack, Text, Title } from '@mantine/core';
import type { ReactNode } from 'react';
export function Icon({name, size=19}: {name:string; size?:number}) {
  const paths: Record<string, ReactNode> = {
    transcription:<><rect x="9" y="2" width="6" height="13" rx="3"/><path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3m-4 0h8"/></>,
    overview:<><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/></>,
    analytics:<><path d="M4 20V11m6 9V4m6 16v-7m5 7H2"/></>,
    knowledge:<><path d="M12 5c-3-2-6-2-9-1v15c3-1 6-1 9 1 3-2 6-2 9-1V4c-3-1-6-1-9 1Zm0 0v15"/></>,
    agent:<><rect x="4" y="7" width="16" height="13" rx="3"/><path d="M12 7V3m-3 10h.01M15 13h.01M9 17h6M1 12v4m22-4v4"/></>,
    workspaces:<><rect x="3" y="6" width="18" height="15" rx="2"/><path d="M8 6V3h8v3M3 12h18m-9-2v4"/></>,
    theme:<><path d="M20.5 13A8.5 8.5 0 0 1 11 3.5 8.5 8.5 0 1 0 20.5 13Z"/></>,
    upload:<><path d="M12 16V3m-5 5 5-5 5 5M4 15v6h16v-6"/></>,
    arrow:<path d="M5 12h14m-5-5 5 5-5 5"/>,
  };
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[name] || paths.overview}</svg>;
}
export function Brand() { return <Group gap={10} wrap="nowrap"><Box className="brand-mark"><svg width="23" height="23" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.3" strokeLinecap="round" aria-hidden="true"><path d="M4 10v4m5-8v12m5-15v18m5-13v8"/></svg></Box><div><Text fw={750} size="lg" lh={1.2}>CallScribe <Text component="span" size="xs" c="dimmed">2.0</Text></Text><Text size="10px" c="dimmed" tt="uppercase" lts=".12em">AI workspace</Text></div></Group>; }
export function PageHeading({title,description,action}: {title:string;description?:string;action?:ReactNode}) {
  return <Group justify="space-between" align="flex-start" mb="lg"><div><Title order={1} size="h2">{title}</Title>{description && <Text c="dimmed" size="sm" mt={5}>{description}</Text>}</div>{action}</Group>;
}
export const statusLabels = {queued:'В очереди',running:'Выполняется',succeeded:'Завершён',failed:'Ошибка'};
export function StatusBadge({status}: {status:keyof typeof statusLabels}) { return <Badge variant="light" color={{queued:'gray',running:'blue',succeeded:'teal',failed:'red'}[status]}>{statusLabels[status]}</Badge>; }
export function EmptyState({title,description,icon='workspaces'}:{title:string;description:string;icon?:string}) {return <Stack align="center" className="empty-state" gap="sm"><Box className="empty-icon"><Icon name={icon} size={27}/></Box><Text fw={600}>{title}</Text><Text c="dimmed" size="sm" ta="center" maw={440}>{description}</Text></Stack>;}
export function Metric({label,value,description,icon}:{label:string;value:ReactNode;description?:string;icon:string}) {return <Paper withBorder p="lg" className="metric-card"><Group justify="space-between"><Text size="sm" c="dimmed">{label}</Text><Box c="blue"><Icon name={icon}/></Box></Group><Text className="metric-value" mt="md">{value}</Text>{description && <Text size="xs" c="dimmed" mt={5}>{description}</Text>}</Paper>;}
