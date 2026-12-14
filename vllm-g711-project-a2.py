import base64
import hashlib
import itertools
import json
from pathlib import Path
import sys
import types
import wave

src = Path(sys.argv[1])
samples = Path(sys.argv[2])
output = Path(sys.argv[3]) if len(sys.argv) > 3 else None
if output is not None:
    output.mkdir(exist_ok=True, parents=True)
sys.path.insert(0, str(src))
for name in ("vllm_omni", "vllm_omni.engine"):
    package = types.ModuleType(name)
    package.__path__ = [str(src.joinpath(*name.split(".")))]
    sys.modules[name] = package

from vllm_omni.engine.duplex.events import AudioDelta
from vllm_omni.engine.duplex.realtime_events import RealtimeProjectionState, project_internal_event
from vllm_omni.protocol.realtime.session import RealtimeInputDefaults


def convert(pcm, codec, lengths, terminal):
    state = RealtimeProjectionState(session_id="wire", defaults=RealtimeInputDefaults(output_audio_format=codec))
    project_internal_event(state, {"type": "response.created", "response_id": "r"})
    audio = []
    offset = 0
    for length in itertools.cycle(lengths):
        if offset == len(pcm):
            break
        payload = pcm[offset:offset + 2 * length]
        offset += len(payload)
        delta = {
            "type": "response.output_audio.delta",
            "response_id": "r",
            "audio": base64.b64encode(payload).decode(),
            "format": "pcm16",
            "sample_rate_hz": 24000,
        }
        events = project_internal_event(state, delta)
        audio.extend(event.audio for event in events if isinstance(event, AudioDelta))
    terminal_events = project_internal_event(state, {"type": terminal, "response_id": "r"})
    tail = [event.audio for event in terminal_events if isinstance(event, AudioDelta)]
    return b"".join(audio + tail), sum(map(len, tail))


for wav_path in sorted(samples.glob("*-pcm16.reply*.wav")):
    with wave.open(str(wav_path)) as clip:
        assert (clip.getframerate(), clip.getnchannels(), clip.getsampwidth()) == (24000, 1, 2)
        pcm = clip.readframes(clip.getnframes())
    for codec in ("g711_alaw", "g711_ulaw"):
        contiguous, _ = convert(pcm, codec, [len(pcm)], "response.done")
        split, tail = convert(pcm, codec, [1000, 1400, 317, 23, 1024, 128], "response.done")
        cancelled, cancelled_tail = convert(pcm, codec, [1000, 1400, 317, 23, 1024, 128], "audio.cancelled")
        if output is not None:
            extension = "alaw" if codec == "g711_alaw" else "ulaw"
            for label, data in (("whole", contiguous), ("split", split), ("cancelled", cancelled)):
                (output / f"{wav_path.stem}.{label}.{extension}").write_bytes(data)
        print(json.dumps({
            "audio": wav_path.name,
            "codec": codec,
            "source_samples": len(pcm) // 2,
            "whole_bytes": len(contiguous),
            "split_bytes": len(split),
            "exact_match": split == contiguous,
            "wire_sha256": hashlib.sha256(split).hexdigest(),
            "normal_tail_bytes": tail,
            "cancel_tail_bytes": cancelled_tail,
            "pre_cancel_bytes": len(cancelled),
        }))
