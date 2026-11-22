# Built ON the NAS from source shipped by the workstation.
# Base is the previously deployed derived image (same app version + python deps),
# so this layer only carries code changes — no 3.4 GB transfer.
FROM xiaozhi-server-persona:1.0.0

COPY app/ /opt/xiaozhi-esp32-server/

RUN find /opt/xiaozhi-esp32-server -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
