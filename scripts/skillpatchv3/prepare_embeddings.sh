#!/usr/bin/env bash
set -euo pipefail
REPO=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$REPO"
EMBED_PY=.venvs/skillpatchv3-embeddings/bin/python
if [[ ! -x "$EMBED_PY" ]]; then
  .venvs/methods/bin/python -m venv .venvs/skillpatchv3-embeddings
fi
"$EMBED_PY" -m pip install --disable-pip-version-check 'fastembed==0.7.4'
"$EMBED_PY" -m method.skillpatchv3.embedding_worker --prepare \
  --model sentence-transformers/all-MiniLM-L6-v2 \
  --path .venvs/skillpatchv3-embeddings/models/minilm-v2
