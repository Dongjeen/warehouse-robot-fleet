#!/bin/sh
# Writes .env with random secrets (from .env.example, every change-me value replaced).
# Prints the three dashboard passwords once; they are in .env if you need them again.
set -eu
[ -f .env ] && { echo ".env already exists; remove it first (docker compose down -v for a fresh start)"; exit 1; }
python3 - <<'PY'
import re, secrets
out = []
for line in open(".env.example", encoding="utf-8"):
    m = re.match(r"^([A-Z_]+)=change-me", line)
    if m:
        line = f"{m.group(1)}={secrets.token_urlsafe(32)}\n"
    out.append(line)
with open(".env", "w", encoding="utf-8") as f:
    f.writelines(out)
for line in out:
    if line.startswith(("FLEET_ADMIN_PASSWORD", "FLEET_OPERATOR_PASSWORD", "FLEET_VIEWER_PASSWORD")):
        print(line.strip())
PY
chmod 600 .env
echo "wrote .env (log in at http://localhost:8080 as admin, operator or viewer)"
