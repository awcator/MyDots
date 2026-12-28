#!/usr/bin/env python3
"""Silero VAD sidecar: reads 16 kHz mono s16le PCM on stdin, writes speech probability + RMS
to a JSON state file every ~80 ms. Used by loop.sh instead of an amplitude threshold."""
import os, sys, json, time
import numpy as np
import onnxruntime as ort

D = os.path.expanduser("~/.local/share/claude-voice")
MODEL = os.environ.get("VAD_MODEL", os.path.join(D, "silero_vad.onnx"))
STATE = os.environ.get("VAD_STATE", os.path.join(D, "vad.json"))
LOG = os.environ.get("VAD_LOG")
CHUNK = 512

so = ort.SessionOptions()
so.intra_op_num_threads = 1
so.inter_op_num_threads = 1
sess = ort.InferenceSession(MODEL, sess_options=so, providers=["CPUExecutionProvider"])
in_names = {i.name for i in sess.get_inputs()}
input_name = next(n for n in in_names if n not in ("state", "sr"))
state = np.zeros((2, 1, 128), dtype=np.float32)
sr = np.array(16000, dtype=np.int64)
context = np.zeros(64, dtype=np.float32)   # silero v5 prepends 64 samples of context
last = 0.0

def read_exact(n):
    buf = b""
    while len(buf) < n:
        part = sys.stdin.buffer.read(n - len(buf))
        if not part:
            return None
        buf += part
    return buf

while True:
    raw = read_exact(CHUNK * 2)
    if raw is None:
        break
    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    x = np.concatenate([context, audio])
    context = audio[-64:].copy()
    prob, state = sess.run(None, {input_name: x.reshape(1, -1), "state": state, "sr": sr})
    p = float(np.asarray(prob).reshape(-1)[0])
    rms = float(np.sqrt(np.mean(audio ** 2)))
    now = time.time()
    if LOG:
        with open(LOG, "a") as f:
            f.write(f"{now:.3f} {p:.4f} {rms:.4f}\n")
    if now - last >= 0.08:
        try:
            tmp = STATE + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"prob": p, "rms": rms, "t": now}, f)
            os.replace(tmp, STATE)
        except OSError:
            pass
        last = now
