#!/usr/bin/env bash
set -eu

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd -P)"
socket="unix://$root/runtime/docker/terminal-bench-4.1/socket/docker.sock"
manifest="${1:-output/image-pull/manifest.txt}"
missing_file="${2:-output/image-pull/missing.txt}"
missing=()
cached=0

# 逐项检查题库指定的镜像引用，区分镜像缺失和引擎查询失败。
while IFS= read -r image; do
  if result=$(timeout 10s docker --host "$socket" image inspect --format '{{.Id}}' "$image" 2>&1); then
    cached=$((cached + 1))
  elif [[ "$result" == *"No such image:"* ]]; then
    missing+=("$image")
  else
    printf 'Docker inspect failed for %s: %s\n' "$image" "$result" >&2
    exit 1
  fi
done < "$manifest"

: > "$missing_file"
if (( ${#missing[@]} > 0 )); then
  printf '%s\n' "${missing[@]}" > "$missing_file"
fi
printf 'cached=%d total=%d missing=%d\n' "$cached" "$((cached + ${#missing[@]}))" "${#missing[@]}"
