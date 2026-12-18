#!/bin/sh
set -eu

docker compose --profile telegram ps --all
docker compose exec -T rabbitmq rabbitmq-diagnostics -q check_running
docker compose exec -T rabbitmq rabbitmqctl -q list_queues name messages_ready messages_unacknowledged
docker compose exec -T api python - <<'PY'
import os
import shutil
import sqlite3
from contextlib import closing
from urllib.request import urlopen

with urlopen("http://127.0.0.1:8000/health", timeout=3) as response:
    print("API:", response.status)
with closing(sqlite3.connect(os.environ["DB_PATH"])) as db:
    counts = dict(db.execute("SELECT status, COUNT(*) FROM tasks GROUP BY status"))
    for status in ("pending", "processing", "completed", "failed"):
        print(f"Tasks {status}: {counts.get(status, 0)}")
print(f"State volume free: {shutil.disk_usage('/app/state').free // (1024 ** 2)} MiB")
PY

docker compose ps -q | xargs -r docker stats --no-stream
docker compose --profile telegram logs --tail 10 worker
