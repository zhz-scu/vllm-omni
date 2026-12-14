import asyncio
import json
from pathlib import Path
import sys
import types

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

root = Path(sys.argv[1])
sys.path.insert(0, str(root))
for name in ("vllm_omni", "vllm_omni.engine"):
    package = types.ModuleType(name)
    package.__path__ = [str(root.joinpath(*name.split(".")))]
    sys.modules[name] = package

from vllm_omni.engine.duplex.events import AudioDelta
from vllm_omni.engine.duplex.realtime_events import RealtimeProjectionState, project_internal_event


async def proxy(client):
    state = RealtimeProjectionState(session_id="a2-replay")
    target_output = None
    pending_done = {}
    async with connect(f"ws://127.0.0.1:18100{client.request.path}", proxy=None, open_timeout=10) as backend:
        async def upstream():
            nonlocal target_output
            async for raw in client:
                event = json.loads(raw)
                if event.get("type") == "session.update":
                    session = event["session"]
                    target_output = session["audio"]["output"]
                    assert target_output["format"]["type"] in {"audio/g711_alaw", "audio/g711_ulaw"}
                    assert target_output["format"]["rate"] == 8000
                    state.apply_session_defaults(session)
                    session["audio"]["output"] = {"format": {"type": "audio/pcm", "rate": 24000}}
                await backend.send(json.dumps(event))

        async def downstream():
            async for raw in backend:
                event = json.loads(raw)
                kind = event["type"]
                response = event.get("response", {})
                response_id = event.get("response_id") or response.get("id")
                if kind == "session.updated" and target_output is not None:
                    event["session"]["audio"]["output"] = target_output
                elif kind == "response.created":
                    project_internal_event(state, {"type": kind, "response_id": response_id})
                elif kind == "response.output_audio.delta":
                    assert event.get("format") == "pcm16" and event.get("sample_rate_hz") == 24000, event.get("format")
                    projected = project_internal_event(state, {
                        "type": kind, "response_id": response_id,
                        "audio": event["delta"], "format": event["format"], "sample_rate_hz": event["sample_rate_hz"],
                    })
                    for output in projected:
                        if isinstance(output, AudioDelta):
                            await client.send(json.dumps({**event, **output.to_realtime()}))
                    continue
                elif kind == "response.output_audio.done":
                    pending_done[response_id] = event
                    continue
                elif kind == "response.done":
                    status = response["status"]
                    reason = (response.get("status_details") or {}).get("reason")
                    terminal_type = "audio.cancelled" if status in {"cancelled", "canceled"} else "response.done"
                    projected = project_internal_event(state, {
                        "type": terminal_type, "response_id": response_id, "status": status, "reason": reason,
                    })
                    for output in projected:
                        if isinstance(output, AudioDelta):
                            await client.send(json.dumps(output.to_realtime()))
                    if response_id in pending_done:
                        await client.send(json.dumps(pending_done.pop(response_id)))
                await client.send(json.dumps(event))

        tasks = {asyncio.create_task(upstream()), asyncio.create_task(downstream())}
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            task.result()


async def main():
    async with serve(proxy, "127.0.0.1", 18101):
        print("Candidate G.711 projection relay listening on loopback port 18101", flush=True)
        await asyncio.Future()


asyncio.run(main())
