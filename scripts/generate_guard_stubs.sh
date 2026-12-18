#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")/.."
out=services/guard/gen
mkdir -p "$out"
.venv/bin/python -B -m grpc_tools.protoc -Iservices/guard/proto \
    --python_out="$out" --grpc_python_out="$out" services/guard/proto/*.proto

# protoc assumes the output directory is on sys.path. Keep the stubs package-local.
.venv/bin/python -B - <<'PY'
import re
from pathlib import Path

root = Path("services/guard/gen")
(root / "__init__.py").touch()
for path in root.glob("*_pb2*.py"):
    source = path.read_text()
    source = re.sub(r"^import (\w+_pb2) as ", r"from . import \1 as ", source, flags=re.M)
    source = source.replace(f"DESCRIPTOR, '{path.stem}',", f"DESCRIPTOR, 'services.guard.gen.{path.stem}',")
    path.write_text(source)
PY
