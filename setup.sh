#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
for tool in python3 git cmake ffmpeg; do
  command -v "$tool" >/dev/null || { echo "Missing $tool. Install it before setup." >&2; exit 1; }
done
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock.txt
mkdir -p vendor models/piper output
WHISPER_COMMIT=f92e1e4d1056700c39d4e86c1140f0a088fe1ab6
if [ ! -d vendor/whisper.cpp/.git ]; then
  git init vendor/whisper.cpp
  git -C vendor/whisper.cpp remote add origin https://github.com/ggml-org/whisper.cpp.git
  git -C vendor/whisper.cpp fetch --depth 1 origin "$WHISPER_COMMIT"
  git -C vendor/whisper.cpp checkout --detach "$WHISPER_COMMIT"
fi
if [ "$(git -C vendor/whisper.cpp rev-parse HEAD)" != "$WHISPER_COMMIT" ]; then
  echo 'Unexpected whisper.cpp revision; preserve your checkout and resolve it before setup.' >&2
  exit 1
fi
cmake -S vendor/whisper.cpp -B vendor/whisper.cpp/build \
  -DCMAKE_BUILD_TYPE=Release -DGGML_METAL=OFF -DWHISPER_BUILD_TESTS=OFF
cmake --build vendor/whisper.cpp/build --config Release --target whisper-cli whisper-server -j 4
if [ ! -s vendor/whisper.cpp/models/ggml-base.bin ]; then
  curl -fL --retry 3 -o vendor/whisper.cpp/models/ggml-base.bin.part \
    https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.bin
  mv vendor/whisper.cpp/models/ggml-base.bin.part vendor/whisper.cpp/models/ggml-base.bin
fi
for voice in en_US-lessac-medium it_IT-paola-medium; do
  if [ ! -s "models/piper/$voice.onnx" ] || [ ! -s "models/piper/$voice.onnx.json" ]; then
    .venv/bin/python -m piper.download_voices --download-dir models/piper "$voice"
  fi
done
./localtts doctor
