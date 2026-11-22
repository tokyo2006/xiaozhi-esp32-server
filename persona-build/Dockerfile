# Derived image: official xiaozhi-esp32-server + controlled persona memory.
# connection.py is copied out of the SAME base image before this build, so the
# patch can never drift from the runtime version.
FROM ghcr.nju.edu.cn/xinnan-tech/xiaozhi-esp32-server:server_latest

COPY connection.py /opt/xiaozhi-esp32-server/core/connection.py
COPY update_persona.py /opt/xiaozhi-esp32-server/plugins_func/functions/update_persona.py

# drop stale bytecode so the patched modules are recompiled
RUN find /opt/xiaozhi-esp32-server -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
