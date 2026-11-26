import { defineConfig } from '@playwright/test';
const baseURL=process.env.E2E_BASE_URL || 'http://127.0.0.1:5174';
if(!['127.0.0.1','localhost'].includes(new URL(baseURL).hostname)) throw new Error('Mock E2E requires a local Docker URL');
const requested=process.env.E2E_BROWSER_CHANNEL;
const channel=requested === 'chromium' ? undefined : requested || (process.platform === 'win32' ? 'msedge' : undefined);
export default defineConfig({
  testDir:'./e2e',workers:1,retries:0,timeout:120_000,reporter:'line',
  expect:{timeout:15_000},outputDir:'test-results',
  use:{baseURL,browserName:'chromium',channel,headless:true,actionTimeout:15_000,navigationTimeout:15_000,trace:'off',screenshot:'off',video:'off'},
});
