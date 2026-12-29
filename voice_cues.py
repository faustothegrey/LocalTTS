"""Acoustic cues for one voice conversation turn."""

from array import array
from contextlib import contextmanager
import math
from pathlib import Path
import subprocess
import tempfile
import wave

RATE = 44100


def beep(frequency, duration):
    for frame in range(round(duration * RATE)):
        elapsed = frame / RATE
        envelope = min(1.0, elapsed / 0.012, (duration - elapsed) / 0.028)
        yield round(5200 * envelope * math.sin(math.tau * frequency * (elapsed + 1 / RATE)))


def soft_note():
    duration, attack = 0.32, 0.055
    for frame in range(round(duration * RATE)):
        elapsed = frame / RATE
        if elapsed < attack:
            envelope = (1 - math.cos(math.pi * elapsed / attack)) / 2
        else:
            envelope = (1 + math.cos(math.pi * (elapsed - attack) / (duration - attack))) / 2
        yield round(3600 * envelope * math.sin(math.tau * 610 * elapsed))


@contextmanager
def playing_cue(phase):
    if phase == "listening":
        samples = array("h", beep(880, 0.12))
    elif phase == "transcribing":
        samples = array("h", soft_note())
    elif phase == "processing":
        samples = array("h", beep(450, 0.09))
        samples.extend([0] * round(RATE * 0.10))
        samples.extend(beep(450, 0.09))
    else:
        raise ValueError(f"Unknown voice cue: {phase}")

    with tempfile.TemporaryDirectory(prefix="localtts-cue-") as directory:
        path = Path(directory) / "cue.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            audio.writeframes(samples.tobytes())
        with subprocess.Popen(["/usr/bin/afplay", str(path)]) as player:
            try:
                yield
            finally:
                if player.wait() != 0:
                    raise ValueError(f"Could not play the {phase} cue.")
