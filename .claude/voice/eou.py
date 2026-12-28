#!/usr/bin/env python3
"""Smart Turn v3.2 end-of-turn sidecar.
Polls <dir>/eou.req for a WAV path; writes completion probability to <dir>/eou.res.
Uses ~8 MB int8 ONNX model, CPU only."""
import os, time
import numpy as np, wave
import onnxruntime as ort
from transformers import WhisperFeatureExtractor

D = os.path.expanduser("~/.local/share/claude-voice")
MODEL = os.environ.get("EOU_MODEL", os.path.join(D, "smart-turn-v3.2-cpu.onnx"))
REQ = os.path.join(D, "eou.req")
RES = os.path.join(D, "eou.res")
SR = 16000
N = 8 * SR

so = ort.SessionOptions()
so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
so.inter_op_num_threads = 1
so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
sess = ort.InferenceSession(MODEL, sess_options=so, providers=["CPUExecutionProvider"])
fe = WhisperFeatureExtractor(chunk_length=8)

def predict(a):
    a = a[-N:]
    if len(a) < N:
        a = np.concatenate([np.zeros(N - len(a), dtype=np.float32), a])
    feats = fe(a, sampling_rate=SR, return_tensors="np", padding="max_length",
               max_length=N, truncation=True, do_normalize=True).input_features
    feats = feats.squeeze(0).astype(np.float32)
    out = sess.run(None, {"input_features": np.expand_dims(feats, 0)})
    return float(np.asarray(out[0]).reshape(-1)[0])

while True:
    if os.path.exists(REQ):
        try:
            path = open(REQ).read().strip()
            os.remove(REQ)
        except OSError:
            time.sleep(0.05); continue
        try:
            with wave.open(path, "rb") as w:
                sr, ch = w.getframerate(), w.getnchannels()
                a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
            if ch > 1:
                a = a.reshape(-1, ch).mean(axis=1)
            prob = predict(a)
        except Exception:
            prob = -1.0
        try:
            tmp = RES + ".tmp"
            with open(tmp, "w") as f:
                f.write(f"{prob:.6f}")
            os.replace(tmp, RES)
        except OSError:
            pass
    time.sleep(0.05)
