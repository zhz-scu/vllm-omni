"""Time the installed server's wire conversion helpers independently of inference."""
import argparse
import base64
import json
from pathlib import Path
from time import perf_counter_ns

import numpy as np
from scipy.signal import resample_poly

from benchmark import MODES, read_pcm, wire_audio
from vllm_omni.protocol.realtime.audio import convert_input_audio_to_pcm_f32, convert_output_audio


def measure(function, chunks):
    for chunk in chunks:
        function(chunk)
    samples = []
    for _ in range(50):
        for chunk in chunks:
            begin = perf_counter_ns()
            function(chunk)
            samples.append(perf_counter_ns() - begin)
    return {"n": len(samples), "p50_ms": round(float(np.percentile(samples, 50)) / 1_000_000, 5),
            "p95_ms": round(float(np.percentile(samples, 95)) / 1_000_000, 5),
            "samples_ns": samples}


def b64_chunks(data, step):
    return [base64.b64encode(data[i:i+step]).decode("ascii") for i in range(0, len(data)-step+1, step)]


def run(fixtures):
    sources = [read_pcm(path) for path in sorted(fixtures.glob("*-prompt.wav"))]
    native_replies = []
    for source in sources:
        pcm = resample_poly(np.frombuffer(source, dtype="<i2").astype(np.float32), 3, 2)
        native_replies.extend(b64_chunks(np.clip(np.rint(pcm), -32768, 32767).astype("<i2").tobytes(), 9600))
    for mode in MODES:
        rate, bytes_per_chunk = (16000, 6400) if mode == "pcm16" else (8000, 1600)
        inbound = [chunk for source in sources for chunk in b64_chunks(wire_audio(source, mode), bytes_per_chunk)]
        up = measure(lambda chunk: convert_input_audio_to_pcm_f32(chunk, mode, sample_rate_hz=rate), inbound)
        down = measure(lambda chunk: convert_output_audio(chunk, source_fmt="pcm16", target_fmt=mode,
                       source_sample_rate_hz=24000, target_sample_rate_hz=8000 if rate == 8000 else None),
                       native_replies)
        print(json.dumps({"mode": mode, "chunk_ms": 200, "up": up, "down": down}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, default=Path("fixtures"))
    run(parser.parse_args().fixtures)
