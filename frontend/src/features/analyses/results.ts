import type { Analysis, AnalysisSummary, Category } from '../../api/analyses';

export const categories: readonly Category[] = ['yes', 'no', 'unknown'];
export const categoryLabels = { yes: 'Да', no: 'Нет', unknown: 'Не определено' };
export const categoryColors = { yes: '#12b886', no: '#fa5252', unknown: '#868e96' };

export function hasAnalysisResults(analysis: Analysis): boolean {
  return analysis.status === 'succeeded' && Boolean(analysis.result?.summary && analysis.result.summary.total_dialogues > 0);
}

export function categoryGradient(summary: AnalysisSummary): string {
  const total = categories.reduce((sum, key) => sum + summary.counts[key], 0);
  if (total === 0) return categoryColors.unknown;
  let angle = 0;
  return `conic-gradient(${categories.map((key) => {
    const start = angle;
    angle += summary.counts[key] * 360 / total;
    return `${categoryColors[key]} ${start}deg ${angle}deg`;
  }).join(', ')})`;
}


export function filterResults<T extends {dialogue_id:string;external_id?:string|null;category:string;explanation:string}>(items:T[],query:string,category:string):T[] {
  const term=query.trim().toLocaleLowerCase('ru-RU');
  return items.filter(item=>(category==='all' || item.category===category) && (!term || [item.dialogue_id,item.external_id ?? '',item.explanation].some(value=>value.toLocaleLowerCase('ru-RU').includes(term))));
}

export function analysisProvider(analysis:Analysis):string {
  if(analysis.provider)return analysis.provider;
  const handler=analysis.result?.handler;
  return handler?.endsWith('-llm') ? handler.slice(0,-4) : 'не сохранён';
}
