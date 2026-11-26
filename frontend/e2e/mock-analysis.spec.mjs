import { test, expect, request as apiRequest } from '@playwright/test';
import { randomBytes } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
const root=fileURLToPath(new URL('../../',import.meta.url));
const python=process.env.E2E_PYTHON || path.join(root,'backend','.venv',process.platform==='win32'?'Scripts/python.exe':'bin/python');
const helper=path.join(root,'backend','tests','mock_e2e_support.py');
const question='Решена ли проблема клиента?';
function support(command,data){return execFileSync(python,[helper,command],{cwd:root,input:data ? JSON.stringify(data):undefined,timeout:40_000,stdio:['pipe','pipe','pipe']});}

let pendingCleanup=null;
test.afterEach(async({},testInfo)=>{
  testInfo.setTimeout(40_000);
  if(!pendingCleanup)return;
  const {state,email,password,name,baseURL}=pendingCleanup;pendingCleanup=null;
  support('quiesce',state);
  const headers={'Origin':baseURL,'X-CSRF-Protection':'1'};
  const api=await apiRequest.newContext({baseURL,extraHTTPHeaders:headers,timeout:10_000});
  try {
    const login=await api.post('/api/auth/login',{data:{email,password}});
    if(login.ok()){
      const csrf=(await login.json()).csrf_token;
      const secure={...headers,'X-CSRF-Token':csrf};
      const workspaces=await api.get('/api/workspaces');
      for(const workspace of await workspaces.json()){
        if(workspace.name!==name)throw new Error('Unexpected resource; cleanup refused');
        const files=await api.get(`/api/workspaces/${workspace.id}/files`);
        for(const file of (await files.json()).items){
          expect(file.name).toBe('synthetic-mock-e2e.xlsx');
          expect((await api.delete(`/api/workspaces/${workspace.id}/files/${file.id}`,{headers:secure})).status()).toBe(204);
        }
        expect((await api.delete(`/api/workspaces/${workspace.id}`,{headers:secure})).status()).toBe(204);
      }
    }
  } finally {await api.dispose();}
  expect(JSON.parse(support('cleanup',state).toString()).clean).toBe(true);
});

test('Docker Mock analysis: browser registration to persisted report, real worker',async({page,baseURL})=>{
  expect(JSON.parse(support('preflight').toString()).worker_code).toBe('current');
  const nonce=randomBytes(16).toString('hex');
  const email=`mock-e2e-${nonce}@example.com`,password=randomBytes(24).toString('base64url');
  const name=`Synthetic Mock E2E ${nonce}`;
  const state={email};let creates=0;
  pendingCleanup={state,email,password,name,baseURL};
  await page.route('**/api/workspaces/*/analyses',async(route)=>{
    if(route.request().method()==='POST'){
      const body=route.request().postDataJSON();
      if(body.provider!=='mock' || body.model!=='mock-v1' || body.question!==question){await route.abort();throw new Error('E2E refuses any non-Mock analysis');}
      creates++;
    }
    await route.continue(); // Real network to Docker, never route.fulfill or worker in this process.
  });
    await page.goto('/register');
    await page.getByLabel(/^Email/).fill(email);
    await page.getByLabel(/^Пароль/).fill(password);
    await page.getByRole('button',{name:'Создать аккаунт',exact:true}).click();
    await expect(page.getByRole('heading',{name:'Вход',exact:true})).toBeVisible();
    await page.getByLabel(/^Пароль/).fill(password);
    await page.getByRole('button',{name:'Войти',exact:true}).click();
    await page.getByRole('button',{name:'Рабочие пространства',exact:true}).click();
    await page.getByLabel(/^Название нового пространства/).fill(name);
    await page.getByRole('button',{name:'Создать',exact:true}).click();
    await page.getByRole('link',{name,exact:true}).click();
    await expect(page).toHaveURL(/\/workspaces\/[0-9a-f]{32}$/);
    state.workspace_id=new URL(page.url()).pathname.split('/').at(-1);
    const upload=page.waitForResponse((response)=>response.url().endsWith(`/workspaces/${state.workspace_id}/files`) && response.request().method()==='POST');
    await page.locator('input[type=file]').setInputFiles({name:'synthetic-mock-e2e.xlsx',mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',buffer:support('fixture')});
    await page.getByRole('button',{name:'Загрузить и обработать',exact:true}).click();
    const uploaded=await upload;expect(uploaded.status()).toBe(201);state.file_id=(await uploaded.json()).id;
    await expect(page.getByText('synthetic-mock-e2e.xlsx',{exact:true})).toBeVisible();
    await page.getByLabel('Вопрос для анализа файла',{exact:true}).fill(question);
    await expect(page.getByRole('combobox',{name:'LLM-провайдер',exact:true})).toHaveValue('mock');
    const accepted=page.waitForResponse((response)=>response.url().endsWith(`/workspaces/${state.workspace_id}/analyses`) && response.request().method()==='POST');
    await page.getByRole('button',{name:'Запустить анализ',exact:true}).click();
    const queued=await accepted;expect(queued.status()).toBe(202);state.analysis_id=(await queued.json()).analysis_id;
    const requestHeaders=queued.request().headers();
    const repeated=await page.request.post(`/api/workspaces/${state.workspace_id}/analyses`,{
      headers:{'Origin':baseURL,'X-CSRF-Protection':'1','X-CSRF-Token':requestHeaders['x-csrf-token'],'Idempotency-Key':requestHeaders['idempotency-key']},
      data:queued.request().postDataJSON()});
    expect(repeated.status()).toBe(202);expect((await repeated.json()).analysis_id).toBe(state.analysis_id);
    await expect(page.getByRole('button',{name:'Посмотреть результаты',exact:true})).toBeVisible({timeout:60_000});
    await page.getByRole('button',{name:'Посмотреть результаты',exact:true}).click();
    await expect(page.getByRole('heading',{name:'Результаты анализа',exact:true})).toBeVisible();
    await expect(page.getByText('Обработано диалогов: 3',{exact:true})).toBeVisible();
    await expect(page.getByText('Вопрос: '+question,{exact:true})).toBeVisible();
    await expect(page.getByRole('img',{name:'Распределение категорий: Да — 1, Нет — 1, Не определено — 1'})).toBeVisible();
    await expect(page.getByText('33,33%',{exact:true})).toHaveCount(3);
    await expect(page.locator('tbody tr')).toHaveCount(3);
    await expect(page.locator('tbody tr').nth(0)).toContainText('Да');
    await expect(page.locator('tbody tr').nth(1)).toContainText('Нет');
    await expect(page.locator('tbody tr').nth(2)).toContainText('Не определено');
    await expect(page.getByRole('note')).toContainText('не являются смысловой оценкой');
    expect(JSON.parse(support('verify',state).toString()).stored_results).toBe(3);
    if(process.env.E2E_SCREENSHOTS==='1')await page.screenshot({path:'test-results/redesign-results-desktop.png',fullPage:true});
    await page.getByRole('button',{name:'Открыть диалог',exact:true}).first().click();
    await expect(page.getByRole('heading',{name:'Диалог: e2e-a',exact:true})).toBeVisible();
    await page.getByRole('button',{name:'Закрыть исходный диалог',exact:true}).click();
    await page.reload();
    await page.getByRole('button',{name:'Посмотреть результаты',exact:true}).click();
    await expect(page.getByRole('heading',{name:'Результаты анализа',exact:true})).toBeVisible();
    await expect(page.locator('tbody tr')).toHaveCount(3);
    await expect(page.getByText('Вопрос: '+question,{exact:true})).toBeVisible();
    expect(creates).toBe(1);
    const saved=await page.request.get(`/api/workspaces/${state.workspace_id}/analyses/${state.analysis_id}/results`);
    expect(saved.status()).toBe(200);
    expect((await saved.json()).summary.counts).toEqual({yes:1,no:1,unknown:1});
    expect(JSON.parse(support('verify',state).toString()).worker_recorded).toBe(true);
    const deleted=await page.request.delete(`/api/workspaces/${state.workspace_id}/files/${state.file_id}`,{
      headers:{'Origin':baseURL,'X-CSRF-Protection':'1','X-CSRF-Token':requestHeaders['x-csrf-token']}});
    expect(deleted.status()).toBe(204);
    await page.getByRole('button',{name:'Открыть диалог',exact:true}).first().click();
    await expect(page.getByText('Исходный файл или диалог удалён либо недоступен.',{exact:true})).toBeVisible();
    await expect(page.locator('tbody tr')).toHaveCount(3);

});
