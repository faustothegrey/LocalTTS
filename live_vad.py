"""Local microphone transcription with Silero VAD and whisper.cpp."""
import audioop
from collections import deque
from contextlib import ExitStack
import ctypes
from datetime import datetime, timezone
import http.client
import io
import json
import os
import socket
import time
from pathlib import Path
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import wave

import numpy as np
import sounddevice as sd

from voice_cues import playing_cue

ROOT = Path(__file__).resolve().parent
RATE = 16000
FRAME = 512
PAUSE_FRAMES = 78  # 78 frames of 32 ms: about 2.5 s of silence ends a phrase or a turn
CONTINUOUS_LIMIT = 375
TURN_LIMIT = 30 * RATE // FRAME
SIGNAL_TIMEOUT = 2.0
NO_SIGNAL = ("The microphone delivered only digital silence. macOS has probably denied microphone access "
             "to this process, which happens when LocalTTS runs as a background service (LaunchAgent). "
             "Run it from a terminal that has microphone permission, or check that the input is not muted.")


def wait_for_signal(incoming, stop):
    """Fail fast when capture yields only zero samples, as it does when macOS denies microphone access."""
    deadline = time.monotonic() + SIGNAL_TIMEOUT
    while not stop.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            data = incoming.get(timeout=remaining)
        except queue.Empty:
            break
        if any(data):
            return
    if not stop.is_set():
        raise ValueError(NO_SIGNAL)


def set_pcm_format(out):
    out.setnchannels(1)
    out.setsampwidth(2)
    out.setframerate(RATE)


class VadParams(ctypes.Structure):
    _fields_ = [("n_threads", ctypes.c_int), ("use_gpu", ctypes.c_bool),
                ("gpu_device", ctypes.c_int)]


class Silero:
    def __init__(self, model):
        self.lib = ctypes.CDLL(str(ROOT / "vendor/whisper.cpp/build/bin/libwhisper.dylib"))
        # The native library logs every frame by default.
        self.callback = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p)(
            lambda level, message, data: None)
        self.lib.whisper_log_set(self.callback, None)
        self.lib.whisper_vad_default_context_params.restype = VadParams
        self.lib.whisper_vad_init_from_file_with_params.argtypes = [ctypes.c_char_p, VadParams]
        self.lib.whisper_vad_init_from_file_with_params.restype = ctypes.c_void_p
        self.lib.whisper_vad_detect_speech_no_reset.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_float), ctypes.c_int]
        self.lib.whisper_vad_detect_speech_no_reset.restype = ctypes.c_bool
        self.lib.whisper_vad_probs.argtypes = [ctypes.c_void_p]
        self.lib.whisper_vad_probs.restype = ctypes.POINTER(ctypes.c_float)
        self.lib.whisper_vad_free.argtypes = [ctypes.c_void_p]
        params = self.lib.whisper_vad_default_context_params()
        params.n_threads, params.use_gpu = 1, False
        self.ctx = self.lib.whisper_vad_init_from_file_with_params(str(model).encode(), params)
        if not self.ctx:
            raise ValueError(f"Unable to load VAD model: {model}")

    def probability(self, pcm):
        samples = np.frombuffer(pcm, dtype='<i2').astype(np.float32) / 32768.0
        if not self.lib.whisper_vad_detect_speech_no_reset(
                self.ctx, samples.ctypes.data_as(ctypes.POINTER(ctypes.c_float)), len(samples)):
            raise ValueError("Silero VAD failed to process audio")
        return self.lib.whisper_vad_probs(self.ctx)[0]

    def close(self):
        self.lib.whisper_vad_free(self.ctx)


class LocalWhisper:
    """One private local server, keeping Whisper loaded for the session."""
    def __init__(self, binary, model, language, *, isolate):
        self.temp = tempfile.TemporaryDirectory(prefix="localtts-")
        self.sock = str(Path(self.temp.name) / "whisper.sock")
        self.log = open(Path(self.temp.name) / "server.log", "w+")
        self.process = None
        try:
            self.process = subprocess.Popen([str(binary), "-m", str(model), "-l", language,
                                             "-t", "4", "-ng", "--host", self.sock],
                                            stdout=self.log, stderr=self.log, start_new_session=isolate)
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                if self.process.poll() is not None:
                    self.log.flush()
                    self.log.seek(0)
                    raise ValueError("Whisper server failed: " + self.log.read()[-1000:])
                try:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                        sock.connect(self.sock)
                    return
                except OSError:
                    time.sleep(0.1)
            raise ValueError("Whisper server did not become ready.")
        except BaseException:
            self.close()
            raise

    def transcribe(self, pcm):
        wav = io.BytesIO()
        with wave.open(wav, 'wb') as out:
            set_pcm_format(out)
            out.writeframes(pcm)
        boundary = 'localtts-boundary'
        body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
                f'filename="speech.wav"\r\nContent-Type: audio/wav\r\n\r\n').encode()
        body += wav.getvalue() + f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="response_format"\r\n\r\ntext\r\n--{boundary}--\r\n'.encode()
        connection = http.client.HTTPConnection('localhost', timeout=120)
        connection.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.sock.settimeout(120)
        try:
            connection.sock.connect(self.sock)
            connection.request('POST', '/inference', body=body,
                               headers={'Content-Type': f'multipart/form-data; boundary={boundary}'})
            response = connection.getresponse()
            result = response.read().decode('utf-8')
            if response.status != 200:
                raise ValueError(f"Whisper server error {response.status}: {result}")
            return result.strip()
        finally:
            connection.close()

    def close(self):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.log.close()
        self.temp.cleanup()


def live(args):
    started = time.monotonic()
    recording = args.record_turn is not None

    def event(name, **details):
        if not args.json:
            return
        if recording:
            details = {
                "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "elapsedMs": round((time.monotonic() - started) * 1000),
                **details,
            }
        print(json.dumps({"event": name, **details}), flush=True)

    def recording_event(name, **details):
        if recording:
            event(name, **details)

    model = ROOT / "vendor/whisper.cpp/models/ggml-small.bin"
    vad_model = ROOT / "vendor/whisper.cpp/models/ggml-silero-v5.1.2.bin"
    binary = ROOT / "vendor/whisper.cpp/build/bin/whisper-server"
    for path in (model, vad_model, binary):
        if not path.is_file():
            raise ValueError(f"Missing {path}. See README.md for setup.")
    if args.device == 'default':
        try:
            device = sd.query_devices(kind='input')
        except (ValueError, sd.PortAudioError) as exc:
            raise ValueError(f"No usable default audio input: {exc}") from exc
    else:
        devices = [d for d in sd.query_devices() if d['max_input_channels'] and
                   (args.device == str(d['index']) or args.device.casefold() in d['name'].casefold())]
        if len(devices) != 1:
            raise ValueError("Select one microphone by name or PortAudio index; use ./localtts record --list-devices.")
        device = devices[0]
    rate = int(device['default_samplerate'])
    incoming = queue.Queue(maxsize=200)
    segments = queue.Queue(maxsize=10)
    overrun = threading.Event()
    stop = threading.Event()
    worker_errors = []
    if not args.json:
        print("Loading Whisper small…", flush=True)
    server = LocalWhisper(binary, model, args.language, isolate=not args.json)
    try:
        vad = Silero(vad_model)
    except Exception:
        server.close()
        raise

    def capture(data, frames, timing, status):
        if status:
            overrun.set()
        try:
            incoming.put_nowait(bytes(data))
        except queue.Full:
            overrun.set()

    def transcribe():
        while True:
            item = segments.get()
            if item is None:
                break
            chunk, detected_end = item
            started = time.monotonic()
            try:
                text = server.transcribe(chunk)
            except Exception as exc:
                worker_errors.append(exc)
                stop.set()
                break
            finished = time.monotonic()
            if text:
                if args.json:
                    print(json.dumps({"event": "transcript", "text": text}), flush=True)
                else:
                    print(text, flush=True)
                    print(f"[Latency from last detected voice: {finished - detected_end:.2f}s; "
                          f"Whisper: {finished - started:.2f}s]", flush=True)

    worker = None
    if not args.turn:
        worker = threading.Thread(target=transcribe, daemon=True)
        worker.start()
    turn_audio = None
    segment_limit = TURN_LIMIT if args.turn else CONTINUOUS_LIMIT
    pending = b''
    resampler = None
    before = deque(maxlen=10)  # 320 ms of context before speech
    utterance = []
    silent = 0
    previous_sigint = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT, lambda signum, frame: stop.set())
    recorded_frames = 0
    recording_file = None
    try:
        with ExitStack() as capture_resources:
            capture_resources.enter_context(sd.RawInputStream(
                device=device['index'], samplerate=rate, channels=1,
                dtype='int16', blocksize=0, callback=capture))
            wait_for_signal(incoming, stop)
            if args.countdown:
                for number in range(1, args.countdown + 1):
                    subprocess.run(['say', str(number)], check=True)
            if args.turn:
                with playing_cue("listening"):
                    recording_event("cue_started", cue="listening")
                recording_event("cue_finished", cue="listening")
            if args.countdown or args.turn:
                while not incoming.empty():
                    incoming.get_nowait()
                overrun.clear()
            if recording:
                descriptor = os.open(args.record_turn, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                raw = capture_resources.enter_context(os.fdopen(descriptor, 'wb'))
                recording_file = capture_resources.enter_context(wave.open(raw, 'wb'))
                set_pcm_format(recording_file)
            if args.json:
                event("ready", device=device['name'],
                      **({"model": "ggml-small", "vad": "silero-v5.1.2"} if recording else {}))
            else:
                print(f"Microphone: {device['name']} — Silero VAD + Whisper small loaded", flush=True)
                print('[Start speaking] Speak; text appears after a pause. Ctrl-C to stop.', flush=True)
            while not stop.is_set():
                try:
                    data = incoming.get(timeout=1)
                except queue.Empty:
                    continue
                if overrun.is_set():
                    raise ValueError('Microphone buffer overflow; audio was lost.')
                converted, resampler = audioop.ratecv(data, 2, 1, rate, RATE, resampler)
                pending += converted
                while len(pending) >= FRAME * 2 and not stop.is_set():
                    frame, pending = pending[:FRAME * 2], pending[FRAME * 2:]
                    if recording_file:
                        recording_file.writeframesraw(frame)
                        recorded_frames += FRAME
                    prob = vad.probability(frame)
                    if not utterance:
                        before.append(frame)
                        if prob >= 0.6:
                            recording_event("speech_started")
                            utterance = list(before)
                            before.clear()
                            silent = 0
                    else:
                        utterance.append(frame)
                        silent = silent + 1 if prob < 0.35 else 0
                        if silent >= PAUSE_FRAMES or len(utterance) >= segment_limit:
                            chunk = b''.join(utterance)
                            if args.turn:
                                reason = "pause" if silent >= PAUSE_FRAMES else "duration_limit"
                                recording_event("speech_ended", reason=reason)
                                turn_audio = chunk
                                stop.set()
                                break
                            try:
                                segments.put_nowait((chunk, time.monotonic() - silent * FRAME / RATE))
                            except queue.Full:
                                raise ValueError('Transcription cannot keep up; audio was lost.')
                            utterance = []
                            silent = 0
        if recording_file:
            segment_frames = len(turn_audio) // 2 if turn_audio is not None else 0
            event("audio_saved", sampleRate=RATE, frames=recorded_frames,
                  segmentStartFrame=recorded_frames - segment_frames if segment_frames else None,
                  segmentFrames=segment_frames)
        if turn_audio is not None:
            with playing_cue("transcribing"):
                recording_event("cue_started", cue="transcribing")
                event("transcribing")
                text = server.transcribe(turn_audio).strip()
                recording_event("transcription_finished")
            if text:
                with playing_cue("processing"):
                    recording_event("cue_started", cue="processing")
                    if args.json:
                        event("transcript", text=text)
                    else:
                        print(text, flush=True)
                recording_event("cue_finished", cue="processing")
            else:
                event("no_transcript")
    except sd.PortAudioError as exc:
        raise ValueError(f"Audio input failed: {exc}. Check the input device and macOS microphone permission.") from exc
    finally:
        vad.close()
        # Stop capture immediately; wait for queued speech to finish on normal interrupt.
        if worker and utterance and not args.json:
            try:
                segments.put_nowait((b''.join(utterance), time.monotonic() - silent * FRAME / RATE))
            except queue.Full:
                print('Warning: final speech segment was lost.', file=sys.stderr)
        while worker and worker.is_alive():
            try:
                segments.put(None, timeout=0.1)
                worker.join()
                break
            except queue.Full:
                continue
        server.close()
        signal.signal(signal.SIGINT, previous_sigint)
    if worker_errors:
        raise ValueError(f"Whisper error: {worker_errors[0]}")
