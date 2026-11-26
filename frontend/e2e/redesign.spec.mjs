import {test,expect} from '@playwright/test';
const ws='11111111111111111111111111111111';
const kb='22222222222222222222222222222222';
const file='33333333333333333333333333333333';
const analysis='44444444444444444444444444444444';
const date='2026-11-26T12:00:00Z';
const workspace={id:ws,name:'Команда · тестовый контекст',created_at:date,updated_at:date};
const base={id:kb,workspace_id:ws,name:'Техническая библиотека',description:'Инструкции и документация команды',created_at:date,updated_at:date,deleting:false};
const summary={total_dialogues:3,counts:{yes:1,no:1,unknown:1},percentages:{yes:33.33,no:33.33,unknown:33.33}};
const job={analysis_id:analysis,workspace_id:ws,file_id:file,file_name:'synthetic-calls.xlsx',question:'Предложена ли дополнительная услуга?',provider:'mock',model:'mock-v1',status:'succeeded',progress:100,created_at:date,started_at:date,finished_at:date,error:null,result:{handler:'mock-llm',dialogues:3,messages:3,summary}};
const imported={id:file,workspace_id:ws,name:job.file_name,size_bytes:2048,format:'utterances',row_count:3,dialogue_count:3,utterance_count:3,created_at:date};
const rows=['yes','no','unknown'].map((category,index)=>({dialogue_id:`dialogue-${index}`,external_id:`CALL-${100+index}`,category,explanation:['Оператор явно предложил дополнительную услугу.','В доступном разговоре дополнительное предложение отсутствует.','Недостаточно информации для однозначной оценки.'][index],provider:'mock',model:'mock-v1',prompt_version:'synthetic-v1'}));
const source={source_id:'S_0123456789abcdef',document_id:'document',filename:'Synthetic manual.pdf',page_number:7,chunk_id:'synthetic-chunk',text:'Синтетический фрагмент документа. Параметры оборудования приведены в таблице.'};
const answer={answer:'Информация найдена в инструкции [S_0123456789abcdef].',sources:[source],insufficient_context:false};
const pageData=(items)=>({items,total:items.length,offset:0,limit:20});
async function mockApi(page,options={}){
  const currentJob=options.failed?{...job,status:'failed',progress:33,error:'Synthetic timeout',uncertain_calls:true,result:null}:job;
  await page.route(url=>url.pathname.startsWith('/api/'),async route=>{
    const url=new URL(route.request().url());const path=url.pathname.replace(/^\/api/,'');let body;
    if(path==='/auth/me')body={user:{id:'synthetic-user',email:'design-test@example.com',created_at:date},csrf_token:'synthetic'};
    else if(path==='/workspaces')body=[workspace];
    else if(path===`/workspaces/${ws}`)body=workspace;
    else if(path==='/llm/models')body={providers:[{id:'mock',models:[{id:'mock-v1',configured:true,paid:false,availability:'local'}]}]};
    else if(path===`/workspaces/${ws}/files`)body=pageData([imported]);
    else if(path===`/workspaces/${ws}/files/${file}`)body=imported;
    else if(path.includes('/dialogues/'))body={id:'dialogue-0',external_id:'CALL-100',utterance_count:1,offset:0,limit:50,utterances:[{position:0,role:'Оператор',text:'Синтетическая реплика для проверки интерфейса.'}]};
    else if(path===`/workspaces/${ws}/analyses`)body=pageData([currentJob]);
    else if(path.endsWith('/results'))body={...pageData(rows),summary};
    else if(path===`/workspaces/${ws}/analyses/${analysis}`)body=currentJob;
    else if(path===`/workspaces/${ws}/knowledge-bases`)body=pageData([base]);
    else if(path===`/workspaces/${ws}/knowledge-bases/${kb}`)body=base;
    else if(path.endsWith('/documents'))body=pageData([{id:'document',workspace_id:ws,knowledge_base_id:kb,filename:source.filename,size:524288,status:'indexed',created_at:date,chunk_count:24}]);
    else if(path.endsWith('/agent/ask'))body={...answer,status:'succeeded',execution_mode:'tool_calling',actions:[{operation:'search_knowledge',status:'completed'},{operation:'generate_answer',status:'completed'}],retrieval_attempts:1,error:null};
    else if(path.endsWith('/ask'))body=answer;
    else if(path.endsWith('/search'))body={query:'Параметры оборудования',top_k:5,items:[{...source,score:.8823}]};
    else if(path.endsWith('/resume')){
      expect(route.request().postDataJSON()).toEqual({confirm_uncertain_calls:true});
      expect(route.request().headers()['x-csrf-token']).toBe('synthetic');
      options.resumes=(options.resumes || 0)+1;await route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({detail:'Synthetic recovery pending'})});return;
    }
    else throw new Error(`Unexpected UI test API: ${route.request().method()} ${path}`);
    await route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(body)});
  });
}

test('redesign: responsive shell, report filters, source drawer, theme and navigation',async({page},testInfo)=>{
  await mockApi(page);await page.setViewportSize({width:1920,height:1080});await page.goto('/app');
  await expect(page.getByRole('heading',{name:'Обзор платформы'})).toBeVisible();
  await page.screenshot({path:testInfo.outputPath('overview-desktop.png'),fullPage:true});
  await page.getByRole('button',{name:'Анализ диалогов',exact:true}).click();
  await page.getByRole('button',{name:'Посмотреть результаты',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Результаты анализа',exact:true})).toBeVisible();
  await expect(page.locator('tbody tr')).toHaveCount(3);
  await page.getByRole('combobox',{name:'Категория результатов на странице'}).click();
  await page.getByRole('option',{name:'Да',exact:true}).click();await expect(page.locator('tbody tr')).toHaveCount(1);
  await page.getByRole('textbox',{name:'Поиск результатов на странице'}).fill('not-found');await expect(page.locator('tbody tr')).toHaveCount(0);
  await page.getByRole('textbox',{name:'Поиск результатов на странице'}).fill('CALL-100');await expect(page.locator('tbody tr')).toHaveCount(1);
  await page.getByRole('button',{name:'Открыть диалог',exact:true}).click();await expect(page.getByRole('heading',{name:'Диалог: CALL-100'})).toBeVisible();
  await page.screenshot({path:testInfo.outputPath('report-drawer-desktop.png'),fullPage:true});
  await page.getByRole('button',{name:'Закрыть исходный диалог',exact:true}).click();
  await page.getByRole('button',{name:'Переключить тему'}).click();await expect(page.locator('html')).toHaveAttribute('data-mantine-color-scheme','dark');
  await page.screenshot({path:testInfo.outputPath('report-dark.png'),fullPage:true});
  await page.getByRole('button',{name:'Переключить тему'}).click();
  for(const viewport of [{width:1366,height:768},{width:768,height:1024},{width:390,height:844}]){
    await page.setViewportSize(viewport);
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1)).toBe(true);
    if(viewport.width===390){await page.getByRole('button',{name:'Открыть навигацию'}).click();await expect(page.getByRole('button',{name:'Базы знаний',exact:true})).toBeVisible();await page.getByRole('button',{name:'Открыть навигацию'}).click();}
    await page.screenshot({path:testInfo.outputPath(`report-${viewport.width}.png`),fullPage:true});
  }
});

test('redesign: documents, semantic search, local RAG chat and dedicated agent use existing APIs',async({page},testInfo)=>{
  await mockApi(page);await page.setViewportSize({width:1366,height:900});await page.goto(`/workspaces/${ws}/knowledge`);
  await page.getByRole('button',{name:'Открыть',exact:true}).click();await expect(page.getByRole('cell',{name:source.filename,exact:true})).toBeVisible();
  await page.screenshot({path:testInfo.outputPath('documents.png'),fullPage:true});
  await page.getByRole('tab',{name:'Поиск по документам'}).click();await page.getByLabel(/^Вопрос/).fill('Параметры оборудования');await page.getByRole('button',{name:'Найти',exact:true}).click();await expect(page.getByText('Сходство: 0.8823',{exact:true})).toBeVisible();
  await page.getByRole('tab',{name:'Спросить AI',exact:true}).click();await page.getByLabel(/^Вопрос для AI/).fill('Где приведены параметры?');await page.getByRole('button',{name:'Спросить',exact:true}).click();await expect(page.getByText('Где приведены параметры?',{exact:true})).toBeVisible();await expect(page.getByText('Использованные источники',{exact:true})).toBeVisible();
  await page.screenshot({path:testInfo.outputPath('rag-chat.png'),fullPage:true});
  await page.getByRole('button',{name:'AI-агент',exact:true}).click();await page.getByRole('button',{name:'Открыть',exact:true}).click();await page.getByLabel(/^Вопрос для AI/).fill('Найди сведения в инструкции');await page.getByRole('button',{name:'Запустить агента',exact:true}).click();await expect(page.getByText('Поисков: 1 / 2',{exact:true})).toBeVisible();
  await page.screenshot({path:testInfo.outputPath('agent.png'),fullPage:true});
});


test('redesign: partial reports preserve paid-call consent and show continuation errors',async({page})=>{
  const options={failed:true,resumes:0};await mockApi(page,options);await page.goto(`/workspaces/${ws}/analytics`);
  await page.getByRole('button',{name:'Посмотреть результаты',exact:true}).click();
  await expect(page.getByText(/Частичные результаты/)).toBeVisible();
  page.once('dialog',dialog=>dialog.dismiss());await page.getByRole('button',{name:'Продолжить анализ',exact:true}).click();
  expect(options.resumes).toBe(0);await expect(page.getByRole('heading',{name:'Результаты анализа',exact:true})).toBeVisible();
  page.once('dialog',dialog=>dialog.accept());await page.getByRole('button',{name:'Продолжить анализ',exact:true}).click();
  await expect(page.getByText('Synthetic recovery pending',{exact:true})).toBeVisible();
  expect(options.resumes).toBe(1);
});
