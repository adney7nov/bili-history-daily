#!/usr/bin/env bash
# 每日流水线：拉取仓库 -> 开跑前自检 -> 抓取筛选 -> 提交推送 -> 部署页面
#
#   bash run_daily.sh             完整流程（更新去重状态并部署）
#   bash run_daily.sh --no-deploy 跑抓取/提交，但不部署（页面不动）
#   bash run_daily.sh --dry-run   只验证链路：不写状态、不提交、不部署
#
# 任一前置环节失败都会调用 render_site.py --fail 生成带红框说明的页面（dry-run 除外），
# 不会静默失败。
set -uo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT" || { echo "无法进入 $ROOT"; exit 1; }

SKILL="/data/user/plugins/trae-remote-official/deployment/0.0.58/skills/deployment"
DEPLOY_CLI="$SKILL/scripts/trae-deploy"
SITE_ID="37qhdpu2qm7e91n3mjh"
SITE_URL="https://37qhdpu2qm7e91n3mjh.traesite.cn"
TODAY="$(TZ=Asia/Shanghai date +%F)"
NOW="$(TZ=Asia/Shanghai date '+%Y-%m-%d %H:%M')"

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
    log "已在页面顶部标红说明失败原因"
    if [ "$MODE" = "full" ] && [ "$step" != "部署" ]; then
      deploy_page "更新失败 · $TODAY" "前置环节失败（$step），页面保留上次内容并标红说明原因。源文件 /workspace/bili-history-daily/site/index.html。"
    fi
  else
    echo "!! 连失败提示页都没生成成功，请人工检查 $ROOT" >&2
  fi
  exit 1
}

# ---------- 0. 拉取仓库 ----------
# 本环境全局 git config 不可写，凭据助手改在仓库本地配置里，且只在缺失时补
if [ -n "$REMOTE" ] && [ -d .git ] && [ -z "$(git config --local --get credential.helper 2>/dev/null || true)" ]; then
  git config --local credential.helper '!/usr/bin/gh auth git-credential'
fi

if [ "$MODE" != "dry" ] || [ -d .git ]; then
  if [ -d .git ]; then
    if [ -n "$REMOTE" ]; then
      log "拉取远端 $BRANCH …"
      if ! git pull --ff-only origin "$BRANCH" >/dev/null 2>&1; then
        fail "仓库拉取" "git pull --ff-only origin $BRANCH 失败（网络/权限/冲突），本地代码可能不是最新"
      fi
      log "拉取完成"
    else
      log "未配置 repo.remote_url，跳过拉取（本地 git 仓库）"
    fi
  else
    fail "仓库拉取" "$ROOT 不是 git 仓库，代码没有版本管理"
  fi
fi

# ---------- 1. 自检：脚本齐全 ----------
MISSING=""
for f in config.json select_daily.py render_site.py lib/fetch_bili.py policy/current_policy.py; do
  [ -f "$ROOT/$f" ] || MISSING="$MISSING $f"
done
if [ -n "$MISSING" ]; then
  fail "脚本缺失" "缺少文件：$MISSING"
fi
log "自检：脚本齐全"

# ---------- 2. 自检：去重状态可读 ----------
if ! python3 -c '
import json, sys
try:
    s = json.load(open("data/state.json", encoding="utf-8"))
except Exception as exc:
    print(f"读取失败: {type(exc).__name__}: {exc}", file=sys.stderr); sys.exit(1)
if not isinstance(s.get("pushed"), dict):
    print("pushed 字段缺失或类型错误", file=sys.stderr); sys.exit(1)
' 2>/tmp/state_check.err; then
  fail "去重状态" "data/state.json 无法读取（$(cat /tmp/state_check.err)）"
fi
log "自检：去重状态可读（$(python3 -c 'import json;print(len(json.load(open("data/state.json"))["pushed"]))') 条）"

# ---------- 3. 抓取 + 筛选 + 生成页面 ----------
if [ "$MODE" = "dry" ]; then
  python3 select_daily.py --dry-run || fail "抓取/生成" "select_daily.py --dry-run 退出码 $?"
else
  python3 select_daily.py || fail "抓取/生成" "select_daily.py 退出码 $?"
fi

# ---------- 4. 提交并推送 ----------
if [ "$MODE" = "dry" ]; then
  log "提交：dry-run 跳过（状态未变更）"
else
  git add data/state.json data/latest.json data/history.jsonl site/index.html 2>/dev/null
  if git diff --cached --quiet; then
    log "提交：无变更，跳过"
  else
    if git commit -q -m "daily: $TODAY 更新（去重 $(python3 -c 'import json;print(len(json.load(open("data/state.json"))["pushed"]))') 条）"; then
      log "提交：已生成本地 commit"
      if [ -n "$REMOTE" ]; then
        if git push -q origin "$BRANCH" 2>/dev/null; then
          log "推送：已推送到 origin/$BRANCH"
        else
          echo "!! 推送失败：远端未授权或网络不可达（本地 commit 已保留）" >&2
        fi
      else
        log "推送：未配置远端，跳过"
      fi
    else
      fail "提交" "git commit 失败"
    fi
  fi
fi

# ---------- 5. 部署 ----------
if [ "$MODE" = "full" ]; then
  deploy_page "每日更新 · $TODAY" "每日自动更新：$TODAY 的 5 条 B 站历史/战争/冷门国家/地理长视频精选。源文件 /workspace/bili-history-daily/site/index.html。" || fail "部署" "deployments create/wait 未到成功终态"
else
  log "部署：$MODE 模式跳过"
fi

log "完成｜页面：$SITE_URL"
