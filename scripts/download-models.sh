#!/usr/bin/env bash
set -euo pipefail

MODEL_ID="${EMBEDDING_MODEL_ID:-sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2}"
TARGET_DIR="./models/paraphrase-multilingual-MiniLM-L12-v2"

if [[ -f "$TARGET_DIR/config.json" && -f "$TARGET_DIR/tokenizer.json" ]]; then
  echo "[models] Embedding model already present at $TARGET_DIR."
  exit 0
fi

mkdir -p "$TARGET_DIR"
echo "[models] Downloading $MODEL_ID into $TARGET_DIR ..."

if python3 -c "import huggingface_hub" 2>/dev/null; then
  python3 - "$MODEL_ID" "$TARGET_DIR" <<'PY'
import sys
from huggingface_hub import snapshot_download
snapshot_download(repo_id=sys.argv[1], local_dir=sys.argv[2])
PY
else
  docker run --rm -v "$(pwd)/models:/models" python:3.12-slim \
    bash -c "pip install -q huggingface_hub && python3 -c \"from huggingface_hub import snapshot_download; snapshot_download(repo_id='$MODEL_ID', local_dir='/models/paraphrase-multilingual-MiniLM-L12-v2')\""
fi

echo "[models] Download complete."
