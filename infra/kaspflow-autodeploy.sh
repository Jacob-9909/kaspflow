#!/usr/bin/env bash
#
# kaspflow-autodeploy.sh — VM이 GitHub main 을 폴링해서 움직이면 스스로 배포한다.
# (midas-touch 의 vm-autodeploy.sh 패턴을 Docker compose 버전으로 각색)
#
# 왜 pull(폴링) 방식인가:
#   GitHub Actions 에서 SSH 로 밀어넣으려면 셸이 열리는 키를 레포 시크릿에 둬야 한다.
#   이 VM 은 네이티브 Postgres 도 돌리므로, pull 방식이 시크릿도 새 인바운드 통로도
#   필요 없어 더 안전하다. (레포가 public 이면 git pull 에 인증도 불필요)
#
# 하는 일:
#   1) origin/main 이 로컬과 다르면 감지
#   2) (선택) GitHub check-runs 로 publish-images/CI 통과한 커밋만 배포 (CI 게이트)
#   3) git pull → docker compose pull → up -d --remove-orphans
#   4) 헬스체크(backend /health) 실패 시 직전 커밋으로 롤백
#
# 이미지 태그: 커밋마다 publish-images 가 만드는 :sha-<7자리> 를 쓴다 (IMAGE_TAG 를 셸에서 넘기면
#   .env 의 값보다 우선한다). :latest 로 배포하면 롤백해도 새 이미지가 그대로 떠 있어서
#   롤백이 코드(compose 파일)만 되돌리고 이미지는 못 되돌린다 (2026-10-17 장애).
#
# 설정: 아래 변수는 환경(예: systemd EnvironmentFile)이나 기본값으로 결정된다.
#   REPO_DIR   : repo 루트 (docker-compose.prod.yml 이 있는 곳)
#   GH_REPO    : "<owner>/<repo>" (CI 게이트 조회용). 비우면 게이트 건너뜀.
#   COMPOSE    : compose 파일 경로
#   BRANCH     : 배포 브랜치 (기본 main)

set -uo pipefail

main() {
  REPO_DIR="${REPO_DIR:-/home/ubuntu/kaspflow}"
  GH_REPO="${GH_REPO:-}"                 # 예: "Jacob-9909/kaspflow" (비우면 CI 게이트 skip)
  COMPOSE="${COMPOSE:-docker-compose.prod.yml}"
  BRANCH="${BRANCH:-main}"
  HEALTH="${HEALTH:-}"                   # 비우면 아래에서 .env 의 BACKEND_HOST_PORT 로 만든다
  FAILED_FILE="$REPO_DIR/.autodeploy-failed"

  log() { printf '%s | %s\n' "$(date '+%F %T')" "$*"; }

  # 타이머가 겹쳐 들어와 배포 도중에 또 배포하는 사고를 막는다.
  exec 9>/tmp/kaspflow-autodeploy.lock
  flock -n 9 || { log "이전 실행이 아직 도는 중 — 건너뜀"; exit 0; }

  cd "$REPO_DIR" || { log "❌ $REPO_DIR 없음"; exit 1; }

  # 헬스체크 대상: backend 가 호스트에 publish 된 포트는 .env 의 BACKEND_HOST_PORT (기본 8000).
  # 이 VM 은 8000 을 midas-touch 가 쓰므로 .env 에서 8010 으로 옮겨 쓴다. 예전처럼 8000 을 보면
  # midas 의 /health(status=degraded)를 읽어 정상 배포도 '실패'로 판정하고 롤백해 버린다.
  if [ -z "$HEALTH" ]; then
    BACKEND_PORT="$(sed -n 's/^BACKEND_HOST_PORT=//p' "$REPO_DIR/.env" 2>/dev/null | tail -1 | tr -d "\"' \r")"
    HEALTH="http://127.0.0.1:${BACKEND_PORT:-8000}/health"
  fi

  git fetch -q origin "$BRANCH" || { log "❌ git fetch 실패(네트워크?)"; exit 1; }

  LOCAL="$(git rev-parse HEAD)"
  REMOTE="$(git rev-parse "origin/$BRANCH")"
  [ "$LOCAL" = "$REMOTE" ] && exit 0          # 변화 없음 — 조용히 종료

  # 이전에 헬스 실패로 롤백한 동일 커밋은 새 커밋이 올라올 때까지 건너뛴다.
  if [ -f "$FAILED_FILE" ] && [ "$(cat "$FAILED_FILE" 2>/dev/null)" = "$REMOTE" ]; then
    log "⏭️  이전 배포 실패 커밋 ${REMOTE:0:7} 건너뜀 (새 커밋 대기)"
    exit 0
  fi

  log "새 커밋 감지: ${LOCAL:0:7} → ${REMOTE:0:7}"

  # ── 1) CI 게이트 (GH_REPO 설정 시에만) ──────────────────────────
  # publish-images 의 build-and-push 잡들이 전부 성공한 커밋만 배포한다.
  # check-run 이름은 워크플로명이 아니라 잡 이름("build-and-push (spark, ./spark)" 등).
  if [ -n "$GH_REPO" ] && command -v jq >/dev/null 2>&1; then
    API="https://api.github.com/repos/$GH_REPO"
    CHECKS="$(curl -s -m 20 -H 'Accept: application/vnd.github+json' "$API/commits/$REMOTE/check-runs")"
    # build-and-push 잡들만 추린다 (이미지 빌드/푸시 담당).
    BUILD_CHECKS="$(printf '%s' "$CHECKS" \
      | jq -r '.check_runs[]? | select(.name | startswith("build-and-push")) | "\(.status):\(.conclusion)"' 2>/dev/null)"
    if [ -z "$BUILD_CHECKS" ]; then
      log "⏳ build-and-push 체크 아직 없음 — 보류"; exit 0
    fi
    # 하나라도 완료 안 됐으면 보류, 완료됐는데 success 아닌 게 있으면 거부.
    if printf '%s\n' "$BUILD_CHECKS" | grep -qv '^completed:'; then
      log "⏳ 이미지 빌드 진행 중 — 보류"; exit 0
    fi
    if printf '%s\n' "$BUILD_CHECKS" | grep -qv '^completed:success$'; then
      log "❌ 이미지 빌드 실패한 잡 있음 — ${REMOTE:0:7} 배포 안 함"; exit 0
    fi
  fi

  # ── 2) 코드 갱신 ────────────────────────────────────────────────
  git pull -q --ff-only origin "$BRANCH" || { log "❌ pull 실패(로컬 변경 있음?)"; exit 1; }

  # ── 3) 배포 (이미지 pull → 기동) ────────────────────────────────
  deploy_and_wait() {
    # $1 = 배포할 커밋. 그 커밋의 이미지(:sha-xxxxxxx)를 띄운다.
    # ponytail: 태그는 이 스크립트 안에서만 정해진다. 손으로 docker compose 를 돌리면 .env 의 IMAGE_TAG(기본 latest)를 쓴다.
    export IMAGE_TAG="sha-${1:0:7}"
    # .env 는 REPO_DIR 에 있어야 한다 (compose가 자동으로 읽음)
    docker compose -f "$COMPOSE" pull -q 2>/dev/null || docker compose -f "$COMPOSE" pull || return 1
    # --remove-orphans: compose 파일에서 빠진 서비스(2026-11-16 에 내린 kafka/spark 등)의 컨테이너를 정리한다
    docker compose -f "$COMPOSE" up -d --remove-orphans || return 1
    # backend 헬스가 초록(=DB까지 연결)일 때까지 대기 (최대 ~120초)
    for _ in $(seq 1 24); do
      sleep 5
      curl -s -m 5 "$HEALTH" 2>/dev/null | grep -q '"status":"ok"' && return 0
    done
    return 1
  }

  if deploy_and_wait "$REMOTE"; then
    rm -f "$FAILED_FILE"
    log "✅ 배포 완료: $(git log --oneline -1) (이미지 sha-${REMOTE:0:7})"
    exit 0
  fi

  # ── 4) 실패 시 롤백 ─────────────────────────────────────────────
  printf '%s\n' "$REMOTE" > "$FAILED_FILE"
  log "❌ 배포 후 헬스 실패 — ${LOCAL:0:7} 로 롤백 (${REMOTE:0:7} 재시도 중단)"
  git reset -q --hard "$LOCAL"
  if deploy_and_wait "$LOCAL"; then
    log "↩️  롤백 성공 — ${LOCAL:0:7} 복구됨. ${REMOTE:0:7} 은 배포되지 않았다."
  else
    log "🚨 롤백 후에도 헬스 실패 — 사람이 봐야 한다: docker compose -f $COMPOSE logs --tail=100"
  fi
  exit 1
}

main "$@"
