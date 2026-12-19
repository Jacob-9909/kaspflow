# 모의투자 통합 운영

`paper-trading/`은 기존 `Jacob-9909/kaspflow-paper`의 `4916911`에서 가져온 코드다. 이전 변경 이력은 기존 저장소에 남는다. 이후 소스와 테스트의 정본은 kaspflow 저장소다.

기존 kaspflow API(`/market`, `/market/leaders`, `/watchlist`, `/runs`)와 포트 8010은 유지한다. 머니이정표는 이 API와 `https://bit-kaspflow.duckdns.org/paper/backtest/` 주소를 사용한다. 모의투자는 기존 SQLite 원장과 환경 파일을 `~/kaspflow-paper`에 유지한다. 일일 작업은 같은 원장에서 `/paper/`와 `/paper/backtest/`용 정적 스냅샷을 만든다. 일부 내보내기가 실패하면 마지막 정상 스냅샷을 유지한다.

## 옛 프로젝트 정리 (2026-12-18)

- GitHub `Jacob-9909/kaspflow-paper`는 보관(archive)했다. 배포 Secrets와 서버 `authorized_keys`의 `kaspflow-paper-github-actions` 키는 지웠다(백업 `~/.ssh/authorized_keys.bak-20261218`).
- 일일 작업은 더 이상 Vercel에 게시하지 않는다. Vercel 프로젝트 `kaspflow-paper`에는 모든 경로를 `https://bit-kaspflow.duckdns.org/paper/<같은 경로>`로 넘기는 리다이렉트만 남겼다. 이미 게시한 블로그 글의 옛 링크도 계속 열린다.
- `~/kaspflow-paper/.env`의 `VERCEL_TOKEN`은 쓰지 않는다.

## 운영 전환

1. 기존 `paper.db`, `backtest.db`, 비교 DB와 환경 파일이 보존돼 있는지 확인한다. DB를 복사하거나 덮어쓰지 않는다.
2. 이전 저장소의 배포 워크플로를 끄고 `kaspflow-paper-daily.timer`를 잠시 중지한다. 이미 시작한 일일 작업과 이전 배포가 끝났는지 확인한다. 이전 코드는 새 잠금을 사용하지 않으므로 최초 전환 중에는 두 작업을 시작하지 않는다.
3. `~/kaspflow-paper/unified-site`를 ubuntu 사용자가 쓸 수 있게 만든다. `infra/kaspflow-paper-sync.conf`를 `kaspflow-autodeploy.service.d/`에 설치하고 systemd 설정을 갱신한다. 이 설정은 기존 배포 타이머가 성공한 다음에만 모의투자 코드를 동기화한다.
4. 통합 커밋이 kaspflow에 배포되면 `sync.sh`는 `/health`의 실행 버전을 확인한다. 새 릴리스의 의존성과 전체 테스트를 확인한 다음 기존 `src` 링크를 교체하고, 기존 원장에서 새 화면을 내보낸다. DB와 환경 파일은 변경하지 않는다.
5. `/paper/`, `/paper/backtest/`, 시장 API 및 관리실을 확인하고 `kaspflow-paper-daily.timer`를 다시 시작한다. 이후 일일 작업과 동기화는 공통 잠금을 사용한다.

새 코드 배포가 실패하면 원장과 마지막 공개 스냅샷을 유지한다. 이전 릴리스는 `~/kaspflow-paper/.release.*`에 남는다. 되돌릴 때는 일일 작업이 실행 중인지 확인한 뒤 이전 `src` 링크를 복구하고 동기화 drop-in을 제거한다. kaspflow 컨테이너도 이전 이미지로 되돌릴 수 있다. 원장은 삭제하지 않는다.

## PostgreSQL 조회 이관 (2026-12-19)

기존 일일 작업은 SQLite에서 판단·정산을 수행한다. 공개 화면 내보내기 직후 `deploy/snapshot-ledgers.py`가 활성 원장 네 개를 읽기 전용으로 백업하고 전용 `legacy-snapshots/current` 링크를 교체한다. backend는 이 전용 디렉터리만 읽기 전용으로 마운트하고 기동 시 및 5분마다 최신 세대를 PostgreSQL에 반영한다.

새 데스크의 기존 원장 메뉴는 PostgreSQL에서 테이블별 원본 값·행 해시·스냅샷 해시를 조회한다. 무결성 확인은 현재 행, 원본 스냅샷과 SQLite 복원 파일을 비교한다. 이전 스냅샷의 복원 파일도 보존한다. 이관 실패 시 마지막 검증된 PostgreSQL 원장을 유지하며 운영 SQLite 원본과 신규 전략 가상 계좌는 독립적으로 지속된다.
