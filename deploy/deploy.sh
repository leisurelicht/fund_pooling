#!/usr/bin/env bash
# =============================================================================
# fund_pooling 单机部署脚本
#
#   ./deploy/deploy.sh                # 自动判断：有 WEB_IMAGE 就打 pull，否则本地 build
#   ./deploy/deploy.sh --build        # 强制在服务器构建镜像
#   ./deploy/deploy.sh --pull         # 强制从镜像仓库拉取
#   ./deploy/deploy.sh --git          # 先执行 git pull --ff-only
#   ./deploy/deploy.sh --skip-backup  # 跳过部署前自动备份（首次部署也会自动跳过）
#   ./deploy/deploy.sh --dry-run      # 只打印将执行的命令，不做任何修改
#
# 使用前请确认 .env 已按服务器环境配置（参考 deploy/DEPLOY.md）。
# =============================================================================
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

ENV_FILE=".env"
COMPOSE=(docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml)

MODE="auto"
DO_GIT=0
DO_BACKUP=1
DRY_RUN=0

usage() { sed -n '3,12p' "$0" | sed 's/^# \{0,1\}//'; }

for arg in "$@"; do
  case "$arg" in
    --build) MODE="build" ;;
    --pull) MODE="pull" ;;
    --git) DO_GIT=1 ;;
    --skip-backup) DO_BACKUP=0 ;;
    --dry-run) DRY_RUN=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数：$arg（--help 查看用法）" >&2; exit 2 ;;
  esac
done

log() { printf '\n\033[36m==> %s\033[0m\n' "$1"; }
die() { echo "错误：$1" >&2; exit 1; }

# dry-run 时只打印命令
run() {
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '[dry-run]'
    printf ' %q' "$@"
    echo
  else
    "$@"
  fi
}

envval() { sed -n "s/^$1=//p" "$ENV_FILE" 2>/dev/null | sed 's/"//g' || true; }

file_mode() {
  stat -f %Lp "$1" 2>/dev/null || stat -c %a "$1" 2>/dev/null || echo "?"
}

# ---------------------------------------------------------------------------
# 前置检查
# ---------------------------------------------------------------------------
[ -f "$ENV_FILE" ] || die "缺少 .env，请先 cp deploy/env.production.example .env 并填写（参考 deploy/DEPLOY.md）"
[ -f deploy/docker-compose.prod.yml ] || die "缺少 deploy/docker-compose.prod.yml"

WEB_PORT="$(envval WEB_PORT)"
WEB_PORT="${WEB_PORT:-8000}"
WEB_IMAGE="$(envval WEB_IMAGE)"
PGDATA="$(envval PGDATA_HOST_PATH)"
BACKUP="$(envval BACKUP_HOST_PATH)"

# 健康检查必须带正确 Host：ALLOWED_HOSTS 不含 127.0.0.1 时 Django 会返回 400
HEALTH_HOST="$(printf '%s' "$(envval DJANGO_ALLOWED_HOSTS)" | cut -d, -f1 | tr -d ' ')"
case "$HEALTH_HOST" in
  ''|*'*'*) HEALTH_HOST="127.0.0.1" ;;
esac

if [ "$MODE" = "auto" ]; then
  if [ -n "$WEB_IMAGE" ]; then
    MODE="pull"
  else
    MODE="build"
  fi
fi

# 占位值会在容器启动时被 SECRET_KEY 守卫拒绝，这里提前中止，
# 避免白等 300 秒的 --wait 超时
if grep -vE '^[[:space:]]*#' "$ENV_FILE" | grep -q 'change-me'; then
  die ".env 中仍有 change-me 占位值，请先设置 DJANGO_SECRET_KEY / POSTGRES_PASSWORD"
fi

ENV_MODE="$(file_mode "$ENV_FILE")"
if [ "$ENV_MODE" != "600" ]; then
  echo "警告：.env 权限为 ${ENV_MODE}，建议执行 chmod 600 .env" >&2
fi

if [ "$DRY_RUN" -eq 0 ]; then
  command -v docker >/dev/null 2>&1 || die "未安装 Docker"
  command -v curl >/dev/null 2>&1 || die "未安装 curl（部署后健康检查需要）"
  docker info >/dev/null 2>&1 || die "Docker 未运行（systemctl start docker）"
  docker compose version >/dev/null 2>&1 || die "缺少 docker compose 插件"
fi

if [ "$DO_GIT" -eq 1 ]; then
  log "拉取代码"
  run git pull --ff-only
fi

# 首次部署时数据库还没起来，自动跳过备份
if [ "$DO_BACKUP" -eq 1 ] && [ "$DRY_RUN" -eq 0 ]; then
  if [ -z "$("${COMPOSE[@]}" ps -q db 2>/dev/null || true)" ]; then
    echo "未检测到运行中的 db 容器，跳过备份（首次部署）"
    DO_BACKUP=0
  fi
fi

# ---------------------------------------------------------------------------
# 0. 目录准备
#    Linux 上 bind mount 使用真实权限，postgres 容器以 uid 999 运行；
#    属主不对会 initdb 失败，这里提前修正或给出明确指令。
# ---------------------------------------------------------------------------
if [ -n "$PGDATA" ]; then
  run mkdir -p "$PGDATA"
  if [ "$DRY_RUN" -eq 0 ] && [ "$(uname -s)" = "Linux" ]; then
    OWNER="$(stat -c %u "$PGDATA" 2>/dev/null || echo unknown)"
    if [ "$OWNER" != "999" ]; then
      if command -v sudo >/dev/null 2>&1 && sudo -n true 2>/dev/null; then
        echo "修正数据目录属主：$PGDATA → 999:999"
        sudo chown -R 999:999 "$PGDATA"
      else
        die "数据目录 $PGDATA 属主为 ${OWNER}，postgres 容器以 uid 999 运行。请执行：sudo chown -R 999:999 $PGDATA"
      fi
    fi
  fi
fi

if [ -n "$BACKUP" ]; then
  run mkdir -p "$BACKUP"
fi

# ---------------------------------------------------------------------------
# 1. 部署前备份（写盘后清理过期 dump）
# ---------------------------------------------------------------------------
if [ "$DO_BACKUP" -eq 1 ]; then
  [ -n "$BACKUP" ] || die ".env 缺少 BACKUP_HOST_PATH"
  NAME="fund_pooling-predeploy-$(date +%Y%m%d-%H%M%S).dump"

  log "部署前备份 → $BACKUP/$NAME"
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "[dry-run] pg_dump → $BACKUP/$NAME"
  else
    "${COMPOSE[@]}" exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$BACKUP/$NAME.part"
    mv "$BACKUP/$NAME.part" "$BACKUP/$NAME"

    KEEP="$(envval BACKUP_KEEP_DAYS)"
    KEEP="${KEEP:-14}"
    find "$BACKUP" -maxdepth 1 -name 'fund_pooling-*.dump' -mtime +"$KEEP" -delete
    echo "已清理 ${KEEP} 天前的备份"
  fi
fi

# ---------------------------------------------------------------------------
# 2. 获取镜像
# ---------------------------------------------------------------------------
if [ "$MODE" = "build" ]; then
  log "在服务器构建镜像"
  run "${COMPOSE[@]}" build
else
  log "从镜像仓库拉取镜像"
  run "${COMPOSE[@]}" pull
fi

# ---------------------------------------------------------------------------
# 3. 启动 / 更新（entrypoint 会自动执行数据库迁移）
# ---------------------------------------------------------------------------
log "启动 / 更新容器"
if ! run "${COMPOSE[@]}" up -d --wait --wait-timeout 300; then
  echo "容器未能健康启动，最近日志：" >&2
  "${COMPOSE[@]}" ps >&2 || true
  "${COMPOSE[@]}" logs --tail=50 web db >&2 || true
  die "启动失败，请根据上面的日志排查"
fi

# ---------------------------------------------------------------------------
# 4. 健康检查（带 Host 头，避免 ALLOWED_HOSTS 判定 400）
# ---------------------------------------------------------------------------
log "健康检查 http://127.0.0.1:${WEB_PORT}/api/core/health/（Host: ${HEALTH_HOST}）"
if [ "$DRY_RUN" -eq 1 ]; then
  echo "[dry-run] 跳过健康检查"
else
  for i in $(seq 1 30); do
    if curl -fsS -H "Host: ${HEALTH_HOST}" "http://127.0.0.1:${WEB_PORT}/api/core/health/" >/dev/null 2>&1; then
      echo "健康检查通过"
      break
    fi
    if [ "$i" -eq 30 ]; then
      "${COMPOSE[@]}" ps || true
      die "健康检查失败，请查看日志：cd $ROOT_DIR && ${COMPOSE[*]} logs web"
    fi
    sleep 2
  done
fi

run "${COMPOSE[@]}" ps

echo
echo "部署完成：服务仅监听 127.0.0.1:${WEB_PORT}，请通过反向代理（HTTPS）访问。"
echo "反向代理配置参考：deploy/Caddyfile（Caddy 自动 HTTPS）"
