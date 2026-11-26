import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Accordion, Alert, Anchor, Button, Group, Loader, NumberInput, Paper, SegmentedControl, Stack, Text, Textarea, Title } from '@mantine/core';
import { AgentDetails } from './KnowledgeAgent';
import { ApiError } from '../../api/client';
import { knowledgeApi, type AgentResponse, type RAGResponse } from '../../api/knowledge';

export function KnowledgeAnswer({ data, loading, error, prefix="rag" }: { data: RAGResponse | null; loading: boolean; error: string; prefix?:string }) {
  if (loading) return <Group role="status"><Loader aria-label="Генерация ответа" /><Text>Ищем источники и формируем ответ…</Text></Group>;
  if (error) return <Alert color="red" role="alert">{error}</Alert>;
  if (!data) return <Text size="sm" c="dimmed">Задайте вопрос по проиндексированным документам.</Text>;
  if (data.insufficient_context) return <Alert color="yellow" role="status">{data.answer}</Alert>;
  const ids = new Set(data.sources.map((source) => source.source_id));
  return <Stack>
    <Text style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{data.answer.split(/(\[S_[0-9a-f]{16}\])/g).map((part, index) =>
      ids.has(part.slice(1, -1)) ? <Anchor key={index} href={`#${prefix}-${part.slice(1, -1)}`}>{part}</Anchor> : part)}</Text>
    <Text size="sm" c="dimmed">Ответ сформирован AI. Ссылки ведут к переданным фрагментам, но не гарантируют правильность технических значений.</Text>
    <Title order={4}>Использованные источники</Title>
    <Accordion multiple className="source-list">{data.sources.map((source) => <Accordion.Item key={source.source_id} value={source.source_id} id={`${prefix}-${source.source_id}`}>
      <Accordion.Control><Text size="sm" style={{ overflowWrap: 'anywhere' }}>[{source.source_id}] {source.filename}
        {source.page_number !== null && ` · стр. ${source.page_number}`}</Text></Accordion.Control>
      <Accordion.Panel><Text size="sm" style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{source.text}</Text>
        <Text size="xs" c="dimmed" style={{ overflowWrap: 'anywhere' }}>Фрагмент: {source.chunk_id}</Text></Accordion.Panel>
    </Accordion.Item>)}</Accordion>
  </Stack>;
}

type ChatEntry = {id:number;query:string;data:RAGResponse;agent:AgentResponse|null};
export function KnowledgeAsk({workspace,knowledge,csrf,disabled,onUnauthorized,fixedMode}:{workspace:string;knowledge:string;csrf:string;disabled:boolean;onUnauthorized:()=>void;fixedMode?:'rag'|'agent'}) {
  const [mode,setMode]=useState<'rag'|'agent'>(fixedMode || 'rag');
  const [history,setHistory]=useState<ChatEntry[]>([]);
  const [query,setQuery]=useState('');const [pending,setPending]=useState('');const [topK,setTopK]=useState(5);
  const [loading,setLoading]=useState(false);const [error,setError]=useState('');
  const request=useRef<AbortController|null>(null);
  const bottom=useRef<HTMLDivElement|null>(null);
  useEffect(()=>{setHistory([]);setPending('');setError('');setLoading(false);return()=>request.current?.abort();},[workspace,knowledge]);
  useEffect(()=>{bottom.current?.scrollIntoView({block:'nearest',behavior:'smooth'});},[history,loading]);
  async function ask(event:FormEvent){
    event.preventDefault();if(!query.trim() || loading || disabled || topK<1 || topK>20)return;
    const submitted=query.trim();request.current?.abort();const c=new AbortController();request.current=c;setLoading(true);setError('');setPending(submitted);
    try{
      const value=mode==='agent'?await knowledgeApi.askAgent(workspace,knowledge,submitted,topK,csrf,c.signal):await knowledgeApi.ask(workspace,knowledge,submitted,topK,csrf,c.signal);
      if(c.signal.aborted)return;
      setHistory(items=>[...items,{id:Date.now(),query:submitted,data:value,agent:mode==='agent'?value as AgentResponse:null}].slice(-10));setQuery('');setPending('');
    }catch(reason){if(c.signal.aborted)return;if(reason instanceof ApiError && reason.status===401)onUnauthorized();else setError(reason instanceof Error?reason.message:'Не удалось сформировать ответ.');}
    finally{if(!c.signal.aborted)setLoading(false);}
  }
  return <Paper withBorder className="chat-panel">
    <Group justify="space-between" p="lg" style={{borderBottom:'1px solid var(--border)'}}><div><Title order={3} size="h4">{mode==='agent'?'AI-агент':'Спросить AI'}</Title><Text size="xs" c="dimmed" mt={4}>Локальная Ollama · ответы по документам этой базы</Text></div>
      {!fixedMode && <SegmentedControl aria-label="Режим AI" value={mode} disabled={loading || disabled} data={[{label:'Спросить AI',value:'rag'},{label:'AI-агент',value:'agent'}]} onChange={value=>{request.current?.abort();setMode(value as 'rag'|'agent');setHistory([]);setPending('');setError('');}}/>}
    </Group>
    <div className="chat-messages" role="log" aria-label="История вопросов и ответов">
      {history.length===0 && !loading && <div className="chat-empty"><Title order={3}>{mode==='agent'?'Поручите агенту найти ответ':'Что вы хотите узнать?'}</Title><Text size="sm" c="dimmed" mt="sm">Задайте вопрос по проиндексированным документам. Ответ будет сопровождаться доступными источниками.</Text></div>}
      {history.map(entry=><Stack key={entry.id} gap="md"><div className="chat-user"><Text size="sm">{entry.query}</Text></div><div className="chat-assistant"><Text size="xs" fw={700} c="blue" mb="sm">{entry.agent?'AI-АГЕНТ':'CALLSCRIBE AI'}</Text>{entry.agent && <AgentDetails data={entry.agent}/>}<KnowledgeAnswer data={entry.data} loading={false} error="" prefix={`rag-${entry.id}`}/></div></Stack>)}
      {loading && <><div className="chat-user">{pending}</div><KnowledgeAnswer data={null} loading error=""/></>}
      {error && <Alert color="red" role="alert">{error}</Alert>}<div ref={bottom}/>
    </div>
    <form className="chat-composer" onSubmit={event=>void ask(event)}><Stack gap="sm"><Textarea label="Вопрос для AI" placeholder={mode==='agent'?'Что нужно найти в документах?':'Задайте вопрос по базе знаний…'} value={query} required maxLength={1000} autosize minRows={2} maxRows={6} disabled={loading || disabled} onChange={event=>setQuery(event.currentTarget.value)}/><Group justify="space-between" align="end"><NumberInput label="Количество фрагментов" value={topK} min={1} max={20} w={180} allowDecimal={false} allowNegative={false} disabled={loading || disabled} onChange={value=>setTopK(typeof value==='number'?value:0)}/><Button type="submit" loading={loading} disabled={disabled || loading || !query.trim() || topK<1 || topK>20}>{mode==='agent'?'Запустить агента':'Спросить'}</Button></Group><Text size="xs" c="dimmed">Последние 10 ответов хранятся только на этой странице. Каждый запрос независим; память диалога не передаётся модели.</Text></Stack></form>
  </Paper>;
}
