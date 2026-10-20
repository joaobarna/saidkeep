#!/usr/bin/env bash
# Testes que rodam em Linux (VM). Ficam de fora: test_imports (GUI/áudio/Whisper) e o teste do Whisper.
cd "$(dirname "$0")/.." || exit 1
PYTHONPATH=src uv run --no-project \
  --with pytest --with pydantic --with numpy --with anthropic \
  --with soundfile --with soxr --with "mcp>=2.2.0" --with onnxruntime --with send2trash \
  pytest tests -q \
  --deselect tests/test_imports.py \
  --deselect tests/test_session_pure.py::test_load_whisper_retries_when_file_is_temporarily_locked "$@"
