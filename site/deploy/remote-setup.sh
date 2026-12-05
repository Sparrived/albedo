#!/usr/bin/env bash
# 在日本机上执行：落盘新版本、写配置、启动静态容器、写入 vhost 并热加载 jp-nginx。
# 由 site/scripts/deploy.sh 通过 SSH stdin 调用，需要环境变量 ALBEDO_TS、ALBEDO_BASE。
#
# 注意：主机安全策略会在本机 curl、docker exec 等动作后断开 SSH 会话，
# 因此这里不在会话内做 HTTP 探测，语法检查与热加载也放到独立会话里执行，
# 结果由 deploy.sh 从公网侧校验。
set -euo pipefail

TS="${ALBEDO_TS:?missing ALBEDO_TS}"
BASE="${ALBEDO_BASE:?missing ALBEDO_BASE}"
IMAGE="${ALBEDO_IMAGE:-nginx:alpine}"
PORT=18780
CONTAINER=albedo-site
VHOST=78-albedo.conf
CONF_D=/opt/jp-relay/nginx/conf.d
TMP="$BASE/tmp-$TS"
REL="$BASE/releases/$TS"

mkdir -p "$REL" "$BASE/conf" "$BASE/backups/$TS"
if [ -d "$TMP/dist" ]; then
  cp -a "$TMP/dist/." "$REL/"
  cp "$TMP/conf/albedo-site.nginx.conf" "$TMP/conf/albedo.vhost.conf" "$BASE/conf/"
  rm -rf "$TMP"
fi
[ -f "$REL/index.html" ] || { echo "[remote] 缺少 $REL/index.html" >&2; exit 1; }

(cd "$CONF_D" && sha256sum *.conf) > "$BASE/backups/$TS/conf.d.sha256"
if [ -f "$CONF_D/$VHOST" ]; then cp -a "$CONF_D/$VHOST" "$BASE/backups/$TS/$VHOST.bak"; fi

cp "$BASE/conf/albedo-site.nginx.conf" "$BASE/nginx.conf"
ln -sfn "releases/$TS" "$BASE/current"

if docker ps -a --format '{{.Names}}' | grep -qx "$CONTAINER"; then
  if [ "$(docker inspect -f '{{.State.Running}}' "$CONTAINER")" != "true" ]; then docker start "$CONTAINER" >/dev/null; fi
  echo "[remote] 容器 $CONTAINER 已存在"
else
  if ss -ltn | grep -q ":$PORT "; then echo "[remote] 端口 $PORT 已被占用" >&2; exit 1; fi
  docker run -d --name "$CONTAINER" --restart unless-stopped \
    --log-driver json-file --log-opt max-size=10m --log-opt max-file=3 \
    -p "127.0.0.1:$PORT:80" \
    -v "$BASE:/srv/albedo:ro" -v "$BASE/nginx.conf:/etc/nginx/conf.d/default.conf:ro" \
    "$IMAGE" >/dev/null
  echo "[remote] 容器 $CONTAINER 已启动"
fi

cp "$BASE/conf/albedo.vhost.conf" "$CONF_D/$VHOST"
setsid nohup bash -c 'docker exec jp-nginx nginx -t && docker exec jp-nginx nginx -s reload && docker exec albedo-site nginx -t && docker exec albedo-site nginx -s reload' >/dev/null 2>&1 &
echo "[remote] 已提交热加载：$REL"
