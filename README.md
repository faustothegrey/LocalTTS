# Local speech on this Mac

CPU-based TTS with Piper and speech-to-text with whisper.cpp. The initial
configuration targets this Intel MacBook Pro (4 cores, 16 GB RAM), with English
and Italian voices and the multilingual Whisper `base` model.

## Setup

```sh
./setup.sh
./localtts doctor
```

Requires Python 3.10+, CMake, Git, and FFmpeg. Setup downloads packages, sources,
and models; allow roughly 1 GB for the environment and build. After setup, the
CLI loads only local models. No cloud APIs, accounts, or API keys are used.

## Speak

```sh
./localtts tts 'Hello, this speech is generated locally.' --play
./localtts tts -l it 'Ciao, questa voce funziona sul mio computer.' -o output/italian.wav --play
echo 'Text from another program' | ./localtts tts -o output/message.wav
```

Piper writes WAV files. `--play` plays the result using macOS `afplay`. Without
that flag, generation is silent. Outputs default to `output/speech.wav` and
are overwritten when the same output path is reused.

Installed macOS voices are also supported:

```sh
./localtts tts --engine macos 'Hello from Samantha.' --play
./localtts tts --engine macos -l it 'Ciao da Alice.' --play
say -v '?'
```

## Transcribe

```sh
./localtts stt recording.m4a
./localtts stt recording.wav -l en -o output/transcript.txt
./localtts stt output/italian.wav -l it
./localtts stt recording.wav -l it --model small -o output/transcript-small.txt
```

FFmpeg converts input to mono 16 kHz PCM in a temporary directory; whisper.cpp
transcribes it on the CPU with four threads. Language detection defaults to
`auto`; set `-l en` or `-l it` for short clips. Transcripts go to stdout and
optionally a UTF-8 file. Diagnostic logs go to stderr. Temporary converted
audio is removed after processing. Source audio is retained.

Use `--model base` (the default) for speed, `--model small` for comparison with
a larger multilingual model, or `--model medium` for an on-demand accuracy
test. Models must be installed explicitly; transcription never downloads them:

```sh
sh vendor/whisper.cpp/models/download-ggml-model.sh small
# Optional, approximately 1.5 GB:
sh vendor/whisper.cpp/models/download-ggml-model.sh medium
```

Use the multilingual model names above for Italian, rather than `.en` models.

## Record your microphone

```sh
./localtts record
./localtts record --list-devices
./localtts record --device 'JBL Tune 520BT' --seconds 20
```

The recording command selects the JBL headphones microphone by default, speaks
a countdown from 10 to 1, records 20 seconds, and plays the saved file with
`afplay`. Speak when `RECORDING` appears. Allow microphone access for the app
running the command if macOS asks. Recordings are mono PCM WAV files at the
microphone's native rate (16 kHz for this JBL, 48 kHz for the Mac microphone) in
`output/` with unique timestamps. Use `-o PATH.wav` to choose a new filename;
existing files are never overwritten. Press Ctrl-C to cancel.

Capture uses sounddevice/PortAudio with an explicit sample rate and opens the
microphone before the countdown to let Bluetooth settle. Countdown audio is
discarded. The command checks elapsed capture time against sample duration and
reports capture errors rather than changing timestamps to hide timing problems.
Use `--countdown 0 --no-play` for a short diagnostic capture. For comparison:

```sh
./localtts record --device 'MacBook Pro Microphone'
```

Run `./localtts stt output/recording-TIMESTAMP.wav` afterward to transcribe it.
Recording does not transcribe automatically. No microphone permission is needed for file transcription.
Base is a modest CPU-friendly starting point: noisy speech and difficult
accents may require a larger Whisper model. Measure on your own recordings
before relying on transcription accuracy.

## Live transcription

```sh
./localtts live
./localtts live -l en
```

Speak after `[Start speaking]`; press Ctrl-C to stop. Silero VAD detects
speech locally and sends speech segments to multilingual Whisper `small`.
Whisper remains loaded during the session. Text appears after approximately
2.5 seconds of silence plus transcription time; long speech is split after
about 12 seconds. The reported latency is approximate and measured from the
last frame the VAD considered speech, or from the split for long segments.
The MacBook microphone is
selected by name. Use `./localtts record --list-devices` and `--device NAME`
or `--device INDEX` to choose another microphone. Allow microphone access for
the app running the command if macOS asks. Audio and transcript files used
for processing are temporary. VAD can miss quiet speech or mistake noise for
speech, and Whisper can still make mistakes or invent words.

Install the models explicitly after running `./setup.sh`:

```sh
sh vendor/whisper.cpp/models/download-ggml-model.sh small
sh vendor/whisper.cpp/models/download-vad-model.sh silero-v5.1.2
```

Silero VAD is distributed under the MIT license. The live command uses the
existing sounddevice, NumPy and whisper.cpp libraries, including whisper-server;
no SDL2 or Ollama is required. The server uses a private local Unix socket and
is stopped at the end of the session. Transcription runs locally without
network access.

### Listen for one voice reply with cues

Run LocalTTS from a foreground process with macOS microphone permission. If capture yields only silence for 2 seconds, as it does when macOS denies access, `live` exits with an error.

```sh
./localtts live --device default --language it --turn
```

A short high beep means the microphone is ready. After a detected pause, LocalTTS closes the microphone and plays a soft note as transcription starts. Two lower beeps mark the handoff of the transcript to the caller. A turn ends after the pause or a 30-second speech segment. Run the command again for another reply. Add `--json` to receive the `ready`, `transcribing`, and `transcript` events. If no text is recognized, the final event is `no_transcript`. Add `--record-turn /absolute/path/to/new.wav` to opt in to WAV capture for that turn. With `--json`, capture also emits timestamped events and the sample range passed to Whisper.

## MCP service

With LocalTTS set up and Node.js 20.3+ installed, run the following from the
project directory to start the service now and at macOS login.

```sh
npm ci
npm run install:agent
```

Register it with the local MCP registry. These commands assume that
`mcp_registry` is next to `LocalTTS`.

```sh
npm --prefix ../mcp_registry run registry -- add "$PWD/mcp/registry.json"
npm --prefix ../mcp_registry run registry -- doctor localtts
```

The registry at `http://127.0.0.1:9999/mcp` can discover `localtts` with
`get_service`. Configure your MCP client to connect directly to
`http://127.0.0.1:3340/mcp` using Streamable HTTP. Set the client's
`Authorization` header to `Bearer <token>`, using the contents of
`~/Library/Application Support/LocalTTS/mcp-token` from its secret configuration.

- `synthesize_speech` accepts `text`, optional `language` (`en` or `it`),
  `engine` (`piper` or `macos`), and `play` (default `false`). It returns the
  absolute path of a new WAV under `output/mcp/`. The file stays on this Mac.
- `transcribe_audio` accepts an absolute local file `path`, optional `language`
  (`auto`, `en`, or `it`), and `model` (`base`, `small`, or `medium`). It
  returns the transcript. Install the larger models separately before use.

### Speak and listen from another local service

1. Call `synthesize_speech` with `{"text":"Hello","play":true}` to speak
   through the Mac’s current audio output.
2. Call `start_listening` with `{}` for automatic language detection or pass
   `{"language":"en"}` or `{"language":"it"}`. Save the returned `sessionId`.
   LocalTTS uses the macOS default audio input selected when the session
   starts. The live listener uses the Whisper small and Silero models
   documented above.

   **Microphone access:** macOS denies the microphone to the LaunchAgent
   installed by `npm run install:agent`. That service runs under `node`,
   which lacks the microphone entitlement, so macOS never shows a
   permission prompt. In that case the session moves to `failed` within a
   few seconds, and `error` explains that the microphone delivered only
   silence. To use the listening tools, run the service from a terminal that
   has microphone permission (`npm start`) instead of as a LaunchAgent.
3. Keep a `read_transcripts` call open with
   `{"sessionId":"<id>","after":0,"waitSeconds":20}`. It returns as soon as a
   transcript is ready, normally after roughly 2.5 seconds of silence plus
   transcription time. Pass back the returned `cursor` as `after` on each
   subsequent call. An empty `transcripts` array during `starting` or
   `listening` means the wait expired. The `missed` count reports whether
   unread results fell out of the 100-transcript in-memory buffer.
4. Call `stop_listening` with `{"sessionId":"<id>"}` when done. A subsequent
   `read_transcripts` call reports the final `stopped` or `failed` state. Stop
   and start a new session when you switch the system input. Sessions and
   transcript cursors expire when the service restarts or a new session starts.

MCP logs appear in `~/Library/Application Support/LocalTTS/`.

## Components and licensing

- [Piper](https://github.com/OHF-Voice/piper1-gpl): pinned to 1.8.0, GPL-3.0.
- [whisper.cpp](https://github.com/ggml-org/whisper.cpp): MIT, pinned source
  revision in `setup.sh`, CPU execution with Apple's Accelerate framework.
- [Piper voices](https://huggingface.co/rhasspy/piper-voices): each voice has
  its own model card and licensing terms; review these before redistribution.
- [Whisper models](https://huggingface.co/ggerganov/whisper.cpp).

The `models/`, `vendor/`, `.venv/`, and `output/` directories are ignored by
Git. Re-run setup only when installation or downloads are required; normal
TTS/STT commands do not run setup or download anything.

## Verified on this machine

Both Piper voices and Whisper transcription ran successfully inside macOS
`sandbox-exec` with `(deny network*)`. English round-trip transcription matched
the input sentence exactly. Italian transcription recovered most of the
sentence but rendered the final English loanword `computer` as `compiute`.
Whisper processing took about 1.8–1.9 seconds for those short samples while
both transcription jobs were running. These are smoke checks, not accuracy
benchmarks. Generated samples are in `output/english.wav` and
`output/italian.wav`, alongside their `.txt` transcripts.

A subsequent 20-second Italian microphone recording took 2.52 seconds with
multilingual `base` and 5.37 seconds with multilingual `small`, including CLI
startup, conversion, model loading, and transcription. Small recovered clearer
phrasing but still made errors. These are single runs without a verified
reference transcript. Raw outputs, logs, and timing details are saved in
`output/model-comparison/`, with notes in `comparison.md`.

`requirements.lock.txt` records the installed Python package versions used by
setup; `requirements.txt` identifies the direct dependency.
