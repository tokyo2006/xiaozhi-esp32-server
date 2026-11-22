#!/usr/bin/env bash
# Build the persona-memory derived image entirely on this machine, then hand the
# finished tarball to the NAS. Nothing is edited remotely.
set -euo pipefail

BASE_IMAGE="ghcr.nju.edu.cn/xinnan-tech/xiaozhi-esp32-server:server_latest"
OUT_IMAGE="xiaozhi-server-persona:1.0.0"
HERE="$(cd "$(dirname "$0")" && pwd)"

echo "==> pull base image (linux/amd64)"
docker pull --platform linux/amd64 "$BASE_IMAGE"

echo "==> extract pristine connection.py from base image"
cid="$(docker create --platform linux/amd64 "$BASE_IMAGE")"
trap 'docker rm -f "$cid" >/dev/null 2>&1 || true' EXIT
docker cp "$cid:/opt/xiaozhi-esp32-server/core/connection.py" "$HERE/connection.py"

echo "==> patch locally"
python3 "$HERE/apply_persona_patch.py" "$HERE/connection.py"
python3 -m py_compile "$HERE/connection.py" "$HERE/update_persona.py"

echo "==> build"
docker build --platform linux/amd64 --no-cache -t "$OUT_IMAGE" "$HERE"

echo "==> verify import inside the new image"
docker run --rm --platform linux/amd64 --entrypoint python3 "$OUT_IMAGE" -c "
import ast,sys
src=open('/opt/xiaozhi-esp32-server/core/connection.py').read()
ast.parse(src)
assert '用户偏好' in src
print('connection.py ok')
print('update_persona.py', '/opt/xiaozhi-esp32-server/plugins_func/functions/update_persona.py')
"

echo "==> save for transfer"
mkdir -p "$HERE/dist"
docker save "$OUT_IMAGE" | gzip -1 > "$HERE/dist/xiaozhi-server-persona-1.0.0.tar.gz"
ls -lh "$HERE/dist/xiaozhi-server-persona-1.0.0.tar.gz"
