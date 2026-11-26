"""Async ASR boundary: a bounded CPU subprocess can be terminated, unlike a thread."""
import asyncio
import json
import sys
import os
import tempfile
from pathlib import Path
from typing import Protocol
from app.modules.transcription.schemas import ASRResult

class ASRError(ValueError):
    pass

class ASRProvider(Protocol):
    async def transcribe(self, path: Path, language: str) -> ASRResult: ...

class FasterWhisperASR:
    def __init__(self, settings):
        self.settings = settings

    async def transcribe(self, path, language):
        process = None
        with tempfile.TemporaryDirectory(prefix="asr-", dir=path.parent) as folder:
            output = Path(folder) / "result.json"
            try:
                process = await asyncio.create_subprocess_exec(sys.executable, "-m", "app.modules.transcription.asr_runner",
                    "--audio", str(path), "--output", str(output), "--language", language,
                    "--model", self.settings.asr_model, "--cache", str(self.settings.asr_model_cache.resolve()),
                    "--parent-pid", str(os.getpid()), "--threads", str(self.settings.asr_cpu_threads), "--max-chars", str(self.settings.asr_max_text_chars),
                    "--max-segments", str(self.settings.asr_max_segments),
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                    env={key:value for key,value in os.environ.items() if not any(
                        term in key.upper() for term in ("API_KEY", "PASSWORD", "SECRET", "TOKEN", "MONGODB_URI"))})
                async with asyncio.timeout(self.settings.asr_timeout_seconds):
                    await process.wait()
                if not output.is_file() or output.stat().st_size > 8 * 1024 * 1024:
                    raise ASRError("ASR завершился без допустимого результата")
                data = json.loads(output.read_text(encoding="utf-8"))
                if data.get("error"):
                    messages = {"model_unavailable": "ASR-модель недоступна в локальном кэше. Подготовьте base/small вручную",
                                "no_speech": "Речь не распознана", "output_limit": "Превышен лимит транскрипта"}
                    raise ASRError(messages.get(data["error"], "Ошибка распознавания аудио"))
                if process.returncode:
                    raise ASRError("Ошибка ASR-процесса")
                return ASRResult.model_validate(data)
            except TimeoutError:
                raise ASRError("Превышено время распознавания аудио") from None
            except (OSError, json.JSONDecodeError) as exc:
                raise ASRError("ASR недоступен; проверьте зависимости и локальный кэш модели") from None
            finally:
                if process is not None and process.returncode is None:
                    process.kill()
                    await process.wait()
