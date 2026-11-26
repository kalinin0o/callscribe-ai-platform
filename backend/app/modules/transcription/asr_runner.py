"""Isolated inference entrypoint. Lazy SDK import, CPU/int8, local cache only."""
import argparse
import json
import os
from pathlib import Path
import sys

def recognize(args):
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["HF_HUB_OFFLINE"] = "1"
    if sys.platform.startswith("linux"):
        # Do not keep an inference orphan alive if its supervising worker is killed.
        import ctypes
        import signal
        parent = args.parent_pid
        if os.getppid() != parent:
            raise RuntimeError("Supervisor exited")
        ctypes.CDLL(None).prctl(1, signal.SIGKILL)
        if os.getppid() != parent:
            raise RuntimeError("Supervisor exited")
    from faster_whisper import WhisperModel
    try:
        model = WhisperModel(args.model, device="cpu", compute_type="int8", cpu_threads=args.threads,
                             num_workers=1, download_root=args.cache, local_files_only=True)
    except Exception:
        return {"error": "model_unavailable"}
    segments, info = model.transcribe(args.audio, language=None if args.language=="auto" else args.language,
                                      beam_size=1, condition_on_previous_text=False, vad_filter=True)
    rows, total = [], 0
    for item in segments:
        text = item.text.strip()
        if not text:
            continue
        total += len(text)
        if total > args.max_chars or len(rows) >= args.max_segments:
            return {"error": "output_limit"}
        rows.append({"start": item.start, "end": item.end, "text": text})
    if not rows:
        return {"error": "no_speech"}
    return {"model": args.model, "language": info.language, "segments": rows,
            "provider": "faster-whisper", "device": "cpu", "compute_type": "int8"}

def main():
    parser = argparse.ArgumentParser()
    for name in ("audio", "output", "language", "model", "cache"):
        parser.add_argument("--"+name, required=True)
    for name in ("parent-pid", "threads", "max-chars", "max-segments"):
        parser.add_argument("--"+name, required=True, type=int)
    args = parser.parse_args()
    try:
        data = recognize(args)
    except Exception:
        data = {"error": "asr_failed"}
    raw = json.dumps(data, ensure_ascii=False)
    if len(raw.encode("utf-8")) > 8 * 1024 * 1024:
        raw = json.dumps({"error": "output_limit"})
    Path(args.output).write_text(raw, encoding="utf-8")

if __name__ == "__main__":
    main()
