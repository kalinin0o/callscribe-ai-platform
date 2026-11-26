import { Alert, Select, Stack, Text } from '@mantine/core';
import type { LLMSelection, ModelCatalog } from '../../api/llm';
import { selectedModel } from '../../api/llm';

export function LLMSelectionFields({ catalog, value, disabled, onChange }: {
  catalog: ModelCatalog; value: LLMSelection; disabled: boolean; onChange: (value: LLMSelection) => void;
}) {
  const provider = catalog.providers.find((item) => item.id === value.provider);
  const model = selectedModel(catalog, value);
  return <Stack gap="xs">
    <Select label="LLM-провайдер" value={value.provider} allowDeselect={false} disabled={disabled}
      data={catalog.providers.map((item) => ({ value: item.id,
        label: item.models.some((entry) => entry.configured) ? item.id : `${item.id} — ${item.reason ?? 'API-ключ не настроен'}`,
        disabled: !item.models.some((entry) => entry.configured) }))}
      onChange={(id) => {
        const next = catalog.providers.find((item) => item.id === id);
        const nextModel = next?.models.find((item) => item.configured);
        if (next && nextModel) onChange({ provider: next.id, model: nextModel.id });
      }} />
    <Select label="Модель" value={value.model} allowDeselect={false} disabled={disabled}
      data={(provider?.models ?? []).map((item) => ({ value: item.id,
        label: item.configured ? item.id : `${item.id} — ${item.reason}`, disabled: !item.configured }))}
      onChange={(id) => { if (provider?.models.some((item) => item.id === id && item.configured)) onChange({ ...value, model: id! }); }} />
    {catalog.providers.filter((item) => item.id === 'ollama' && item.reason).map((item) =>
      <Alert color="blue" key={item.id}>{item.reason}</Alert>)}
    <Text size="sm">Выбрано: {value.provider} / {value.model}</Text>
    {model?.paid ? <Alert color="yellow">Запуск отправит диалоги внешнему провайдеру и может привести к платным запросам.
      Ключ настроен; доступность модели в API не проверялась.</Alert>
      : value.provider === 'ollama' ? <Text size="sm" c="dimmed">Локальная модель Ollama. Диалоги обрабатываются на настроенном сервере; облачные API не используются.</Text>
      : <Text size="sm" c="dimmed">Mock: локальные тестовые результаты без смысловой оценки диалогов.</Text>}
  </Stack>;
}
