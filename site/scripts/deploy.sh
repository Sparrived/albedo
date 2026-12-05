#!/usr/bin/env bash
# 部署 Albedo 首页到日本机边缘（jp-nginx 前置 + albedo-site 静态容器）。
# 步骤：1) 在 Windows 侧执行 pnpm --dir site build；2) 在 WSL 中运行本脚本。
# 只新增 78-albedo.conf 与 albedo-site 容器，不改动 jp-nginx 既有配置。
set -euo pipefail

HOST="${ALBEDO_DEPLOY_HOST:-jp4}"
IMAGE="${ALBEDO_IMAGE:-nginx:alpine}"
BASE=/opt/jp-relay/sites/albedo
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SITE="$ROOT/site"
TS="$(date -u +%Y%m%dT%H%M%SZ)"

[ -f "$SITE/dist/index.html" ] || { echo "缺少 site/dist，请先执行 pnpm --dir site build" >&2; exit 1; }

stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
cp -a "$SITE/dist" "$stage/dist"
mkdir -p "$stage/conf"
cp "$SITE/deploy/albedo-site.nginx.conf" "$SITE/deploy/albedo.vhost.conf" "$stage/conf/"
(cd "$stage/dist" && find . -type f | sort | xargs sha256sum) > "$stage/manifest.sha256"

remote() {
  local attempt cmd="$1" input="$2"
  for attempt in 1 2 3 4 5; do
    if timeout 150 ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST" "$cmd" < "$input"; then return 0; fi
    echo "[deploy] 远程命令失败（第 $attempt 次），重试" >&2
    sleep 4
  done
  return 1
}

echo "[deploy] 上传版本 $TS"
uploaded=0
for attempt in 1 2 3 4 5; do
  if tar -czf - -C "$stage" . | timeout 180 ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST" "set -e; rm -rf '$BASE/tmp-$TS'; mkdir -p '$BASE/tmp-$TS' '$BASE/releases/$TS'; tar -xzf - -C '$BASE/tmp-$TS'; (cd '$BASE/tmp-$TS/dist' && find . -type f | sort | xargs sha256sum) | diff - '$BASE/tmp-$TS/manifest.sha256'; echo '[remote] SHA256 清单一致'"; then
    uploaded=1
    break
  fi
  echo "[deploy] 上传或校验失败（第 $attempt 次），重试" >&2
  sleep 4
done
[ "$uploaded" -eq 1 ] || exit 1

echo "[deploy] 远程配置与热加载"
remote "env ALBEDO_TS='$TS' ALBEDO_BASE='$BASE' ALBEDO_IMAGE='$IMAGE' bash -s" "$SITE/deploy/remote-setup.sh"

echo "[deploy] 从公网校验"
local_sum="$(sha256sum < "$SITE/dist/index.html" | cut -d' ' -f1)"
live=0
for attempt in $(seq 1 12); do
  if curl -fsS -H 'Accept-Encoding: identity' --max-time 15 "https://albedo.sparrived.xyz/" -o "$stage/live-index.html" 2>/dev/null \
    && [ "$(sha256sum < "$stage/live-index.html" | cut -d' ' -f1)" = "$local_sum" ]; then
    live=1
    break
  fi
  sleep 3
done
if [ "$live" -ne 1 ]; then
  echo "[deploy] 线上 index.html 与本地构建不一致或不可达，请检查" >&2
  exit 1
fi
echo "[deploy] 线上 index.html 与本地构建一致"

echo "[deploy] 回滚上一版本：ssh $HOST \"ln -sfn releases/<上一版本> $BASE/current\""
echo "[deploy] 整体下线：ssh $HOST \"rm -f /opt/jp-relay/nginx/conf.d/78-albedo.conf && docker exec jp-nginx nginx -s reload && docker rm -f albedo-site\""
