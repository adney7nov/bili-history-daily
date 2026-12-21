#!/usr/bin/env bash
# 每日流水线（无登录态版）：拉取公开仓库 -> 自检 -> 从线上页面恢复去重状态 -> 抓取筛选生成页面 -> 部署
#
#   bash run_daily.sh             完整流程（更新去重状态并部署）
#   bash run_daily.sh --no-deploy 跑抓取与页面生成，但不部署
#   bash run_daily.sh --dry-run   只验证链路：不写状态、不改页面、不部署
#
# 全程匿名：公开仓库 https 拉取、匿名 GET 线上页面取去重清单、B 站匿名搜索接口。
# 不需要 gh 登录、PAT、SSH key、cookie 或任何实例本地凭据。
# 任一环节失败都会调用 render_site.py --fail 生成带红框说明的页面（dry-run 除外）。
set -uo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT" || { echo "无法进入 $ROOT"; exit 1; }

SKILL="/data/user/plugins/trae-remote-official/deployment/0.0.58/skills/deployment"
DEPLOY_CLI="$SKILL/scripts/trae-deploy"
SITE_ID="37qhdpu2qm7e91n3mjh"
SITE_URL="https://37qhdpu2qm7e91n3mjh.traesite.cn"
TODAY="$(TZ=Asia/Shanghai date +%F)"

MODE="full"
case "${1:-}" in
  --dry-run) MODE="dry" ;;
  --no-deploy) MODE="nodeploy" ;;
  "") ;;
  *) echo "未知参数：$1（可用 --dry-run / --no-deploy）"; exit 2 ;;
esac

BRANCH="$(python3 -c 'import json;print(json.load(open("config.json")).get("repo",{}).get("branch","main"))' 2>/dev/null || echo main)"
REMOTE="$(python3 -c 'import json;print(json.load(open("config.json")).get("repo",{}).get("remote_url",""))' 2>/dev/null || echo "")"

log() { echo "[$(TZ=Asia/Shanghai date '+%H:%M:%S')] $*"; }

deploy_page() {
  local title="$1" desc="$2"
  local temp_root="${TMPDIR:-/tmp}"
  local src execcfg dep_id out wait_out status reason
  src="$(mktemp -d "${temp_root%/}/trae-deploy.XXXXXX")"
  execcfg="$(mktemp "${temp_root%/}/trae-exec.XXXXXX.json")"
  mkdir -p "$src/public"
  cp -r "$ROOT/site/." "$src/public/"
  if [ ! -s "$src/public/index.html" ]; then
    rm -rf "$src" "$execcfg"
    echo "缺少 site/index.html，终止部署"
    return 1
  fi
  echo '{}' > "$execcfg"
  out="$(sh "$DEPLOY_CLI" deployments create \
    --site-id "$SITE_ID" --title "$title" --description "$desc" \
    --type static-web --source-dir "$src" --execution-config "$execcfg" \
    --app-tags 101,167 2>/dev/null)"
  dep_id="$(printf '%s' "$out" | python3 -c 'import json,sys;print(json.load(sys.stdin)["data"]["deployment_id"])' 2>/dev/null)"
  rm -rf "$src" "$execcfg"
  if [ -z "$dep_id" ]; then
    echo "部署创建失败：$out"
    return 1
  fi
  log "deployment_id=$dep_id"
  for _ in 1 2 3 4 5 6; do
    wait_out="$(sh "$DEPLOY_CLI" deployments wait --deployment-id "$dep_id" 2>/dev/null)"
    status="$(printf '%s' "$wait_out" | python3 -c 'import json,sys;d=json.load(sys.stdin)["data"];print(d["deployment"]["status"])' 2>/dev/null || echo "?")"
    reason="$(printf '%s' "$wait_out" | python3 -c 'import json,sys;d=json.load(sys.stdin)["data"];print(d.get("wait_reason",""))' 2>/dev/null || echo "")"
    log "部署状态 status=$status reason=$reason"
    if [ "$reason" = "terminal" ]; then
      [ "$status" = "9" ] && { log "部署成功：$SITE_URL"; return 0; }
      echo "部署失败（status=$status），请执行：deployments get --deployment-id $dep_id"
      return 1
    fi
  done
  echo "部署超时，请执行：deployments get --deployment-id $dep_id"
  return 1
}

fail() {
  local step="$1" reason="$2"
  echo "!! 失败：[$step] $reason" >&2
  if [ "$MODE" = "dry" ]; then
    echo "（dry-run：不改页面、不部署）"
    exit 1
  fi
  if python3 render_site.py --fail "$step" "$reason"; then
    log "已在页面顶部标红说明失败原因（保留上一次内容）"
    if [ "$MODE" = "full" ] && [ "$step" != "部署" ]; then
      deploy_page "更新失败 · $TODAY" "前置环节失败（$step），页面保留上次内容并标红说明原因。源文件 /workspace/bili-history-daily/site/index.html。" \
        || echo "!! 失败提示页也没部署成功，请人工检查" >&2
    fi
  else
    echo "!! 连失败提示页都没生成成功，请人工检查 $ROOT" >&2
  fi
  exit 1
}

# ---------- 1. 拉取公开仓库（匿名） ----------
if [ -d .git ]; then
  if [ -n "$REMOTE" ]; then
    # 每天生成的产物不参与版本比对：先丢弃本地改动，避免 pull 因冲突失败
    # （state/latest/index 每次都会从页面状态重新生成，丢弃是安全的）
    git checkout -- data/state.json data/latest.json data/history.jsonl site/index.html 2>/dev/null || true
    log "匿名拉取 $REMOTE ($BRANCH) …"
    if ! GIT_TERMINAL_PROMPT=0 git -c credential.helper= pull --ff-only origin "$BRANCH" >/dev/null 2>&1; then
      fail "仓库拉取" "匿名 git pull 失败（公开仓库不可达或本地有冲突），代码可能不是最新"
    fi
    log "拉取完成"
  else
    log "未配置 repo.remote_url，跳过往拉取"
  fi
else
  log "当前目录不是 git 仓库，跳过拉取（脚本已存在，继续用本地代码）"
fi

# ---------- 2. 自检：脚本齐全 ----------
MISSING=""
for f in config.json select_daily.py render_site.py restore_state.py lib/fetch_bili.py policy/current_policy.py; do
  [ -f "$ROOT/$f" ] || MISSING="$MISSING $f"
done
if [ -n "$MISSING" ]; then
  fail "脚本缺失" "缺少文件：$MISSING"
fi
log "自检：脚本齐全"

# ---------- 3. 从线上页面恢复去重状态（匿名） ----------
log "从线上页面读取已推送清单：$SITE_URL"
if [ "$MODE" = "dry" ]; then
  python3 restore_state.py --url "$SITE_URL" --dry-run || fail "页面读取" "无法从线上页面恢复已推送清单（网络不可达或页面结构异常）"
else
  python3 restore_state.py --url "$SITE_URL" || fail "页面读取" "无法从线上页面恢复已推送清单（网络不可达或页面结构异常）"
fi

# ---------- 4. 抓取 + 筛选 + 生成页面 ----------
if [ "$MODE" = "dry" ]; then
  python3 select_daily.py --dry-run || fail "抓取/生成" "select_daily.py --dry-run 退出码 $?"
else
  python3 select_daily.py || fail "抓取/生成" "select_daily.py 退出码 $?"
fi

# ---------- 5. 部署 ----------
if [ "$MODE" = "full" ]; then
  deploy_page "每日更新 · $TODAY" "每日自动更新：$TODAY 的 5 条 B 站历史/战争/冷门国家/地理长视频精选。源文件 /workspace/bili-history-daily/site/index.html。" \
    || fail "部署" "deployments create/wait 未到成功终态"
else
  log "部署：$MODE 模式跳过"
fi

log "完成｜页面：$SITE_URL"
