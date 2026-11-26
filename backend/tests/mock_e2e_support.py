"""Synthetic Docker E2E support only: never instantiate/execute AnalysisWorker."""
import argparse
import asyncio
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'backend'))
QUESTION="Решена ли проблема клиента?"
FILE="synthetic-mock-e2e.xlsx"


def docker(*args):
    result=subprocess.run(['docker','compose',*args],cwd=ROOT,capture_output=True,text=True,check=True,timeout=30)
    return result.stdout


def validated(data):
    email=data.get('email','')
    if not re.fullmatch(r'mock-e2e-[0-9a-f]{32}@example\.com',email):raise ValueError('Not a synthetic E2E account')
    for field in ('workspace_id','file_id','analysis_id'):
        if data.get(field) and not re.fullmatch(r'[0-9a-f]{32}',data[field]):raise ValueError('Invalid E2E identifier')
    return email


async def database_action(command,data):
    from app.config import Settings
    from pymongo import AsyncMongoClient
    settings=Settings()
    async with AsyncMongoClient(settings.mongodb_uri.get_secret_value(),tz_aware=True,serverSelectionTimeoutMS=5000) as client:
        db=client[settings.mongodb_database]
        if command=='preflight':
            states=[json.loads(line) for line in docker('ps','--format','json').splitlines() if line.strip()]
            present={item['Service']:item for item in states}
            for service in ('backend','worker','frontend','mongodb'):
                if service not in present or present[service]['State']!='running' or present[service].get('Health')!='healthy':
                    raise ValueError('Docker services must already be running and healthy')
            paths=['app/worker.py','app/modules/analyses/repository.py','app/modules/analyses/processor.py','app/infrastructure/llm_registry.py']
            code='from pathlib import Path; import json,hashlib; from app.config import Settings; print(json.dumps({"database":Settings().mongodb_database,"hashes":{p:hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in '+repr(paths)+'}}))'
            deployed=json.loads(docker('exec','-T','worker','python','-c',code))
            if deployed['database']!=settings.mongodb_database:raise ValueError('Host and worker Mongo database settings differ')
            for path in paths:
                if deployed['hashes'][path]!=hashlib.sha256((ROOT/'backend'/path).read_bytes()).hexdigest():
                    raise ValueError('Worker image is stale; rebuild worker before E2E')
            if await db.analyses.count_documents({'status':{'$in':['queued','running']}}):
                raise ValueError('Analytics queue is busy; wait for current tasks before running E2E')
            return {'docker_worker':'healthy','worker_code':'current','queue':'idle'}
        email=validated(data)
        user=await db.users.find_one({'email':email})
        if user is None:
            if command in {'quiesce','cleanup'}:return {'clean':True}
            raise ValueError('Synthetic user missing')
        workspaces=await db.workspaces.find({'owner_id':user['_id']}).to_list()
        nonce=email.removeprefix('mock-e2e-').split('@')[0]
        for workspace in workspaces:
            if workspace['name']!='Synthetic Mock E2E '+nonce:raise ValueError('Unexpected workspace; refuse cleanup')
            if data.get('workspace_id') and workspace['_id']!=data['workspace_id']:raise ValueError('Workspace ownership mismatch')
        workspace_ids=[item['_id'] for item in workspaces]
        analyses=await db.analyses.find({'owner_id':user['_id']}).to_list()
        for job in analyses:
            if job.get('provider')!='mock' or job.get('model')!='mock-v1' or job.get('question')!=QUESTION:
                raise ValueError('Unexpected analysis; no cleanup or execution allowed')
        ids=[item['_id'] for item in analyses]
        if command=='verify':
            job=next((item for item in analyses if item['_id']==data['analysis_id']),None)
            assert job and job['workspace_id']==data['workspace_id'] and job['file_id']==data['file_id']
            assert job['status']=='succeeded' and job['progress']==100 and job['error'] is None
            assert job['created_at']<=job['started_at']<=job['finished_at']
            assert re.fullmatch(r'[0-9a-f]{32}',job['worker_id']) and 'claim_token' not in job
            assert job['result']['handler']=='mock-llm'
            assert job['result']['summary']['counts']=={'yes':1,'no':1,'unknown':1}
            assert job['result']['summary']['percentages']=={'yes':33.33,'no':33.33,'unknown':33.33}
            source=await db.files.find_one({'_id':data['file_id'],'workspace_id':data['workspace_id']})
            assert source and source['name']==FILE and source['dialogue_count']==3 and source['utterance_count']==3
            rows=await db.analysis_results.find({'analysis_id':job['_id']}).sort('position',1).to_list()
            dialogues=await db.dialogues.find({'file_id':source['_id']}).sort('position',1).to_list()
            assert len(rows)==len(dialogues)==3 and len(analyses)==1
            assert [row['dialogue_id'] for row in rows]==[item['_id'] for item in dialogues]
            assert [row['category'] for row in rows]==['yes','no','unknown']
            assert all(row['provider']=='mock' and row['model']=='mock-v1' for row in rows)
            return {'stored_results':3,'counts':{'yes':1,'no':1,'unknown':1},'worker_recorded':True}
        if command=='quiesce':
            # Fence only this synthetic account on failed tests; never stop the shared worker.
            running=any(job['status']=='running' for job in analyses)
            await db.analyses.update_many({'_id':{'$in':ids},'owner_id':user['_id'],'status':{'$in':['queued','running']}},
                {'$set':{'status':'failed','error':'Synthetic E2E cleanup','finished_at':datetime.now(UTC)},'$unset':{'claim_token':'','lease_until':''}})
            if running:await asyncio.sleep(min(settings.worker_heartbeat_seconds+1,11))
            await db.files.update_many({'workspace_id':{'$in':workspace_ids}}, {'$pull':{'active_analysis_ids':{'$in':ids}}})
            return {'synthetic_tasks_fenced':True}
        if command=='cleanup':
            if workspaces:raise ValueError('Delete synthetic files/workspace through HTTP before removing account')
            await db.analysis_results.delete_many({'analysis_id':{'$in':ids}})
            await db.analyses.delete_many({'owner_id':user['_id']})
            await db.sessions.delete_many({'user_id':user['_id']})
            await db.users.delete_one({'_id':user['_id'],'email':email})
            assert await db.analysis_results.count_documents({'analysis_id':{'$in':ids}})==0
            return {'clean':True}
        raise ValueError('Unknown support command')


def main():
    parser=argparse.ArgumentParser();parser.add_argument('command',choices=['fixture','preflight','verify','quiesce','cleanup'])
    args=parser.parse_args()
    if args.command=='fixture':
        from excel_helpers import xlsx
        sys.stdout.buffer.write(xlsx([['УТ клиента','Реплика','Роль'],['e2e-a','Да, вопрос решён.','Оператор'],
            ['e2e-b','Нет, вопрос не решён.','Клиент'],['e2e-c','Требуется уточнение.','Клиент']]))
        return
    data=json.load(sys.stdin) if args.command!='preflight' else {}
    try:print(json.dumps(asyncio.run(database_action(args.command,data)),ensure_ascii=False))
    except Exception as exc:
        print('Mock E2E support failed ('+type(exc).__name__+'); check Docker state, worker image and synthetic resource scope.',file=sys.stderr)
        raise SystemExit(1)

if __name__=='__main__':main()
