#!/bin/sh
# Originals for the Creator rebuild case: builds into bench/out/ with the RE Bench image (it has Go).
# Run from anywhere:  ./bench/build_creator.sh
set -eu
cd "$(dirname "$0")"
mkdir -p out/tally
docker run --rm -v "$PWD":/bench -w /bench/src/tally -u 0 -e HOME=/tmp -e GOCACHE=/tmp/gc -e GOFLAGS=-mod=mod \
  -e GOTOOLCHAIN=local -e CGO_ENABLED=0 --entrypoint sh rebench:latest -euc '
  [ -f go.mod ] || printf "module tally\n\ngo 1.22\n" > /tmp/go.mod
  cp /tmp/go.mod . 2>/dev/null || true
  go build -trimpath -ldflags="-s -w" -o /bench/out/tally/tally .
  rm -f go.mod
  printf "b\na\nB\nb\nc\n" | /bench/out/tally/tally -i'
