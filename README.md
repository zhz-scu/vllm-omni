# MiniCPM-o Realtime Web G.711 on Ascend A2

This run used the Realtime Web proxy from vLLM-Omni commit
`329831f99def3d06bb2b768c62ec88c4413073fc` (base
`6b1b94eb996eac774b117a457399ded1637be0fa`) with a vLLM and
vLLM-Omni 0.34.0 inference backend. The backend served
`openbmb/MiniCPM-o-4_5` on one Ascend 910B4 (A2, CANN 9.3.0).
The client ran on the same host with one active session, a 200 ms send
cadence, and the default model-controlled overlap policy. The cancellation
control sends `response.cancel` immediately before the interjection.

- [Inputs](fixtures): original Mandarin scripts and synthesized 16 kHz
  mono PCM clips. The clips were generated with eSpeak NG 1.50 and FFmpeg
  4.4.2. They contain no recordings of human speech.
- [Warmup](warmup): one pair in each mode before measurement.
- [Model-controlled overlap](paired-native) and
  [explicit cancel](paired-cancel): five input pairs each. The mode order
  rotates between pairs. Each directory contains the trial records, per-trial
  WebSocket events, and MiniCPM-o-generated reply WAVs decoded from the
  received packets. Those WAVs are functional test outputs.
- [Separate conversion timings](server-conversion.jsonl) and
  [aggregate](summary.json): CPU conversion costs for 200 ms blocks,
  timed outside inference. The PCM output path bypasses codec conversion.

Reply latency starts at the last prompt packet and ends at the first
non-silent audio packet. The explicit-cancel control ends at the matching
cancellation event. These are WebSocket measurements. The replay client does
not measure a physical speaker, and the run did not instrument the browser
device or establish a latency improvement. Missing events remain null.
Each P95 is interpolated from the available observations.

## Reproduce

Install the released backend and start its native MiniCPM-o duplex server.
Run the Realtime Web proxy from the pinned web commit. The replay uses
Python 3.12, NumPy 1.26.4, SciPy 1.13.1 and websockets 17.4. The checked-in
fixtures can be regenerated with `python generate_fixtures.py`.

From this directory, set `REPLAY_URL` to the running proxy's
`/v1/realtime?duplex=1&model=minicpm-o-4_5&autostart=0` WebSocket URL.
Use a new result directory for each run.

```bash
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
mkdir -p rerun
python benchmark.py --url "$REPLAY_URL" --cases 1 --output rerun/warmup
python benchmark.py --url "$REPLAY_URL" --output rerun/paired-native --policy default
python benchmark.py --url "$REPLAY_URL" --output rerun/paired-cancel --policy client_cancel
python conversion.py > rerun/server-conversion.jsonl
python summarize.py rerun > rerun/summary.json
```
