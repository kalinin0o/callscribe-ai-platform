"""Bounded FFprobe metadata validation; no speech model and no audio in logs."""
import asyncio
import json
import math

class AudioError(ValueError):
    pass

async def probe_audio(path, extension, max_duration):
    with path.open("rb") as stream:
        header = stream.read(16)
    valid = (extension == ".wav" and header[:4] in (b"RIFF", b"RF64") and header[8:12] == b"WAVE") or (
        extension == ".mp3" and (header[:3] == b"ID3" or (len(header)>1 and header[0] == 255 and header[1] & 224 == 224))) or (
        extension == ".m4a" and header[4:8] == b"ftyp")
    if not valid:
        raise AudioError("Содержимое не соответствует WAV, MP3 или M4A")
    process = None
    try:
        process = await asyncio.create_subprocess_exec("ffprobe", "-v", "error", "-show_entries",
            "format=format_name,duration:stream=codec_type,codec_name,channels,sample_rate:stream_disposition=attached_pic",
            "-of", "json", str(path), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=65536)
        async with asyncio.timeout(20):
            chunks, size = [], 0
            while chunk := await process.stdout.read(8192):
                size += len(chunk)
                if size > 65536:
                    raise AudioError("Слишком много метаданных аудио")
                chunks.append(chunk)
            data = b"".join(chunks)
            await process.wait()
        if process.returncode:
            raise AudioError("Аудиофайл повреждён или формат не поддерживается")
        metadata = json.loads(data)
        streams = metadata.get("streams", [])
        audio = [item for item in streams if item.get("codec_type") == "audio"]
        duration = float(metadata["format"]["duration"])
        formats = metadata["format"]["format_name"].split(",")
        expected = "wav" if extension == ".wav" else "mp3" if extension == ".mp3" else "mp4"
        if expected not in formats or len(audio) != 1 or len(streams)>4 or any(
            item.get("codec_type") == "video" and not item.get("disposition", {}).get("attached_pic") for item in streams):
            raise AudioError("Нужен аудиофайл с одной звуковой дорожкой")
        if not math.isfinite(duration) or not 0 < duration <= max_duration:
            raise AudioError("Превышена допустимая длительность аудио или длительность неизвестна")
        if not 0 < int(audio[0].get("channels", 0)) <= 8 or not 0 < int(audio[0].get("sample_rate", 0)) <= 192000:
            raise AudioError("Неподдерживаемые параметры аудио")
        return {"duration": duration, "codec": audio[0]["codec_name"],
                "channels": int(audio[0]["channels"]), "sample_rate": int(audio[0]["sample_rate"])}
    except FileNotFoundError:
        raise AudioError("FFprobe недоступен. Установите FFmpeg или используйте Docker") from None
    except (TimeoutError, KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, AudioError):
            raise
        raise AudioError("Не удалось проверить аудио: повреждённый файл или timeout") from None
    finally:
        if process is not None and process.returncode is None:
            process.kill()
            await process.wait()
