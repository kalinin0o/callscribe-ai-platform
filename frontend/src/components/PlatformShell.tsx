import { useEffect, useState, type ReactNode } from 'react';
import { ActionIcon, Alert, AppShell, Avatar, Box, Burger, Button, Group, NavLink, Select, Stack, Text, useMantineColorScheme } from '@mantine/core';
import { workspaceApi, type Workspace } from '../api/workspaces';
import { ApiError } from '../api/client';
import type { Session } from '../api/auth';
import { Brand, Icon } from './ui';
import { navigate, route, sectionPath, type Section } from './navigation';
const sections: {id:Section;label:string}[] = [{id:'overview',label:'Обзор'},{id:'analytics',label:'Анализ диалогов'},{id:'transcription',label:'Транскрибация'},{id:'knowledge',label:'Базы знаний'},{id:'agent',label:'AI-агент'},{id:'workspaces',label:'Рабочие пространства'}];
export function PlatformShell({path,session,error,logoutBusy,onLogout,onUnauthorized,children}:{path:string;session:Session;error:string;logoutBusy:boolean;onLogout:()=>void;onUnauthorized:()=>void;children:(workspaces:Workspace[],workspace:string|undefined,ready:boolean)=>ReactNode}) {
  const current=route(path);
  const [opened,setOpened]=useState(false);
  const [workspaces,setWorkspaces]=useState<Workspace[]>([]);
  const [loading,setLoading]=useState(true);
  const [loadError,setLoadError]=useState('');
  const [revision,setRevision]=useState(0);
  const {colorScheme,toggleColorScheme}=useMantineColorScheme();
  useEffect(()=>{const refresh=()=>setRevision(x=>x+1);window.addEventListener('workspaces-changed',refresh);return()=>window.removeEventListener('workspaces-changed',refresh);},[]);
  useEffect(()=>{
    const controller=new AbortController();setLoading(true);setLoadError('');
    void workspaceApi.list(controller.signal).then(items=>{if(!controller.signal.aborted)setWorkspaces(items);}).catch(reason=>{
      if(controller.signal.aborted)return;if(reason instanceof ApiError && reason.status===401)onUnauthorized();else setLoadError('Не удалось загрузить рабочие пространства.');
    }).finally(()=>{if(!controller.signal.aborted)setLoading(false);});return()=>controller.abort();
  },[revision,onUnauthorized]);
  const selected=current.workspace || workspaces[0]?.id;
  function go(section:Section){navigate(sectionPath(section,selected));setOpened(false);}
  return <AppShell header={{height:72}} navbar={{width:244,breakpoint:'sm',collapsed:{mobile:!opened}}} padding={0}>
    <AppShell.Navbar p="md" className="platform-sidebar">
      <Box px="xs" py="sm" mb={30}><Brand/></Box>
      <Text size="10px" fw={700} c="dimmed" tt="uppercase" lts=".12em" px="sm" mb="xs">Платформа</Text>
      <Stack gap={5}>{sections.map(item=><NavLink component="button" key={item.id} label={item.label} leftSection={<Icon name={item.id}/>} active={current.section===item.id} onClick={()=>go(item.id)} className="sidebar-link"/>)}</Stack>
      <Box mt="auto" className="sidebar-footer"><Text size="xs" fw={600}>Контекст вашей команды</Text><Text size="xs" c="dimmed" mt={4}>Диалоги, документы и AI — в одном рабочем пространстве.</Text></Box>
    </AppShell.Navbar>
    <AppShell.Header className="platform-header"><Group h="100%" px={{base:'md',md:'xl'}} justify="space-between" wrap="nowrap">
      <Group wrap="nowrap"><Burger opened={opened} onClick={()=>setOpened(x=>!x)} hiddenFrom="sm" size="sm" aria-label="Открыть навигацию"/><Text fw={600} size="sm" visibleFrom="sm">{sections.find(x=>x.id===current.section)?.label}</Text></Group>
      <Group gap="sm" wrap="nowrap" className="header-controls">
        <Select aria-label="Текущее рабочее пространство" placeholder={loading?'Загрузка…':'Выберите workspace'} data={workspaces.map(x=>({value:x.id,label:x.name}))} value={selected || null} searchable allowDeselect={false} disabled={loading} w={{base:150,md:235}} onChange={id=>{if(id)navigate(sectionPath(current.section==='workspaces'?'overview':current.section,id));}}/>
        <ActionIcon variant="subtle" color="gray" size="lg" aria-label="Переключить тему" onClick={toggleColorScheme}><Icon name="theme"/></ActionIcon>
        <Group gap={8} visibleFrom="md" wrap="nowrap"><Avatar size={30} radius="xl" color="blue">{session.user.email[0].toUpperCase()}</Avatar><Text size="xs" className="user-email">{session.user.email}</Text></Group>
        <Button variant="default" size="xs" onClick={onLogout} loading={logoutBusy}>Выйти</Button>
      </Group>
    </Group></AppShell.Header>
    <AppShell.Main><div className="page-content" data-theme={colorScheme}>
      {error && <Alert color="red" mb="md" role="alert">{error}</Alert>}
      {loadError && <Alert color="red" mb="md" role="alert">{loadError}<Button variant="subtle" onClick={()=>setRevision(x=>x+1)}>Повторить</Button></Alert>}
      {children(workspaces,selected,!loading && !loadError)}
    </div></AppShell.Main>
  </AppShell>;
}
