"""Paired MiniCPM-o realtime replay on one A2 session at a time (Python 3.12)."""
import argparse
import asyncio
import audioop
import base64
import json
from pathlib import Path
from time import perf_counter
import wave

import numpy as np
from scipy.signal import firwin, lfilter
from websockets.asyncio.client import connect

MODES = ("pcm16", "g711_alaw", "g711_ulaw")
CHUNK_SECONDS = 0.02
URL = "ws://127.0.0.1:7862/v1/realtime?duplex=1&model=minicpm-o-4_5&autostart=0"


def read_pcm(path):
    with wave.open(str(path), "rb") as source:
        if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (1, 2, 16000):
            raise ValueError(f"Expected mono 16 kHz PCM16 in {path}")
        return source.readframes(source.getnframes())


def write_pcm(path, pcm, rate):
    with wave.open(str(path), "wb") as clip:
        clip.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        clip.writeframes(pcm)


def wire_audio(pcm, mode):
    # The same Hamming-windowed 65-tap 3.4 kHz low-pass used in the web client.
    bytes_per_frame = round(16000 * CHUNK_SECONDS) * 2
    pcm += bytes(-len(pcm) % bytes_per_frame)
    if mode == "pcm16":
        return pcm
    kernel = firwin(65, 3400, fs=16000)
    filtered = lfilter(kernel, [1.0], np.frombuffer(pcm, dtype="<i2"))[1::2]
    narrow_pcm = np.clip(np.floor(filtered + 0.5), -32768, 32767).astype("<i2").tobytes()
    encoder = audioop.lin2alaw if mode == "g711_alaw" else audioop.lin2ulaw
    return encoder(narrow_pcm, 2)


def decode(raw, mode):
    if mode == "pcm16":
        return raw
    decoder = audioop.alaw2lin if mode == "g711_alaw" else audioop.ulaw2lin
    return decoder(raw, 2)


def response_id(event):
    return event.get("response_id") or (event.get("response") or {}).get("id")


async def run_trial(url, fixture, mode, prompt, interruption, output, policy):
    input_rate, output_rate = (16000, 24000) if mode == "pcm16" else (8000, 8000)
    chunk_bytes = round(input_rate * CHUNK_SECONDS) * (2 if mode == "pcm16" else 1)
    settings = {"modalities": ["audio", "text"], "voice": "default",
                "instructions": "请听用户说话并用中文回答。", "extra_body": {"auto_response": True}}
    if policy == "barge_in_on_speech":
        settings["overlap_policy"] = policy
        settings["turn_detection"] = {"type": "server_vad", "threshold": 0.5,
                                      "prefix_padding_ms": 300, "silence_duration_ms": 500}
    if mode != "pcm16":
        fmt = {"type": f"audio/{mode}", "rate": 8000}
        settings["audio"] = {"input": {"format": fmt}, "output": {"format": fmt}}

    wire_prompt = wire_audio(prompt, mode)
    wire_interrupt = wire_audio(interruption, mode)
    silence = wire_audio(bytes(round(32000 * CHUNK_SECONDS)), mode)
    origin = perf_counter()
    now = lambda: (perf_counter() - origin) * 1000
    times, events, faults = {}, [], []
    output_audio = {}
    first_response = None
    terminal = set()
    followup_response = None
    last_acked_ms = 0
    stale_bytes = 0

    async with connect(url, proxy=None, open_timeout=8) as socket:
        async def send(event):
            await socket.send(json.dumps(event, separators=(",", ":")))

        await send({"type": "session.update", "session": settings})
        async with asyncio.timeout(12):
            while True:
                reply = json.loads(await socket.recv())
                if reply["type"] == "error":
                    raise RuntimeError(reply["error"])
                if reply["type"] == "session.updated":
                    if mode != "pcm16" and reply["session"]["audio"] != settings["audio"]:
                        raise ValueError(f"Unexpected negotiation for {mode}: {reply['session']['audio']}")
                    policy_ack = reply["session"].get("overlap_policy")
                    if policy == "barge_in_on_speech" and policy_ack != policy:
                        raise ValueError(f"Unexpected overlap policy: {policy_ack}")
                    events.append({"at_ms": round(now(), 2), "type": "verified_session",
                                   "audio": reply["session"].get("audio"), "overlap_policy": policy_ack})
                    break

        async def receive():
            nonlocal first_response, stale_bytes, followup_response
            async for message in socket:
                received = now()
                event = json.loads(message)
                kind = event["type"]
                reply_id = response_id(event)
                entry = {"at_ms": round(received, 2), "type": kind, "response_id": reply_id}
                if kind in {"response.output_audio.delta", "response.audio.delta"}:
                    encoded = event.get("delta") or event.get("audio")
                    if not encoded:
                        continue
                    raw = base64.b64decode(encoded, validate=True)
                    if event.get("format") != mode or event.get("sample_rate_hz") != output_rate:
                        faults.append({"wire_mismatch": {k: event.get(k) for k in ("format", "sample_rate_hz")}})
                        continue
                    pcm = decode(raw, mode)
                    entry["wire_bytes"] = len(raw)
                    entry["format"] = event["format"]
                    entry["sample_rate_hz"] = event["sample_rate_hz"]
                    output_audio.setdefault(reply_id, bytearray()).extend(pcm)
                    if first_response == reply_id and "stopped" in times:
                        stale_bytes += len(raw)
                    if audioop.max(pcm, 2) > 256:
                        if first_response is None:
                            first_response = reply_id
                            times["first_audio"] = received
                        elif reply_id != first_response and "interrupt_start" in times:
                            times.setdefault("followup_audio", received)
                            followup_response = followup_response or reply_id
                elif kind in {"response.done", "output_audio_buffer.cleared"}:
                    status = (event.get("response") or {}).get("status")
                    entry["status"] = status
                    entry["status_details"] = (event.get("response") or {}).get("status_details")
                    if kind == "response.done":
                        terminal.add(reply_id)
                    if first_response and reply_id == first_response and "interrupt_start" in times:
                        if status in {"cancelled", "canceled"} or kind == "output_audio_buffer.cleared":
                            times.setdefault("stopped", received)
                        if status == "completed":
                            times.setdefault("natural_end_after_interrupt", received)
                elif kind in {"response.output_text.delta", "response.text.delta",
                              "response.output_audio_transcript.delta", "response.audio_transcript.delta"}:
                    entry["delta"] = event.get("delta")
                elif kind == "overlap.decision":
                    entry["action"] = event.get("action")
                    entry["reason"] = event.get("reason")
                elif kind == "error":
                    faults.append(event.get("error") or event)
                events.append(entry)

        receiver = asyncio.create_task(receive())
        next_frame = perf_counter()
        prompt_offset = interrupt_offset = 0
        try:
            for _ in range(round(38 / CHUNK_SECONDS)):
                await asyncio.sleep(max(0, next_frame - perf_counter()))
                sent = now()
                if prompt_offset < len(wire_prompt):
                    payload = wire_prompt[prompt_offset:prompt_offset+chunk_bytes]
                    prompt_offset += chunk_bytes
                    if prompt_offset >= len(wire_prompt):
                        times["prompt_end_sent"] = sent
                elif (
                    interrupt_offset < len(wire_interrupt) and first_response is not None
                    and sent >= times["first_audio"] + 200
                ):
                    if "interrupt_start" not in times:
                        times["interrupt_start"] = sent
                        times["interrupt_already_done"] = first_response in terminal
                        if policy == "client_cancel" and first_response not in terminal:
                            times["cancel_sent"] = now()
                            await send({"type": "response.cancel", "response_id": first_response})
                    payload = wire_interrupt[interrupt_offset:interrupt_offset+chunk_bytes]
                    interrupt_offset += chunk_bytes
                    if interrupt_offset >= len(wire_interrupt):
                        times["interrupt_end_sent"] = sent
                else:
                    payload = silence
                await send({"type": "input_audio_buffer.append", "format": mode, "sample_rate_hz": input_rate,
                            "audio": base64.b64encode(payload).decode("ascii")})
                if first_response is not None and "interrupt_start" not in times:
                    # Synthetic speaker clock. ACK only bytes the clock would already have played.
                    played = min(int(sent - times["first_audio"]), len(output_audio[first_response]) * 500 // output_rate)
                    if played >= last_acked_ms + 100:
                        last_acked_ms = played
                        await send({"type": "playback.ack", "response_id": first_response,
                                    "item_id": f"item_{first_response}", "played_ms": played, "committed_ms": played})
                if followup_response is not None and followup_response in terminal:
                    break
                if "interrupt_end_sent" in times and sent > times["interrupt_end_sent"] + 15500:
                    break
                if faults or receiver.done():
                    break
                next_frame += CHUNK_SECONDS
        finally:
            await send({"type": "session.close"})
            try:
                await asyncio.wait_for(receiver, timeout=2)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass

    def elapsed(start, end):
        return round(times[end] - times[start], 2) if start in times and end in times else None

    result = {"fixture": fixture, "mode": mode, "policy": policy,
              "reply_ms": elapsed("prompt_end_sent", "first_audio"),
              "interrupt_ms": elapsed("interrupt_start", "stopped"),
              "cancel_ack_ms": elapsed("cancel_sent", "stopped"),
              "natural_end_after_interrupt_ms": elapsed("interrupt_start", "natural_end_after_interrupt"),
              "recovery_ms": elapsed("interrupt_end_sent", "followup_audio"),
              "followup_completed": followup_response is not None and followup_response in terminal,
              "interrupt_already_done": times.get("interrupt_already_done"),
              "old_wire_bytes_after_stop": stale_bytes, "faults": faults,
              "timestamps_ms": {key: round(value, 2) for key, value in times.items()}}
    # Use the first two distinct response IDs to preserve the before/after audio.
    prefix = output / f"{fixture:02d}-{mode}"
    for index, pcm in enumerate(output_audio.values()):
        if index < 2:
            write_pcm(prefix.with_suffix(f".reply{index+1}.wav"), pcm, output_rate)
    prefix.with_suffix(".events.json").write_text(json.dumps(events, ensure_ascii=False, indent=1))
    return result


async def run(args):
    args.output.mkdir(parents=True, exist_ok=True)
    for number in args.cases:
        prompt = read_pcm(args.fixtures / f"{number:02d}-prompt.wav")
        interruption = read_pcm(args.fixtures / f"{number:02d}-interrupt.wav")
        offset = (number - 1) % len(MODES)
        for mode in MODES[offset:] + MODES[:offset]:
            try:
                row = await run_trial(args.url, number, mode, prompt, interruption, args.output, args.policy)
            except Exception as error:
                row = {"fixture": number, "mode": mode, "policy": args.policy, "faults": [str(error)]}
            print(json.dumps(row, ensure_ascii=False), flush=True)
            with (args.output / "trials.jsonl").open("a") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            if "capacity_exhausted" in str(row.get("faults")):
                raise RuntimeError("A2 has another live session. Wait for the slot without evicting it.")
            await asyncio.sleep(1.5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=URL)
    parser.add_argument("--fixtures", type=Path, default=Path("fixtures"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cases", type=int, nargs="+", default=list(range(1, 6)))
    parser.add_argument("--policy", choices=("default", "client_cancel", "barge_in_on_speech"), default="default")
    asyncio.run(run(parser.parse_args()))
