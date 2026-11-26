import assert from 'node:assert/strict';
import {after,test} from 'node:test';
import {createServer} from 'vite';
import React from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import {MantineProvider} from '@mantine/core';
const server=await createServer({server:{middlewareMode:true,hmr:false,ws:false},appType:'custom'});after(()=>server.close());
const {transcriptionApi,timecode}=await server.ssrLoadModule('/src/api/transcription.ts');
const {TranscriptionPanel}=await server.ssrLoadModule('/src/features/transcription/TranscriptionPanel.tsx');
const {route,sectionPath}=await server.ssrLoadModule('/src/components/navigation.ts');
test('audio navigation is workspace scoped',()=>{assert.deepEqual(route('/workspaces/owned/transcription'),{workspace:'owned',section:'transcription'});assert.equal(sectionPath('transcription','owned'),'/workspaces/owned/transcription');});
test('timecodes preserve milliseconds and hour boundaries',()=>{assert.equal(timecode(1.125),'00:00:01.125');assert.equal(timecode(3601),'01:00:01.000');assert.equal(timecode(59.9999),'00:01:00.000');});
test('upload UI supports audio, defaults to Russian and does not promise diarization',()=>{const html=renderToStaticMarkup(React.createElement(MantineProvider,{},React.createElement(TranscriptionPanel,{workspace:'ws',csrf:'synthetic',onUnauthorized(){}})));for(const text of ['WAV, MP3 или M4A','Аудиофайл','Русский','Загрузить и распознать','Диаризация пока не выполняется'])assert.ok(html.includes(text),text);});
test('multipart upload and explicit analysis retain credentials, CSRF and idempotency',async()=>{
 const previous=globalThis.fetch;const calls=[];globalThis.fetch=async(url,options)=>{calls.push({url,options});return new Response(JSON.stringify({id:'synthetic',analysis_id:'analysis'}),{status:202});};
 try{await transcriptionApi.upload('ws',new File(['synthetic'],'test.wav',{type:'audio/wav'}),'ru','csrf','upload-key');await transcriptionApi.analyze('ws','id','Question?',{provider:'mock',model:'mock-v1'},'csrf','analysis-key');assert.ok(calls[0].options.body instanceof FormData);assert.equal(calls[0].options.headers.get('Idempotency-Key'),'upload-key');assert.equal(calls[1].options.headers.get('Idempotency-Key'),'analysis-key');assert.equal(calls[1].options.headers.get('X-CSRF-Token'),'csrf');assert.equal(calls[1].options.credentials,'include');assert.deepEqual(JSON.parse(calls[1].options.body),{question:'Question?',provider:'mock',model:'mock-v1'});}finally{globalThis.fetch=previous;}
});
test('segment API uses server pagination and cancellation',async()=>{const previous=globalThis.fetch;let seen;globalThis.fetch=async(url,options)=>{seen={url,options};return new Response(JSON.stringify({segments:[]}));};try{const c=new AbortController();await transcriptionApi.transcript('ws','id',2,c.signal);assert.equal(seen.url,'/api/workspaces/ws/transcriptions/id/transcript?offset=50&limit=50');assert.equal(seen.options.signal,c.signal);}finally{globalThis.fetch=previous;}});
