import { Alert, Badge, Group, List, Stack, Text } from '@mantine/core';
import type { AgentResponse } from '../../api/knowledge';
const labels: Record<string,string> = {
  route_query:'Выбран маршрут', retrieve_documents:'Выполнены инструменты', evaluate_context:'Оценена достаточность контекста',
  rewrite_query:'Уточнён поисковый запрос', generate_answer:'Сформирован ответ', finalize:'Запрос завершён',
  search_knowledge:'Поиск по документам', get_document_info:'Получены метаданные документа',
  list_knowledge_documents:'Получен список документов', bounded_fallback:'Включён ограниченный режим без model tool calling',
};
export function AgentDetails({ data }: { data: AgentResponse }) {
  return <Stack gap="xs">
    <Group><Badge color={data.status === 'failed' ? 'red' : data.insufficient_context ? 'yellow' : 'green'}>
      {data.status === 'failed' ? 'Ошибка' : data.insufficient_context ? 'Недостаточно информации' : 'Завершён'}</Badge>
      <Text size="sm">Поисков: {data.retrieval_attempts} / 2</Text></Group>
    {data.execution_mode === 'bounded_fallback' && <Alert color="yellow">Ограниченный режим: модель не использует tool calling. Инструменты выбирает сервер.</Alert>}
    {data.error && <Alert color="red">Запрос агента не выполнен. Код: {data.error.code}. Повторите вручную.</Alert>}
    <details><summary style={{cursor:'pointer',fontSize:13,fontWeight:600,padding:'10px 0'}}>Действия агента · {data.actions.length}</summary>
    <List size="sm">{data.actions.map((action,index) => <List.Item key={index}>{labels[action.operation] ?? 'Операция агента'}
      {action.status === 'failed' && ' — ошибка'}</List.Item> )}</List></details>
  </Stack>;
}
