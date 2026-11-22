#!/usr/bin/env bash
# Ship the locally built image to the NAS. No code is edited on the NAS: it only
# loads the image and swaps compose over to it.
set -euo pipefail

IMAGE="${1:-xiaozhi-server-persona:1.0.0}"
HOST="tokyo2006@192.168.50.189"
REMOTE_DIR="/vol2/docker/xiaozhi-server"
HERE="$(cd "$(dirname "$0")" && pwd)"
TARBALL="$HERE/dist/$(echo "$IMAGE" | tr '/:' '__').tar.gz"

mkdir -p "$HERE/dist"
echo "==> saving $IMAGE"
docker save "$IMAGE" | gzip -1 > "$TARBALL"
ls -lh "$TARBALL"

echo "==> uploading"
scp -o BatchMode=yes "$TARBALL" "$HOST:$REMOTE_DIR/"

echo "==> loading on NAS"
ssh -o BatchMode=yes "$HOST" "docker load -i '$REMOTE_DIR/$(basename "$TARBALL")' && rm -f '$REMOTE_DIR/$(basename "$TARBALL")'"

echo "==> switching compose to $IMAGE (dropping code bind-mounts)"
ssh -o BatchMode=yes "$HOST" "cd '$REMOTE_DIR' && IMAGE='$IMAGE' python3 - <<'PY'
import os, re
from pathlib import Path

p = Path('docker-compose.yml')
t = p.read_text()
img = os.environ['IMAGE']

# drop any bind-mount of hand-edited python overrides
t = '\\n'.join(
    line for line in t.split('\\n')
    if 'overrides/connection.py' not in line and 'overrides/update_persona.py' not in line
)

# point the xiaozhi-server service at the new image
lines = t.split('\\n')
inside = False
for i, line in enumerate(lines):
    if re.match(r'^  xiaozhi-server:\\s*$', line):
        inside = True
        continue
    if inside and re.match(r'^  \\S', line):
        inside = False
    if inside and re.match(r'^    image:\\s', line):
        lines[i] = '    image: ' + img
        inside = False
t = '\\n'.join(lines)
p.write_text(t)
print('compose updated')
PY
docker compose up -d xiaozhi-server"

echo "==> logs"
sleep 10
ssh -o BatchMode=yes "$HOST" "docker logs --tail 25 xiaozhi-server 2>&1 | tail -25"
