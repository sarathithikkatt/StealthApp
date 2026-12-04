#!/usr/bin/env python
"""Subprocess transcription worker.

Protocol: parent sends JSON per line to stdin:
  {"cmd":"load","model":"base","device":"auto","compute_type":"auto","initial_prompt":"..."}
  {"cmd":"transcribe","pcm":"<base64>","rate":16000}
  {"cmd":"quit"}

Child responds with JSON per line:
  {"status":"started"|"loading model ..."|"ready"}
  {"warning":"..."}
  {"text":"..."}
  {"error":"..."}

This isolates native crashes inside the subprocess.
"""

import base64
import json
import sys
import traceback


def _load_whisper_model(
    WhisperModel,
    model_size: str,
    device: str,
    compute_type: str,
    out_stream=None,
):
    """Load WhisperModel with requested device/compute_type, falling back to CPU int8."""
    out = out_stream or sys.stdout
    try:
        return WhisperModel(model_size, device=device, compute_type=compute_type), device, compute_type
    except Exception as exc:
        if device == "cpu" and compute_type == "int8":
            raise
        warn_msg = (
            f"Whisper load failed with device={device!r}, compute_type={compute_type!r} "
            f"({exc}); falling back to device='cpu', compute_type='int8'."
        )
        out.write(json.dumps({"warning": warn_msg}) + "\n")
        out.flush()
        print(f"[WARNING] {warn_msg}", file=sys.stderr, flush=True)
        return WhisperModel(model_size, device="cpu", compute_type="int8"), "cpu", "int8"


def _handle_line(
    line: str,
    state: dict,
    *,
    in_stream=None,
    out_stream=None,
) -> bool:
    """Process one JSON line. Returns False when 'quit' is received."""
    out = out_stream or sys.stdout
    try:
        obj = json.loads(line)
    except Exception as e:
        out.write(json.dumps({"error": f"protocol error: {e}"}) + "\n")
        out.flush()
        return True

    cmd = obj.get("cmd")
    if cmd == "load":
        model_size = obj.get("model", "base")
        device = obj.get("device", "auto") or "auto"
        compute_type = obj.get("compute_type", "auto") or "auto"
        state["initial_prompt"] = obj.get(
            "initial_prompt", "This is a conversation in Indian English."
        )
        state["model_size"] = model_size
        try:
            import numpy as _np
            from faster_whisper import WhisperModel as _WhisperModel

            state["np"] = _np
            state["WhisperModel"] = _WhisperModel
            out.write(json.dumps({"status": f"loading model {model_size}"}) + "\n")
            out.flush()
            model, used_dev, used_ct = _load_whisper_model(
                _WhisperModel, model_size, device, compute_type, out_stream=out
            )
            state["model"] = model
            state["device"] = used_dev
            state["compute_type"] = used_ct
            out.write(json.dumps({"status": "ready"}) + "\n")
            out.flush()
        except Exception as e:
            out.write(json.dumps({"error": f"model load failed: {e}"}) + "\n")
            out.flush()
            traceback.print_exc(file=sys.stderr)

    elif cmd == "transcribe":
        model = state.get("model")
        np = state.get("np")
        if model is None or np is None:
            out.write(json.dumps({"error": "model not loaded"}) + "\n")
            out.flush()
            return True

        b64 = obj.get("pcm", "")
        initial_prompt = obj.get(
            "initial_prompt",
            state.get("initial_prompt", "This is a conversation in Indian English."),
        )
        try:
            pcm = base64.b64decode(b64)
            audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32767.0
            if len(audio) > 0:
                max_val = np.max(np.abs(audio))
                if 0.1 < max_val < 1.0:
                    audio = audio / max_val

            def _run_transcribe(m):
                segs, _ = m.transcribe(
                    audio,
                    beam_size=5,
                    best_of=5,
                    language="en",
                    vad_filter=True,
                    initial_prompt=initial_prompt,
                    temperature=[0.0, 0.2, 0.4],
                )
                return " ".join(
                    s.text.strip() for s in segs if getattr(s, "text", "").strip()
                ).strip()

            try:
                full_text = _run_transcribe(model)
            except Exception as exc:
                # Some CUDA/cuDNN errors only trigger lazily during the first inference
                if state.get("device") != "cpu" and state.get("WhisperModel") is not None:
                    warn_msg = (
                        f"Whisper runtime inference failed on {state.get('device')}: {exc}; "
                        "falling back to cpu/int8."
                    )
                    out.write(json.dumps({"warning": warn_msg}) + "\n")
                    out.flush()
                    model = state["WhisperModel"](
                        state.get("model_size", "base"), device="cpu", compute_type="int8"
                    )
                    state["model"] = model
                    state["device"] = "cpu"
                    state["compute_type"] = "int8"
                    full_text = _run_transcribe(model)
                else:
                    raise

            out.write(json.dumps({"text": full_text}) + "\n")
            out.flush()
        except Exception as e:
            out.write(json.dumps({"error": f"transcribe failed: {e}"}) + "\n")
            out.flush()

    elif cmd == "quit":
        return False

    else:
        out.write(json.dumps({"error": f"unknown cmd: {cmd}"}) + "\n")
        out.flush()

    return True


def main(in_stream=None, out_stream=None):
    in_s = in_stream or sys.stdin
    out_s = out_stream or sys.stdout
    state: dict = {
        "model": None,
        "np": None,
        "WhisperModel": None,
        "device": "cpu",
        "compute_type": "int8",
        "model_size": "base",
        "initial_prompt": "This is a conversation in Indian English.",
    }

    # Signal started; parent should send a `load` command to load the model.
    out_s.write(json.dumps({"status": "started"}) + "\n")
    out_s.flush()

    for line in in_s:
        line = line.lstrip("\ufeff").strip()
        if not line:
            continue
        if not _handle_line(line, state, in_stream=in_s, out_stream=out_s):
            break


if __name__ == "__main__":
    main()
