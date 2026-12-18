# Native A2 WebSocket validation

The serving process used vLLM-Omni commit `a79f0458f53a19506842a336432c6ae471139f68` and MiniCPM-o 4.5 on a single Ascend 910B4 (32 GiB HBM). The runtime was staged from the project's ARM64 Ascend CI base `v0.35.0`, with CANN 9.3 and isolated Omni dependencies. The serving process hosted the three-stage duplex pipeline. The tests sent 20 ms frames directly to its `/v1/realtime` WebSocket. The same Mandarin synthetic fixture pair in `../fixtures` was used for each codec.

| Wire format (input/output) | Prompt end to first audio, ms | Barge-in onset to cancellation event, ms | Interruption end to new audio, ms | Stale old-reply bytes after stop |
| --- | ---: | ---: | ---: | ---: |
| PCM16, 16 kHz / 24 kHz | 3214.85 | 107.51 | 4301.46 | 0 |
| PCMA, 8 kHz / 8 kHz | 5901.45 | 131.88 | 5728.39 | 0 |
| PCMU, 8 kHz / 8 kHz | 3176.90 | 108.76 | 3943.27 | 0 |

Each measured trial interrupted an active reply and received a `response.done` terminal with reason `turn_detected`. The follow-up response completed and answered the spoken question "one plus one" correctly. Audio event formats, sample rates, byte counts and the decoded WAV frame counts were checked. Event latencies use the client's clock and synthetic playback acknowledgment. Each format contributes one measured trial across two server launches.

The first PCM trial in `first-run` reached the 38 second probe budget during the initial Code2Wav graph warm-up. Both G.711 trials in that launch succeeded. A second launch of the same commit used a 110 second budget, with a PCM warm-up trial followed by the measured PCM trial. Both succeeded. The first-run timeout and warm-up data are included.

The YAML records deployment parameters with a placeholder for the local Silero VAD ONNX file (snapshot `8b14476858ef240c50b3884bb38cc67290c1cc70`). The file hashes in `source-sha256.txt` match the named files at the serving commit.

With the server started using the provided deployment YAML and valid model and VAD paths, run from this directory:

```bash
python benchmark-native-full-followup.py --url 'ws://127.0.0.1:8101/v1/realtime?duplex=1&model=minicpm-o-4_5&autostart=0' \
  --fixtures ../fixtures --policy barge_in_on_speech --cases 1 --output first-run-replay
python benchmark-native-pcm-retry.py --url 'ws://127.0.0.1:8101/v1/realtime?duplex=1&model=minicpm-o-4_5&autostart=0' \
  --fixtures ../fixtures --policy barge_in_on_speech --cases 1 --output pcm-warmup-replay
python benchmark-native-pcm-retry.py --url 'ws://127.0.0.1:8101/v1/realtime?duplex=1&model=minicpm-o-4_5&autostart=0' \
  --fixtures ../fixtures --policy barge_in_on_speech --cases 1 --output pcm-measured-replay
```
