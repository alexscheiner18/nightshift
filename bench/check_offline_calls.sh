#!/usr/bin/env bash
# Run from the repository root. Never mount live data, jobs or secrets.
set -euo pipefail
image=${1:?Pass a local test image tag}
docker image inspect "$image" >/dev/null
data=$(docker volume create)
jobs=$(docker volume create)
runner=
cleanup() {
    if [[ -n "$runner" ]]; then docker rm -f "$runner" >/dev/null; fi
    docker volume rm "$jobs" "$data" >/dev/null
}
trap cleanup EXIT
opts=(--pull never --network none --read-only --cap-drop ALL --security-opt no-new-privileges
      --cpus 2 --memory 3g --tmpfs /tmp:exec,size=512m -e HOME=/tmp -v "$jobs:/jobs")
runner=$(docker run -d "${opts[@]}" -e HOME=/jobs/home -e JAVA_TOOL_OPTIONS="-Djava.io.tmpdir=/tmp -Duser.home=/jobs/home" \
    -v "$data:/data:ro" "$image" python /app/runner.py)      # as in docker-compose.yml: Ghidra needs a home it can write to
docker run --rm "${opts[@]}" -v "$data:/data" -e PYTHONPATH=/app -e REBENCH_PRIVATE_TEST=1 \
    -v "$PWD/bench:/bench:ro" "$image" python -u /bench/check_offline_calls.py
