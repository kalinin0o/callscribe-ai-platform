import {test,expect} from '@playwright/test';
const ws='11111111111111111111111111111111',id='22222222222222222222222222222222',date='2026-11-26T12:00:00Z';
test('transcription browser: upload, timestamped transcript and explicit Mock analysis',async({page})=>{
 let uploaded=false,analyses=0;
 const item={id,workspace_id:ws,filename:'synthetic.wav',size:32044,status:'completed',duration:1,created_at:date,finished_at:date,model:'base',language:'ru',segment_count:1,error:null};
 await page.route(url=>url.pathname.startsWith('/api/'),async route=>{
  const r=route.request(),p=new URL(r.url()).pathname.replace('/api','');let body;
  if(p==='/auth/me')body={user:{id:'synthetic',email:'synthetic@example.com',created_at:date},csrf_token:'synthetic'};
  else if(p==='/workspaces')body=[{id:ws,name:'Synthetic',created_at:date,updated_at:date}];
  else if(p===`/workspaces/${ws}`)body={id:ws,name:'Synthetic',created_at:date,updated_at:date};
  else if(p==='/llm/models')body={providers:[{id:'mock',models:[{id:'mock-v1',configured:true,paid:false,availability:'local'}]}]};
  else if(p===`/workspaces/${ws}/transcriptions`){if(r.method()==='POST'){expect(r.headers()['x-csrf-token']).toBe('synthetic');expect(r.headers()['idempotency-key']).toBeTruthy();uploaded=true;body=item;}else body={items:uploaded?[item]:[],total:uploaded?1:0,offset:0,limit:20};}
  else if(p.endsWith('/transcript'))body={transcription_id:id,text:'Синтетическая реплика.',segments:[{start:0,end:1,text:'Синтетическая реплика.'}],total_segments:1,offset:0,limit:50,model:'base',language:'ru'};
  else if(p===`/workspaces/${ws}/transcriptions/${id}`)body=item;
  else if(p.endsWith(`/transcriptions/${id}/analyses`)){expect(r.postDataJSON()).toEqual({question:'Решена ли проблема?',provider:'mock',model:'mock-v1'});analyses++;body={analysis_id:id,status:'queued'};}
  else if(p.endsWith('/results'))body={items:[{dialogue_id:id,category:'yes',explanation:'Тестовый ответ'}],total:1,offset:0,limit:20,summary:{total_dialogues:1,counts:{yes:1,no:0,unknown:0},percentages:{yes:100,no:0,unknown:0}}};
  else if(p===`/workspaces/${ws}/analyses/${id}`)body={analysis_id:id,workspace_id:ws,file_id:id,file_name:'synthetic.wav',question:'Решена ли проблема?',provider:'mock',model:'mock-v1',status:'succeeded',progress:100,created_at:date,result:{handler:'mock-llm'}};
  else throw new Error(`Unexpected test route ${p}`);
  await route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(body)});
 });
 await page.goto(`/workspaces/${ws}/transcription`);
 await expect(page.getByText('Записей пока нет')).toBeVisible();
 await page.locator('input[type=file]').setInputFiles({name:'synthetic.wav',mimeType:'audio/wav',buffer:Buffer.from('synthetic')});
 await page.getByRole('button',{name:'Загрузить и распознать'}).click();
 await page.getByRole('button',{name:'Открыть транскрипт'}).click();
 await expect(page.getByText('00:00:00.000 — 00:00:01.000')).toBeVisible();
 expect(analyses).toBe(0);
 await page.getByLabel('Вопрос к транскрипту').fill('Решена ли проблема?');
 await page.getByRole('button',{name:'Анализировать диалог',exact:true}).click();
 await expect(page.getByRole('heading',{name:'Результаты анализа',exact:true})).toBeVisible();
 await expect(page.getByText('Тестовый ответ')).toBeVisible();expect(analyses).toBe(1);
});
