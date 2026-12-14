"""Generate Mandarin fixtures with eSpeak NG 1.50 and FFmpeg."""
import json
from pathlib import Path
import subprocess
import tempfile

fixtures = Path("fixtures")
pairs = json.loads((fixtures / "prompts.json").read_text())
with tempfile.TemporaryDirectory() as temp:
    raw = Path(temp) / "speech.wav"
    for number, pair in enumerate(pairs, 1):
        for kind, words in zip(("prompt", "interrupt"), pair, strict=True):
            subprocess.run(["espeak-ng", "-v", "cmn", "-s", "180", "-w", str(raw), words], check=True)
            subprocess.run([
                "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(raw),
                "-af", "silenceremove=start_periods=1:start_threshold=-45dB,areverse,"
                "silenceremove=start_periods=1:start_threshold=-45dB,areverse",
                "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                str(fixtures / f"{number:02d}-{kind}.wav"),
            ], check=True)
