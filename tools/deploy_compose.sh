#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 2 ]]; then
    echo "usage: $0 SSH_HOST REMOTE_DIR" >&2
    exit 2
fi
host=$1
dir=$2
cd "$(dirname "$0")/.."

git ls-files -z Dockerfile compose.yaml .dockerignore .env.example empty-library host \
    | tar --null -T - -cf - \
    | ssh "$host" "mkdir -p '$dir' && tar -xf - -C '$dir'"

ssh "$host" "cd '$dir' && test -f .env || { echo 'create $dir/.env from .env.example first' >&2; exit 1; }
docker compose -p xbox-netloader up -d --build && docker logs --tail 3 xbox-netloader"
