# Voice references & samples

Base previews (ElevenLabs) and cleaned 24 kHz mono references used for local cloning:

- `monika_preview.mp3` → `monika_ref_clean.wav` — Monika Sogam - Premium Hindi Commercial (`f1abxvIEijusskcPWE5x`), default Higgs voice.
- `chintu_preview.mp3` → `chintu_ref.wav` — Chintu (Chatterbox clone).
- `izumi_preview.mp3` → `izumi_ref_clean.wav` — Izumi - Sultry and Demanding Diva (Chatterbox Turbo/Izumi B).

`../samples/` holds rendered showcase clips for Monika, Chintu and Izumi.

Large binaries are not tracked in git (kept in `~/tts-higgs`):
- `gguf/higgs-v3-tts-v2.gguf` — 3.3 GB mixed GGUF (attn Q8_0 / FFN Q4_K / codec F16) built from `bosonai/higgs-tts-3-4b`.
- `HiggsTTS.cpp/build-cu/bin/higgs_server` — CUDA build of https://github.com/Rafa00127/HiggsTTS.cpp @ `2faff73`, with local fixes in `docs/higgs-server.patch` (serialize requests with `g_request_mutex`; link `ws2_32` only on Windows). Rebuild: clone, `git apply docs/higgs-server.patch`, `cmake -B build-cu -DGGML_CUDA=ON`, `cmake --build build-cu --config Release -j`.
- Tokenizer: `gguf/higgs_tts_v3_tokenizer.json` (from HuggingFace `NeemaShioSe/HiggsTTS3.gguf`).
