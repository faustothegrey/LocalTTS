"""Offline speech tools. Network access is confined to the setup script."""
import argparse
import os
import math
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import threading
import wave
from datetime import datetime

ROOT = Path(__file__).resolve().parent
VOICES = {"en": "en_US-lessac-medium", "it": "it_IT-paola-medium"}


def run(args, **kwargs):
    return subprocess.run([str(a) for a in args], check=True, **kwargs)


def tts(args):
    text = args.text if args.text is not None else sys.stdin.read()
    if not text.strip():
        raise ValueError("Supply text as an argument or on stdin.")
    output = Path(args.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if args.engine == "macos":
        with tempfile.TemporaryDirectory() as tmp:
            audio = Path(tmp) / "speech.aiff"
            run(["say", "-v", args.voice or {"en": "Samantha", "it": "Alice"}[args.language],
                 "-o", audio], input=text, text=True)
            run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", audio, output])
    else:
        if output.suffix.lower() != ".wav":
            raise ValueError("Piper output must have a .wav extension.")
        model = ROOT / "models" / "piper" / ((args.voice or VOICES[args.language]) + ".onnx")
        if not model.is_file() or not Path(str(model) + ".json").is_file():
            raise ValueError(f"Voice not installed: {model}. Run ./setup.sh first.")
        from piper import PiperVoice
        import wave
        voice = PiperVoice.load(str(model), use_cuda=False)
        with wave.open(str(output), "wb") as wav:
            voice.synthesize_wav(text, wav)
    print(output)
    if args.play:
        run(["afplay", output])


def stt(args):
    source = Path(args.audio).resolve()
    if not source.is_file():
        raise ValueError(f"Audio file not found: {source}")
    binary = ROOT / "vendor/whisper.cpp/build/bin/whisper-cli"
    model = ROOT / "vendor/whisper.cpp/models" / f"ggml-{args.model}.bin"
    if not binary.is_file():
        raise ValueError("Whisper is not installed. Run ./setup.sh first.")
    if not model.is_file():
        raise ValueError(f"Whisper model not installed: {args.model}. "
                         f"Run: sh vendor/whisper.cpp/models/download-ggml-model.sh {args.model}")
    with tempfile.TemporaryDirectory() as tmp:
        audio = Path(tmp) / "audio.wav"
        prefix = Path(tmp) / "transcript"
        run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-protocol_whitelist", "file", "-i", source,
             "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", audio])
        run([binary, "-m", model, "-f", audio, "-l", args.language,
             "-t", min(os.cpu_count() or 4, 4), "-ng", "-nt", "-otxt", "-of", prefix],
            stdout=subprocess.DEVNULL)
        result = prefix.with_suffix(".txt").read_text().strip()
    if args.output:
        output = Path(args.output).resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(result + "\n")
    print(result)


def live(args):
    from live_vad import live as run_live
    run_live(args)


def record(args):
    """Capture a selected macOS microphone, then play the saved WAV."""
    import sounddevice as sd
    microphones = [d for d in sd.query_devices() if d["max_input_channels"] > 0]
    if args.list_devices:
        for device in microphones:
            print(f"{device['index']}: {device['name']} ({device['default_samplerate']:g} Hz)")
        if not microphones:
            raise ValueError("No microphones found. Check the connection and microphone permission.")
        return
    matches = [d for d in microphones if args.device == str(d["index"])
               or args.device.casefold() in d["name"].casefold()]
    if len(matches) != 1:
        raise ValueError("Select one microphone using --device NAME or INDEX; use --list-devices to list them.")
    if not math.isfinite(args.seconds) or args.seconds <= 0 or args.countdown < 0:
        raise ValueError("Duration must be positive and finite; countdown must be nonnegative.")
    output = Path(args.output or f"output/recording-{datetime.now():%Y%m%d-%H%M%S-%f}.wav").resolve()
    if output.suffix.lower() != ".wav":
        raise ValueError("Recording output must have a .wav extension.")
    if output.exists():
        raise ValueError(f"Output already exists: {output}. Choose a new path.")
    output.parent.mkdir(parents=True, exist_ok=True)
    device = matches[0]
    rate = int(device["default_samplerate"])
    target_frames = round(args.seconds * rate)
    if target_frames < 1:
        raise ValueError("Duration must include at least one audio sample.")
    chunks = []
    captured = 0
    recording = threading.Event()
    finished = threading.Event()
    problems = []

    def capture(data, frames, timing, status):
        nonlocal captured
        # Consume and discard countdown audio while keeping the device open.
        if not recording.is_set() or captured >= target_frames:
            return
        if status:
            problems.append(str(status))
        count = min(frames, target_frames - captured)
        chunks.append(bytes(data)[:count * 2])
        captured += count
        if captured >= target_frames:
            finished.set()

    print(f"Microphone: {device['name']} at {rate} Hz\n"
          f"Recording {args.seconds:g} seconds to {output}", flush=True)
    try:
        with sd.RawInputStream(device=device["index"], samplerate=rate,
                               channels=1, dtype="int16", latency="high", callback=capture):
            for number in range(args.countdown, 0, -1):
                start = time.monotonic()
                print(number, flush=True)
                run(["say", str(number)])
                time.sleep(max(0, 1 - (time.monotonic() - start)))
            print("RECORDING — speak now!", flush=True)
            start = time.monotonic()
            recording.set()
            if not finished.wait(args.seconds + 5):
                raise ValueError("Microphone stopped supplying audio; recording was not saved.")
            elapsed = time.monotonic() - start
    except sd.PortAudioError as exc:
        raise ValueError(f"Microphone capture failed: {exc}") from exc
    # Refuse to disguise a clock mismatch by relabeling samples or timestamps.
    if abs(elapsed - args.seconds) > max(0.5, args.seconds * 0.05):
        raise ValueError(f"Audio clock mismatch: {args.seconds:g}s of samples arrived in {elapsed:.2f}s.")
    with output.open("xb") as destination:
        with wave.open(destination, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(rate)
            wav.writeframes(b"".join(chunks))
    print(f"Saved: {output}\nCapture time: {elapsed:.2f}s", flush=True)
    if problems:
        print("Warning: audio capture reported: " + "; ".join(sorted(set(problems))), file=sys.stderr)
    if not args.no_play:
        print("Playing recording…", flush=True)
        run(["afplay", output])
    print(f'Transcribe later: ./localtts stt "{output}"', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    speak = commands.add_parser("tts", help="Generate speech without network access")
    speak.add_argument("text", nargs="?", help="Text to speak; defaults to stdin")
    speak.add_argument("-l", "--language", choices=VOICES, default="en")
    speak.add_argument("--engine", choices=["piper", "macos"], default="piper")
    speak.add_argument("--voice", help="Installed Piper voice ID or macOS voice name")
    speak.add_argument("-o", "--output", default="output/speech.wav")
    speak.add_argument("--play", action="store_true")
    speak.set_defaults(func=tts)
    listen = commands.add_parser("stt", help="Transcribe an audio file locally")
    listen.add_argument("audio")
    listen.add_argument("-l", "--language", choices=["auto", "en", "it"], default="auto")
    listen.add_argument("--model", choices=["base", "small", "medium"], default="base",
                        help="Multilingual Whisper model (default: base)")
    listen.add_argument("-o", "--output")
    listen.set_defaults(func=stt)
    stream = commands.add_parser("live", help="Transcribe microphone audio locally with Whisper small")
    stream.add_argument("-l", "--language", choices=["auto", "en", "it"], default="it")
    stream.add_argument("--device", default="MacBook Pro Microphone",
                        help="Microphone name, PortAudio index, or 'default' for the system input")
    stream.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    stream.add_argument("--turn", action="store_true",
                        help="Listen for one reply with acoustic cues")
    stream.add_argument("--record-turn", type=Path, metavar="WAV",
                        help="Save the microphone audio for --turn to a new WAV")
    stream.add_argument("--countdown", type=int, choices=range(0, 11), default=0,
                        help="Count aloud before listening (0–10)")
    stream.set_defaults(func=live)
    capture = commands.add_parser("record", help="Count down, record a microphone, and play it back")
    capture.add_argument("--device", default="JBL Tune 520BT", help="Microphone name (substring) or index")
    capture.add_argument("--list-devices", action="store_true")
    capture.add_argument("--seconds", type=float, default=20)
    capture.add_argument("--countdown", type=int, default=10, help="Spoken countdown length (default: 10)")
    capture.add_argument("--no-play", action="store_true", help="Save without automatic playback")
    capture.add_argument("-o", "--output", help="New WAV path; defaults to a timestamped file in output/")
    capture.set_defaults(func=record)
    check = commands.add_parser("doctor", help="Check installed components")
    check.set_defaults(func=doctor)
    args = parser.parse_args()
    if args.command == "live" and args.record_turn is not None and not args.turn:
        stream.error("--record-turn requires --turn")
    try:
        args.func(args)
    except KeyboardInterrupt:
        parser.exit(130, "\nStopped.\n")
    except (ValueError, OSError, subprocess.CalledProcessError, ImportError) as exc:
        parser.exit(1, f"Error: {exc}\n")


def doctor(args):
    try:
        from piper import PiperVoice
        piper_ready = True
    except (ImportError, OSError):
        piper_ready = False
    checks = {"ffmpeg": bool(shutil.which("ffmpeg")),
              "Piper runtime": piper_ready,
              "whisper-cli": (ROOT / "vendor/whisper.cpp/build/bin/whisper-cli").is_file(),
              "Whisper multilingual base": (ROOT / "vendor/whisper.cpp/models/ggml-base.bin").is_file()}
    for voice in VOICES.values():
        path = ROOT / "models/piper" / (voice + ".onnx")
        checks[voice] = path.is_file() and Path(str(path) + ".json").is_file()
    for name, ready in checks.items():
        print(f"{'OK' if ready else 'MISSING'}  {name}")
    if not all(checks.values()):
        raise ValueError("Some components are missing; run ./setup.sh.")


if __name__ == "__main__":
    main()
