import asyncio
from datetime import timedelta
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
import wave

import pytest
from pydantic import ValidationError
from app.config import Settings
from app.modules.transcription.audio import AudioError, probe_audio
from app.modules.transcription.asr import ASRError, FasterWhisperASR
from app.modules.transcription.asr_runner import recognize
from app.modules.transcription.repository import TranscriptionRepository
from app.modules.transcription.schemas import ASRResult, Segment, AnalyzeTranscript
from app.modules.transcription.service import TranscriptionService
from app.modules.transcription.storage import AudioStorage
from app.modules.transcription.worker import TranscriptionWorker
from app.modules.workspaces.service import utc_now
from app.worker import AnalysisWorker
from test_analyses_integration import sign_in

META={"duration":2.0,"codec":"pcm_s16le","channels":1,"sample_rate":16000}
HEADERS={"Origin":"http://127.0.0.1:5174","X-CSRF-Protection":"1"}
integration=pytest.mark.skipif(os.getenv("CALLSCRIBE_RUN_INTEGRATION")!="1",reason="MongoDB integration opt-in")

def audio():
    out=io.BytesIO()
    with wave.open(out,"wb") as stream:
        stream.setnchannels(1);stream.setsampwidth(2);stream.setframerate(16000);stream.writeframes(b"\x00\x00"*32000)
    return out.getvalue()

class FakeASR:
    def __init__(self):self.calls=0
    async def transcribe(self,path,language):
        self.calls+=1
        assert path.is_file()
        return ASRResult(model="base",language="ru",segments=[Segment(start=0,end=1,text="Да, вопрос решён."),Segment(start=1,end=2,text="Синтетическая реплика.")])

@pytest.fixture
def transcription_app(mongo_app):
    http,inspect=mongo_app
    headers=sign_in(http,"transcription-owner@example.com")
    ws=http.post("/workspaces",json={"name":"Synthetic audio"},headers=headers).json()["id"]
    with patch("app.modules.transcription.service.probe_audio",new=AsyncMock(return_value=META)):
        yield http,inspect,ws,headers

def upload(fixture,key="audio-1",filename="synthetic.wav",body=None,language="ru"):
    http,inspect,ws,headers=fixture
    return http.post(f"/workspaces/{ws}/transcriptions",data={"language":language},files={"file":(filename,audio() if body is None else body)},headers={**headers,"Idempotency-Key":key})

@integration
def test_audio_job_worker_transcript_analysis_report_and_delete(transcription_app):
    http,inspect,ws,headers=transcription_app
    response=upload(transcription_app);assert response.status_code==202
    job=response.json();identifier=job["id"];base=f"/workspaces/{ws}/transcriptions/{identifier}"
    assert job["status"]=="queued" and not {"owner_id","sha256","claim_token","_id"}&job.keys()
    assert http.get(base+"/transcript").status_code==409
    assert http.delete(f"/workspaces/{ws}",headers=headers).status_code==409
    fake=FakeASR()
    async def run(db):
        worker=TranscriptionWorker(db,http.app.state.settings,fake)
        assert await worker.consume_one();assert not await worker.consume_one()
    inspect(run)
    assert fake.calls==1
    result=http.get(base+"/transcript?offset=1&limit=1").json()
    assert result["segments"]==[{"start":1.0,"end":2.0,"text":"Синтетическая реплика."}] and result["total_segments"]==2
    request={"question":"Вопрос решён?","provider":"mock","model":"mock-v1"}
    accepted=http.post(base+"/analyses",json=request,headers={**headers,"Idempotency-Key":"analysis-1"})
    assert accepted.status_code==202
    analysis=accepted.json()["analysis_id"]
    repeated=http.post(base+"/analyses",json=request,headers={**headers,"Idempotency-Key":"analysis-1"})
    assert repeated.status_code==202 and repeated.json()["analysis_id"]==analysis
    assert http.post(base+"/analyses",json={**request,"question":"Другой вопрос?"},headers={**headers,"Idempotency-Key":"analysis-1"}).status_code==409
    assert inspect(lambda db:db.analyses.count_documents({}))==1
    assert http.get(f"/workspaces/{ws}/files").json()["total"]==0
    assert http.delete(base,headers=headers).status_code==409
    inspect(lambda db:AnalysisWorker(db,http.app.state.settings).consume_one())
    report=http.get(f"/workspaces/{ws}/analyses/{analysis}/results").json()
    assert report["summary"]["counts"]=={"yes":1,"no":0,"unknown":0}
    stored=inspect(lambda db:db.analyses.find_one({"_id":analysis}));assert stored["transcription_id"]==identifier
    rows=inspect(lambda db:db.utterances.find({"file_id":identifier}).sort("position",1).to_list())
    assert [x["metadata"]["start"] for x in rows]==[0,1] and all(x["role"] is None for x in rows)
    assert http.delete(base,headers=headers).status_code==204
    assert http.get(base).status_code==404
    assert inspect(lambda db:db.utterances.count_documents({"file_id":identifier}))==0
    assert http.get(f"/workspaces/{ws}/analyses/{analysis}/results").json()==report

@integration
def test_upload_replay_and_conflict_after_auto_language_detection(transcription_app):
    first=upload(transcription_app,language="auto");assert first.status_code==202
    http,inspect,ws,headers=transcription_app
    inspect(lambda db:TranscriptionWorker(db,http.app.state.settings,FakeASR()).consume_one())
    repeated=upload(transcription_app,language="auto");assert repeated.status_code==202 and repeated.json()["id"]==first.json()["id"]
    assert upload(transcription_app,language="en").status_code==409
    assert upload(transcription_app,body=audio()+b"different",language="auto").status_code==409
    assert inspect(lambda db:db.transcriptions.count_documents({}))==1

@integration
@pytest.mark.parametrize("filename",["fake.pdf","fake.exe","fake.wav.exe"])
def test_extensions_rejected(transcription_app,filename):
    assert upload(transcription_app,filename=filename).status_code==422

@integration
@pytest.mark.parametrize("extension",[".wav",".mp3",".m4a"])
def test_supported_formats_use_bounded_probe(transcription_app,extension):
    assert upload(transcription_app,filename="synthetic"+extension).status_code==202

@integration
def test_empty_size_duration_and_corruption(transcription_app):
    http,inspect,ws,headers=transcription_app
    assert upload(transcription_app,body=b"").status_code==422
    http.app.state.settings.max_audio_upload_bytes=1024
    assert upload(transcription_app).status_code==413
    http.app.state.settings.max_audio_upload_bytes=50*1024*1024
    with patch("app.modules.transcription.service.probe_audio",new=AsyncMock(side_effect=AudioError("Файл повреждён"))):
        assert upload(transcription_app).status_code==422
    assert inspect(lambda db:db.transcriptions.count_documents({}))==0
    assert not inspect(lambda db:db.workspaces.find_one({"_id":ws})).get("transcription_ids")

@integration
def test_workspace_isolation_anonymous_and_csrf(transcription_app):
    http,inspect,ws,headers=transcription_app
    identifier=upload(transcription_app).json()["id"];base=f"/workspaces/{ws}/transcriptions/{identifier}"
    second=http.post("/workspaces",json={"name":"Second"},headers=headers).json()["id"]
    assert http.get(f"/workspaces/{second}/transcriptions/{identifier}").status_code==404
    assert http.post(base+"/retry",json={},headers={**headers,"X-CSRF-Token":"wrong"}).status_code==403
    assert http.delete(base,headers={**headers,"Origin":"https://attacker.invalid"}).status_code==403
    foreign=sign_in(http,"audio-other@example.com")
    assert http.get(base).status_code==404
    assert http.get(base+"/transcript").status_code==404
    assert http.delete(base,headers=foreign).status_code==404
    http.cookies.clear();assert http.get(base).status_code==401
    assert http.get(f"/workspaces/{ws}/transcriptions").status_code==401

@integration
def test_error_safe_retry_and_bounded_crash_recovery(transcription_app):
    http,inspect,ws,headers=transcription_app
    identifier=upload(transcription_app).json()["id"]
    bad=SimpleNamespace(transcribe=AsyncMock(side_effect=RuntimeError("PRIVATE AUDIO CONTENT")))
    inspect(lambda db:TranscriptionWorker(db,http.app.state.settings,bad).consume_one())
    base=f"/workspaces/{ws}/transcriptions/{identifier}"
    failed=http.get(base).json();assert failed["status"]=="failed" and "PRIVATE" not in failed["error"]
    assert http.post(base+"/retry",json={},headers=headers).status_code==202
    assert http.post(base+"/retry",json={},headers=headers).status_code==409
    async def crash(db):
        repo=TranscriptionRepository(db)
        first=await repo.claim("old",http.app.state.settings)
        await db.transcriptions.update_one({"_id":identifier},{"$set":{"lease_until":utc_now()-timedelta(seconds=1)}})
        await repo.recover(http.app.state.settings)
        assert (await repo.collection.find_one({"_id":identifier}))["status"]=="queued"
        assert not await repo.finish(first,result=await FakeASR().transcribe(Path(__file__),"ru"))
        second=await repo.claim("new",http.app.state.settings)
        await db.transcriptions.update_one({"_id":identifier},{"$set":{"lease_until":utc_now()-timedelta(seconds=1)}})
        await repo.recover(http.app.state.settings)
        assert (await repo.collection.find_one({"_id":identifier}))["status"]=="failed"
        assert await repo.claim("third",http.app.state.settings) is None
    inspect(crash)

@integration
def test_atomic_claim_and_concurrent_analysis_conversion(transcription_app):
    http,inspect,ws,headers=transcription_app
    identifier=upload(transcription_app).json()["id"]
    async def run(db):
        repo=TranscriptionRepository(db)
        claims=await asyncio.gather(repo.claim("one",http.app.state.settings),repo.claim("two",http.app.state.settings))
        assert sum(x is not None for x in claims)==1
        claim=next(x for x in claims if x)
        assert await repo.finish(claim,result=await FakeASR().transcribe(Path(__file__),"ru"))
        service=TranscriptionService(db,http.app.state.settings)
        from fastapi import HTTPException
        data=AnalyzeTranscript(question="Вопрос?",provider="mock",model="mock-v1")
        async def create():
            try:return (await service.analyze(ws,claim["owner_id"],identifier,data,"same")).analysis_id
            except HTTPException as exc:return exc.status_code
        results=await asyncio.gather(*(create() for _ in range(5)))
        ids={x for x in results if isinstance(x,str)}
        assert len(ids)==1 and await db.analyses.count_documents({})==1
        assert await db.dialogues.count_documents({"file_id":identifier})==1
        assert await db.utterances.count_documents({"file_id":identifier})==2
    inspect(run)

@integration
def test_quota_and_processing_delete_are_safe(transcription_app):
    http,inspect,ws,headers=transcription_app
    assert upload(transcription_app,key="one").status_code==202
    assert upload(transcription_app,key="two").status_code==202
    assert upload(transcription_app,key="three").status_code==429
    async def claim(db):return await TranscriptionRepository(db).claim("worker",http.app.state.settings)
    job=inspect(claim)
    assert http.delete(f"/workspaces/{ws}/transcriptions/{job['_id']}",headers=headers).status_code==409
    assert inspect(lambda db:db.transcriptions.count_documents({}))==2

@pytest.mark.parametrize("suffix,content",[(".wav",b"not wave"),(".mp3",b"not mp3"),(".m4a",b"not mp4")])
def test_audio_magic_rejects_mismatch_before_ffprobe(tmp_path,suffix,content):
    path=tmp_path/("synthetic"+suffix);path.write_bytes(content)
    with pytest.raises(AudioError):asyncio.run(probe_audio(path,suffix,7200))

def test_storage_paths_are_server_scoped(tmp_path):
    storage=AudioStorage(tmp_path)
    with pytest.raises(ValueError):storage.path("../escape","x", ".wav")
    with pytest.raises(ValueError):storage.path("a"*32,"b"*32,".exe")

def test_cpu_adapter_is_lazy_and_offline(tmp_path):
    model=Mock();model.transcribe.return_value=([SimpleNamespace(start=0,end=1,text=" Синтетика ")],SimpleNamespace(language="ru"))
    constructor=Mock(return_value=model)
    args=SimpleNamespace(model="base",cache=str(tmp_path),threads=2,audio="synthetic.wav",language="ru",max_chars=1000,max_segments=10,parent_pid=os.getppid())
    with patch.dict("sys.modules",{"faster_whisper":SimpleNamespace(WhisperModel=constructor)}):
        result=recognize(args)
    assert result["segments"]==[{"start":0,"end":1,"text":"Синтетика"}]
    kwargs=constructor.call_args.kwargs
    assert kwargs["device"]=="cpu" and kwargs["compute_type"]=="int8" and kwargs["local_files_only"] is True


def test_missing_model_is_clear_without_download(tmp_path):
    args=SimpleNamespace(model="base",cache=str(tmp_path),threads=2,audio="synthetic.wav",language="ru",max_chars=1000,max_segments=10,parent_pid=os.getppid())
    with patch.dict("sys.modules",{"faster_whisper":SimpleNamespace(WhisperModel=Mock(side_effect=OSError("sensitive path")))}):
        assert recognize(args)=={"error":"model_unavailable"}


def test_timeout_kills_asr_subprocess(tmp_path):
    path=tmp_path/"synthetic.wav";path.write_bytes(audio())
    class Process:
        returncode=None
        killed=False
        async def wait(self):
            while self.returncode is None:await asyncio.sleep(.001)
        def kill(self):self.killed=True;self.returncode=-9
    process=Process()
    settings=Settings(_env_file=None).model_copy(update={"asr_timeout_seconds":.01})
    async def run():
        with patch("asyncio.create_subprocess_exec",new=AsyncMock(return_value=process)):
            with pytest.raises(ASRError,match="время"):await FasterWhisperASR(settings).transcribe(path,"ru")
    asyncio.run(run());assert process.killed

@pytest.mark.parametrize("data",[{"start":2,"end":1,"text":"x"},{"start":0,"end":float('nan'),"text":"x"},{"start":0,"end":1,"text":" "}])
def test_segment_validation(data):
    with pytest.raises(ValidationError):Segment(**data)


def test_storage_cleanup_removes_only_job_owned_orphan_results(tmp_path):
    storage=AudioStorage(tmp_path);ws="a"*32;identifier="b"*32
    with storage.open_new(ws,identifier,".wav") as out:out.write(audio())
    temporary=storage.directory(ws,identifier)/"asr-orphan";temporary.mkdir();(temporary/"result.json").write_text('{"synthetic":true}')
    storage.remove(ws,identifier,".wav")
    assert not storage.directory(ws,identifier).exists()

@integration
def test_importing_and_missing_reservation_recovery(transcription_app):
    http,inspect,ws,headers=transcription_app
    async def run(db):
        identifier="c"*32;missing="d"*32;old=utc_now()-timedelta(hours=1)
        await db.transcriptions.insert_one({"_id":identifier,"workspace_id":ws,"owner_id":"synthetic","extension":".wav","status":"uploading","created_at":old,"idempotency_key":"orphan"})
        owner=(await db.workspaces.find_one({"_id":ws}))["owner_id"]
        await db.transcriptions.update_one({"_id":identifier},{"$set":{"owner_id":owner}})
        await db.workspaces.update_one({"_id":ws},{"$set":{"transcription_ids":[identifier,missing],f"transcription_reservations.{identifier}":old,f"transcription_reservations.{missing}":old}})
        worker=TranscriptionWorker(db,http.app.state.settings,FakeASR())
        await worker.cleanup();await worker.cleanup()
        assert await db.transcriptions.count_documents({})==0
        assert not (await db.workspaces.find_one({"_id":ws}))["transcription_ids"]
    inspect(run)


def test_ffprobe_reads_fragmented_json_until_eof(tmp_path, monkeypatch):
    import json
    from app.modules.transcription.audio import probe_audio
    path = tmp_path / "synthetic.wav"
    path.write_bytes(b"RIFF" + b"0" * 4 + b"WAVE" + b"0" * 4)
    raw = json.dumps({"format": {"duration": "2", "format_name": "wav"},
        "streams": [{"codec_type": "audio", "codec_name": "pcm_s16le", "channels": 1, "sample_rate": "16000"}]}).encode()
    class Stream:
        async def read(self, size):
            nonlocal raw
            chunk, raw = raw[:7], raw[7:]
            return chunk
    class Process:
        stdout = Stream()
        returncode = 0
        async def wait(self): return 0
    async def spawn(*args, **kwargs): return Process()
    monkeypatch.setattr("asyncio.create_subprocess_exec", spawn)
    assert asyncio.run(probe_audio(path, ".wav", 60))["duration"] == 2


def test_real_faster_whisper_audio_decoder_compatibility(tmp_path):
    # Exercise the actual PyAV boundary; no model, network, or recognition required.
    from faster_whisper.audio import decode_audio
    path = tmp_path / "synthetic.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(b"\x00\x00" * 16000)
    samples = decode_audio(str(path), sampling_rate=16000)
    assert len(samples) == 16000
    assert not samples.any()
