# kaspflow-paper 운영 가이드

미국 주식 장 마감 후 kaspflow의 저장된 분석을 읽고, LLM 전문 에이전트의 판단과 기존 판단을 두 모의 계좌에서 비교한다. SQLite에 판단 당시 입력, 모델, 근거, 의견 철회 조건, 체결, 일별 평가액을 보관한다.

## 로컬 데모

macOS 또는 Linux에서 Python 3.11 이상과 uv를 사용한다.

```sh
uv venv --python '>=3.11'
uv pip install -r requirements.txt
.venv/bin/python -m paper demo
.venv/bin/python -m paper --db demo.db serve
```

브라우저에서 [로컬 원장](http://127.0.0.1:8787)을 연다. 데모는 가상 종목, 고정 응답, 가상 시세를 사용한다. 추수감사절 다음 날 조기 폐장 후 매수 판단이 다음 월요일 시가로 체결되는 예다. 재실행하면 같은 기록을 읽는다.

## 실제 분석으로 실행

1. LLM 제공자를 고른다. 두 곳 모두 OpenAI 호환 Chat Completions와 JSON 스키마 응답 형식을 사용한다.

   | `PAPER_PROVIDER` | 키 | `PAPER_MODEL` | 무료 사용 조건 |
   |---|---|---|---|
   | `openai` (기본) | `OPENAI_API_KEY` | 생략 시 gpt-4.1-mini | 프로젝트의 [데이터 공유 프로그램](https://help.openai.com/en/articles/10306912-sharing-feedback-evaluation-and-fine-tuning-data-and-api-inputs-and-outputs-with-openai) 참여 상태와 모델별 한도를 따른다. |
   | `nvidia` | `NVIDIA_API_KEY` | 필수. build.nvidia.com의 모델 ID | 이 운영 계정의 한도는 분당 40회다. 판단 하나에 기본 5회, 수정 시 최대 7회를 호출한다. |

   NVIDIA 후보 모델을 2026-12-04에 이전 3회 호출 방식의 `check-llm`으로 확인한 결과는 아래와 같다. 아래 시간은 현재 5~7회 호출 방식의 측정값이 아니다. 호스팅 상태와 응답 시간은 수시로 바뀌므로 모델을 바꾸기 전에 다시 확인한다.

   | 모델 | 결과 | 세 역할 소요 |
   |---|---|---|
   | `nvidia/nemotron-3-ultra-550b-a55b` | 통과 | 약 45초 |
   | `z-ai/glm-5.3-flash` | 통과. 답마다 추론 토큰을 2,000개 이상 쓴다 | 약 3분 |
   | `moonshotai/kimi-k3.1-pro` | 미확인. 반복해서 HTTP 503 응답 | — |

   각 역할의 응답 스키마는 인용 가능한 지표 키만 `evidence` 값으로 허용한다. 그래서 스키마를 강제하는 모델은 `facts.ROE = "18%"` 같은 서술 대신 정확한 키를 낸다. 스키마를 강제하지 않는 모델이 틀린 키를 내면 근거 검증에서 걸린다. 어느 제공자든 응답이 스키마나 근거 검증을 통과하지 못하면 원장에 기록하기 전에 중단한다. 요청당 최대 응답 토큰(`PAPER_MAX_TOKENS`)은 OpenAI 600, NVIDIA 8,192가 기본이다. NVIDIA에서는 추론 토큰도 이 한도에 포함된다. 응답 대기 시간(`PAPER_TIMEOUT_S`)은 OpenAI 60초, NVIDIA 200초가 기본이다. 일일 예산(`PAPER_DAILY_TOKENS`)의 기본값 50,000과 명시적인 환경 변수는 유지한다. 호출 증가에 맞춰 운영 예산을 별도로 조정해야 하며, 분당 호출 한도와 일일 토큰 예산은 서로 다른 제한이다. 무료 공급처는 입력을 저장하거나 학습에 쓸 수 있다. 입력에는 kaspflow 분석 지표만 들어가고 사용자 보유 정보는 들어가지 않는다.

   `nvidia/nemotron-3-ultra-550b-a55b`에는 NVIDIA의 [공식 예제](https://build.nvidia.com/nvidia/nemotron-3-ultra-550b-a55b/modelcard)가 높은 추론 수준에 사용하는 `chat_template_kwargs={"enable_thinking": true}`를 명시한다. 중간 추론용 `medium_effort`는 켜지 않는다. 다른 모델에는 이 필드를 보내지 않는다. NVIDIA 요청은 한 프로세스의 모든 백테스트 스레드가 공유하는 제한기로 최소 1.5초 간격을 둔다. 별도 프로세스나 다른 프로젝트의 호출까지 합산하지 않으므로 같은 계정을 쓰는 작업은 별도 조율이 필요하다.

   2026-12-12에는 이 모델의 높은 추론 설정과 응답 한도 8,192로 가상 입력의 5단계 실호출이 최종 검증까지 통과했다. 이 점검은 응답 형식과 호출 연결을 확인한 것이며 실제 투자 판단의 정확도 비교는 아니다. 지표가 하나일 때 같은 키를 반복 인용하는 응답을 확인하여 스키마의 인용 수 상한을 실제 지표 수 이하로 제한했다. 중복 인용 자체를 거절하는 검사는 유지한다.

   동일한 실제 과거 입력 세 건의 변경 전후 호출 수·토큰·시간과 검증 한계는 [비교 기록](deliberation-comparison-2026-12-12.md)에 남겼다.

   2026-12-12에 `deploy/kaspflow-paper-review.conf`를 일일 서비스의 drop-in으로 설치했다. 일일 작업에만 `PAPER_DAILY_TOKENS=600000`, `PAPER_MAX_TOKENS=8192`를 적용한다. 기존 운영 일일 예산 300,000의 두 배이며, `.env`의 비밀값은 수정하지 않았다. 이 두 값은 서비스의 `EnvironmentFile`보다 뒤에서 `/usr/bin/env`로 적용된다. 수동 CLI와 별도 백테스트의 환경 변수는 그대로다. 제거 후 `systemctl daemon-reload`하면 기존 서비스 설정으로 돌아간다.

   환경 변수 대신 저장소 루트의 `.env`에 `NVIDIA_API_KEY=값`처럼 한 줄씩 저장하고 권한을 600으로 제한해도 된다. `PAPER_PROVIDER`, `PAPER_MODEL`, `PAPER_MAX_TOKENS`, `PAPER_TIMEOUT_S`, `PAPER_DAILY_TOKENS`도 같은 파일에 둘 수 있다. 판단을 생성하는 `decide`와 `check-llm`이 이 파일을 읽으며 환경 변수 설정이 우선한다. 기존 `PAPER_MAX_TOKENS` 설정이 있으면 새 기본값보다 우선하므로 추론 여유를 늘리려면 해당 값도 조정한다. 데모, 정산과 웹 조회에는 키가 필요 없다. 실제 판단 전에 아래 명령으로 선택한 모델이 반론과 검증을 포함한 전체 응답 형식을 지키는지 가상 입력으로 확인한다.

   ```sh
   PAPER_PROVIDER=nvidia PAPER_MODEL=nvidia/nemotron-3-ultra-550b-a55b .venv/bin/python -m paper check-llm
   ```

2. kaspflow에서 원하는 종목과 기간으로 장 마감 후 분석을 실행하거나 기존 관심 종목 자동 분석을 사용한다. 가장 최근 분석의 판단 기간(short 1개월, mid 3개월, long 1년)을 그대로 따른다.
3. 아래 명령으로 가장 최근 분석을 가져온다. 원격 kaspflow를 사용할 때는 `KASPFLOW_URL`을 해당 서버의 API 주소로 지정한다. 직접 지정하려면 `decide --run-id UUID` 또는 `decide --file run.json`을 사용한다. 파일은 GET /runs/{run_id}의 응답 형식이다.

```sh
export KASPFLOW_URL=http://localhost:8501/api
export PAPER_MODEL=gpt-4.1-mini
export PAPER_DAILY_TOKENS=50000
.venv/bin/python -m paper decide --symbol MSFT
```

4. 다음 정규장이 마감된 뒤 아래 명령으로 시가 체결과 종가 평가를 반영한다. 이후 매 거래일 마감 뒤 `settle`을 먼저 실행하고 새 분석이 준비되면 `decide`를 실행한다. 누락된 평가일은 순서대로 따라잡는다. 두 명령은 스케줄러에서도 같은 작업 디렉터리, DB, 환경 변수를 사용한다.

```sh
.venv/bin/python -m paper settle
.venv/bin/python -m paper serve
.venv/bin/python -m paper report   # 별도 터미널, JSON 전체 기록
```

기록이나 정산을 멈춰야 할 때(모델 응답 이상, 시세 확인 필요 등)는 정지 명령을 쓴다. 정지 중에는 `decide`, `settle`, `demo`가 원장에 쓰지 않고 중단하며 대시보드 상단에 사유가 표시된다. 스케줄러가 명령을 계속 실행해도 같은 원장 검사를 거친다. 정지와 재개 이력은 `events` 테이블에 남는다. 재개 후 `settle`은 정지 기간의 거래일을 순서대로 따라잡으며, 정지 전에 기록된 판단은 원래 체결 예정일 시가로 체결된다.

```sh
.venv/bin/python -m paper halt --reason "모델 응답 점검"
.venv/bin/python -m paper resume
```

웹에서 보려면 원장을 정적 HTML로 내보내 Vercel 프로젝트 `kaspflow-paper`에 올린다. 공개 주소는 https://kaspflow-paper.vercel.app 이고 검색 노출은 막혀 있다(`noindex`). 화면은 내보낸 시각의 원장이며 하단에 그 시각이 표시된다. `settle`이나 `decide` 뒤에 다시 내보내고 올려야 갱신된다. 원장 DB와 API 키는 올라가지 않는다. 운영 서버(oracle_vm)에서는 `kaspflow-paper-daily.timer`가 매일 08:00 KST에 `deploy/daily.sh`로 정산, 관심 종목 판단(`decide --watchlist`), 내보내기, 배포를 차례로 실행한다. 서버 배포는 `kaspflow-paper` 프로젝트 전용 토큰으로 Vercel REST API를 호출한다(`deploy/publish.py`). 토큰은 `deploy/set-vercel-token.sh`로 저장한다.

운영 작업의 `export --history`는 종목별 첫 판단 이전 최대 60거래일의 Yahoo Finance 종가를 받아 차트에 연결한다. 차트 점선이 첫 판단일이다. 이전 종가는 화면용으로 따로 저장하고 모의 체결·채점에는 사용하지 않는다. 역할별 판단 근거에는 짧은 요약과 대표 지표를 먼저 표시한다. 원문과 철회 조건은 상세에서 펼칠 수 있다.

차트에서 날짜를 선택하거나 조회 거래일 슬라이더를 움직이면 종가, 20일·50일 이동평균, RSI(14), MACD 히스토그램을 같은 날짜 기준으로 본다. 확대·축소는 선택 날짜를 중심으로 적용한다. 차트 지표는 화면에 보이는 일봉 종가에서 계산한다. 체결 마커를 선택하면 체결일로 이동하고, 옆에 판단일과 당시 kaspflow가 저장한 기술 지표가 표시된다.

전체 종목 화면은 종목별 최근 판단과 보유·체결 상태를 표시한다. 종목 상세에서 청산 거래의 양쪽 체결을 차트와 판단 패널에 표시한다. 모의 체결 목록의 날짜 필터는 청산 거래에는 청산일, 보유 중인 거래에는 매수일을 적용한다.

운영 일일 작업은 마지막으로 마감한 미국 정규장을 처리 대상으로 기록한다. 완료, 재사용, 분석 누락, 실패, 대기를 구분한다. 해당 거래일의 분석이 없으면 종목의 이전 판단을 새로 기록하지 않는다. 상세 화면은 신호가 바뀐 날의 이전·새 근거와 공통 지표 변화를 비교한다. 이전 철회 조건은 검토용 문장으로 표시한다.

통합 후 kaspflow 저장소의 CI가 PR과 `main` 푸시에서 모의투자 테스트를 실행한다. 운영 전환과 동기화 방식은 [통합 운영 가이드](integration.md)를 따른다. 서버의 DB와 `.env`는 `src` 밖에 둔다. 기존 Vercel 주소는 계속 갱신한다.

```sh
.venv/bin/python -m paper export            # site/index.html, 종목별 site/MSFT.html
vercel deploy site --prod --yes --project kaspflow-paper
```

### 저장된 분석 재생 백테스트

kaspflow는 장 마감 뒤 분석을 그때 입력 그대로 저장한다. `backtest`는 이 분석을 종목별로 오래된 순서대로 받아 지금 설정된 모델의 세 역할에 다시 판단시키고, 별도 원장(기본 `backtest.db`)에 기록한 뒤 정산한다. 판단 시각은 각 분석의 완료 시각으로 두므로 운영 판단과 같은 장 마감부터 다음 개장 전까지의 조건을 통과해야 한다. 장중에 만든 분석, 확정되지 않은 일봉, 형식이 맞지 않는 옛 분석은 건너뛰고 사유를 출력한다. 같은 거래일에 분석이 여럿이면 처음 것만 쓴다. 체결, 비용, 신규 매수 한도, 성적표는 운영 원장과 같다.

입력에 나중 정보는 없지만 판단은 지금 모델이 내린 것이다. 모델 학습 시점 이전 기간을 재생하면 모델이 결과를 알고 있을 수 있다. kaspflow 2세대 분석은 2026-11-17부터 저장돼 있어 기간이 짧고, 판단 기간(mid 63거래일)이 끝나지 않은 의견은 성적표에서 대기로 남는다.

```sh
PAPER_DAILY_TOKENS=3000000 .venv/bin/python -m paper backtest --workers 2   # 관심 종목 전체
.venv/bin/python -m paper backtest --symbol MSFT --symbol NVDA
```

재실행하면 이미 기록한 판단은 재사용하고 빠진 분석만 판단한다. 재사용, 신규, 실패 건수를 따로 출력한다. 모델이나 입력 버전을 바꿔 비교하려면 새 `--db` 경로를 지정한다. 나중에 빠진 과거 판단을 채워도 이미 완료된 판단의 입력을 다시 쓰지 않으므로, 보완된 이력 전체를 반영한 결과가 필요할 때도 새 원장에서 재생한다.

같은 모델·종목으로 `backtest --input-policy full`과 `backtest --input-policy core`를 별도 원장에서 재생한다. 같은 모델, 분석 ID, 입력 버전, 진입 한도, 일봉과 정산 거래일을 가진 원장만 `export --compare FULL_DB CORE_DB`에 넘길 수 있다. 앞은 전체 지표 원장, 뒤는 핵심 지표 원장이다. 운영 일일 작업은 두 파일을 각각 `comparison-full.db`와 `comparison-core.db`로 두면 공개 백테스트에 비교표를 싣는다.

비교표에는 재생 종목·분석일·정산 종료일과 함께 청산·보유 건수, 평균 청산 수익률, 개별 계좌의 최대 낙폭과 판단당 기록 토큰을 표시한다. 미보유 상태에서 관망한 판단은 별도 표에서 전망 기간 종료 시점의 SPY 대비 종목 수익률로 정리한다.

빠졌던 판단이 이미 정산한 거래일에 들어갈 수 있으므로 재생 원장의 평가는 저장된 일봉으로 처음부터 다시 계산한다. 전체 재정산이 성공한 뒤 결과를 교체한다. 운영 원장에는 재생을 기록할 수 없다. 운영 서버에서는 `~/kaspflow-paper/backtest.db`가 있으면 매일 작업이 운영 원장과 함께 `/backtest` 경로로 내보낸다.

기본 운영 원장은 작업 디렉터리의 `paper.db`다. 다른 경로는 모든 명령 앞에 `--db /path/to/ledger.db`로 지정한다. 데모는 `demo.db`를 사용한다. 웹 화면은 127.0.0.1에 바인딩된다. 종목을 선택하고 조회하면 최근 판단, 세 역할의 의견, 철회 조건, 두 계좌의 평가와 체결 내역을 볼 수 있다. 새로고침은 최신 원장을 읽으며 모델 호출과 정산은 각각 `decide`와 `settle`이 담당한다.

## 데이터와 판단

기술·전략 분석가는 추세 지표와 워크포워드 검증을 통과한 전략, 시장 위험을 읽는다. 재무·이벤트 분석가는 가치평가, 컨센서스, 재무 지표와 분류된 뉴스 집계를 읽는다. 위원장은 두 의견과 각 근거를 검토해 기간별 의견을 결정한다. 입력에는 기존 종합 판단, 투자 대가 패널, 사용자 보유 정보가 들어가지 않는다. 각 역할은 판단에 쓴 지표를 `technical.rsi14`, `facts.ROE`처럼 개별 키로 인용한다. 빈 값과 유한하지 않은 수치는 제외하고 0과 거짓은 보존한다. 담당 지표가 없는 분석가는 기권으로 표시하고 위원장에게 전달하는 표에서 제외한다. 모든 역할에 자료가 없으면 최종 행동은 관망이다. 기술·재무 의견이 매수와 매도로 갈리면 위원장은 양측이 실제 인용한 지표를 하나씩 포함해야 한다. 대시보드에서 인용한 값은 원장에 저장된 판단 당시 값이다. 호출 실패나 잘못된 응답이 생기면 원장에 주문을 만들기 전에 중단한다. 기술·재무 입력과 기존 판단은 kaspflow가 사용한 데이터 제공자의 품질과 갱신 시차를 따른다.

2026-12-12부터 두 분석가 뒤에 반론 검토자를 호출한다. 반론 검토자는 동일한 선별 원자료를 대조해 누락한 반대 근거, 수치와 설명의 불일치, 과도한 확신을 지적한다. 위원회는 두 의견과 반론을 함께 평가한다. 별도 최종 검증 호출은 위원회 판단의 수치·단위·방향, 인용과 설명의 일치, 반론 처리와 철회 조건을 확인하고 `approved`, `reason`, `evidence`를 반환한다. 거절되면 위원회가 한 번 수정하고 다시 검증한다. 재검증도 거절되면 판단을 저장하지 않는다. 자료가 있는 분석가가 한 명이면 해당 분석가와 후속 단계만 호출하고, 모두 기권하면 추가 호출 없이 관망한다.

정상 경로는 5회, 수정 경로는 최대 7회이며 같은 모델의 독립 요청으로 역할을 나눈다. 검증은 추가적인 오류 탐지 단계이며 사실성이나 수익률 향상을 보장하지 않는다. 원자료 자체가 잘못되면 같은 모델의 여러 역할이 같은 오류를 공유할 수 있다. 반론, 위원회 초안과 검증 이력은 `snapshot.deliberation`에 저장하고 판단 상세의 `반론과 최종 검증`에서 표시한다. 기존 세 역할의 채점은 유지한다. 입력 버전은 3이며, 이전 버전의 운영 판단은 재사용하고 이전 재생 DB를 이어서 판단할 때는 새 경로가 필요하다.

미국 정규장 달력(XNYS)과 확정 일봉만 사용한다. 분석 완료 시각과 에이전트 판단 완료 시각 모두 해당 정규장 마감 이후, 다음 개장 전이어야 한다. 같은 종목·기간·거래일에는 첫 판단 하나만 기록한다. 재시도 시 완료된 판단은 그대로 반환한다.

기술·전략에는 전망 기간의 수익률과 추세·위험 지표, 우선순위가 높은 검증 전략 최대 두 개를 전달한다. 재무·이벤트에는 수익성·성장·가치평가의 핵심 항목을 전달하고, 뉴스 신뢰도가 0.5 이상이면 감성 집계를 보조 근거로 추가한다. 최대 5일의 원장 이력에서 현재 지표와 비교할 수 있는 첫날과 최근일을 고른다. 반론·종합·최종 검증에는 두 분석가의 인용 근거, 두 역할의 현재 선별 지표 전체와 과거 종합 의견을 전달한다. 전체 입력 비교 모드에서는 이 단계들도 전체 원자료를 받는다.

모델은 핵심 이유 한 문장과 철회 조건 하나를 작성한다. 인용은 중요도순으로 최대 세 개이며 첫 번째는 현재 지표여야 한다. `decision_evidence`는 판단 및 역할별로 전달한 키·값·입력 순서와 인용 순위를 저장한다. 전체 스냅샷도 함께 보관한다. 체결 결과와 이후 수익률은 모델 입력에서 제외한다.

OpenAI의 기본 모델은 gpt-4.1-mini다. 판단 기록의 모델 이름에는 OpenAI 외 제공자의 이름이 `nvidia:모델ID`처럼 붙는다. DB별 UTC 일일 예산은 요청 직전에 입력 크기와 최대 응답량을 보수적으로 예약하고 실제 응답의 토큰 사용량으로 정산한다. 통신 결과가 불명확하거나 응답에 사용량이 없으면 예약량을 유지한다. 계정 전체 사용량과 무료 잔여량은 각 제공자의 대시보드에서 확인한다. 로컬 예산은 이 DB의 요청에만 적용된다.

## 체결 및 성과 계산

- 종목·기간마다 에이전트 원장과 kaspflow 기준 원장을 각각 USD 10,000으로 시작한다. 종목 간 자금을 공유하지 않는다.
- 매수 의견이 나오면 미보유 계좌의 현금에 신규 진입 한도를 적용해 정수 주를 산다. 새 판단의 한도는 10%와 (3% ÷ 최근 1년 연환산 변동성) 중 작은 값이며 0.01%p 단위로 내림한다. 유효한 양의 변동성이 없으면 신규 매수 한도는 0%다. 두 계좌 모두 판단 시 저장한 한도를 쓰며, 도입 전 판단의 한도는 10%다. 3%는 단일 종목 계좌의 모의실험 설정이며 실제 손실 한도가 아니다. 보유 중 추가 매수는 건너뛰고 매도 의견에는 전량 청산한다. 관망은 보유 상태를 유지한다.
- 다음 정규 거래일 Yahoo Finance 시가에 매수·매도 방향으로 각각 5bp의 슬리피지를 반영한다. 체결 대금의 5bp를 수수료로 반영하고 USD 센트로 정산한다. 거래가 없는 날도 종가로 평가한다.
- 단순 가격 수익률, 일별 최대 낙폭, 초기 자본 대비 누적 거래대금을 표시한다. 배당·세금은 제외한다. 보유 중 분할이 확인되면 해당 종목의 평가를 중단한다. 정산에 쓴 일봉은 `bars` 테이블에 처음 받은 값으로 보관한다. 사후 수정된 Yahoo 시세는 이전에 저장된 원장과 차이가 날 수 있다.
- 계좌 표에는 같은 기간 SPY 가격 수익률(첫 평가일 시가부터 최근 종가까지, 비용 제외)을 함께 표시한다. 계좌는 신규 매수 한도까지만 투자하므로 같은 노출끼리의 비교가 아니라 시장 흐름을 참고하기 위한 값이다. `settle`은 평가할 거래일의 SPY 일봉이 없으면 중단한다.
- 백테스트 첫 표는 종목·기간·전략별로 매수 체결을 이후 전량 매도 체결과 짝짓는다. 청산 순수익률은 수수료 차감 후 매도 대금에서 수수료 포함 매수 원가를 뺀 뒤, 매수 원가로 나눈 값이다. 체결가는 슬리피지를 반영한다. 아직 매도하지 않은 거래는 보유 중으로 표시한다.
- 백테스트는 매수와 청산의 핵심 근거를 거래 행에 붙인다. 매수 시 첫 근거를 기준으로 전망 기간·모델·입력 버전별 청산 건수와 평균 순수익률을 제공한다. 지표 후보를 평가하려면 같은 모델과 종목·기간·비용으로 별도 원장에서 입력 정책만 바꿔 재생한 뒤, 이후 운영 기간에서도 결과를 확인한다.

### 역할별 성적표

기술·전략, 재무·이벤트, 위원장, 기존 kaspflow 판단을 판단 기간마다 따로 채점한다. 각 의견은 체결 예정일 시가에서 시작해 분석일로부터 short 21, mid 63, long 252 거래일 뒤 종가에서 끝나는 구간의 종목 수익률에서 같은 구간 SPY 수익률을 뺀 값으로 평가한다. 매수는 초과수익이 양수일 때, 매도는 음수일 때 적중이며 0은 실패로 센다. 관망은 채점 수에만 포함한다. 표에는 채점 수, 방향 의견 수, 적중률, 적중 시 평균 초과수익 크기를 실패 시 평균 크기로 나눈 값, 방향을 반영한 평균 초과수익, 기권 수, 판단 기간이 끝나지 않은 대기 수가 표시된다. 표본 수가 적으면 적중률은 우연과 구별되지 않는다. 같은 종목의 판단 기간이 겹치면 결과가 서로 독립적이지 않다. 성적표는 전체 종목 기준이다. 이 기능을 도입하기 전에 정산한 원장은 다음 `settle`이 첫 체결 예정일부터 빠진 일봉을 받아 채운다.

각 판단의 체결 예정일 옆에 두 원장의 정산 상태가 표시된다. 정산 전에는 대기, 정산 후에는 실제 체결 수량과 가격 또는 미체결 사유(관망, 이미 보유, 보유 수량 없음, 배정액 1주 미만)를 확인할 수 있다. 기존 원장도 이미 저장된 평가 내역에서 상태를 계산한다.

## 검증

```sh
.venv/bin/python -m unittest discover -s tests -v
```

## 참고한 프로젝트

아래 링크는 검토한 커밋에 고정되어 있다.

| 프로젝트 | 확인한 구현 | kaspflow-paper에 반영한 판단 |
|---|---|---|
| TradingAgents | [인용 처리](https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/src/contracts/citations.ts)는 출처 ID를 결과와 연결하고, [관측 기간 정산](https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/src/engine/settlement.ts)은 종목과 기준 지수 양쪽의 확정 종가를 요구한다. | 각 역할에 전달한 개별 지표만 인용할 수 있다. 반대 의견을 조정한 위원장의 판단에서도 양쪽 지표의 당시 값을 확인할 수 있다. 여기서 비교 대상은 기존 kaspflow 전략이다. |
| QuantDinger | [가상 계좌 테스트](https://github.com/OpenByteInc/QuantDinger/blob/08da2f48bcc63e82d22f8a1c95fee007ef9318e4/backend_api_python/tests/test_signal_virtual_account.py)는 휴장 중 주문 보류, 재개장 후 체결, 미보유 포지션 청산, 수수료를 따로 검사한다. [비교 지표](https://github.com/OpenByteInc/QuantDinger/blob/08da2f48bcc63e82d22f8a1c95fee007ef9318e4/backend_api_python/app/services/backtest/metrics.py)는 같은 구간에 두 수익률을 정렬한다. | 신호와 체결을 분리하고 같은 거래일 두 원장의 결과를 표시한다. 신호가 있어도 보유량과 정수 주 제약으로 체결되지 않은 이유를 확인할 수 있다. |
| OpenStock | [알림 작업](https://github.com/Open-Dev-Society/OpenStock/blob/bb7dd20950f81db3777f009e003012abce21ab44/lib/inngest/functions.ts)은 활성 알림을 종목별로 묶어 시세를 조회한다. [테스트](https://github.com/Open-Dev-Society/OpenStock/blob/bb7dd20950f81db3777f009e003012abce21ab44/__tests__/alert-checker.test.ts)는 가격이 기준선을 넘은 사건과 현재 기준선 위에 있는 상태를 구분한다. | 현재 원장은 종목·기간·거래일별로 첫 판단을 기록한다. 다종목 알림을 도입한다면 시세 조회를 공유할 수 있지만, 이번 장 마감 후 판단에는 별도 알림 작업이 필요하지 않다. |
| daily_stock_analysis | [신호 평가](https://github.com/ZhuLinsen/daily_stock_analysis/blob/603c6efd8cca3cac45d2a52d2522779000ec1b10/src/core/backtest_engine.py)는 진입가 오류와 관측 일수 부족을 별도로 기록한다. [품질 판정](https://github.com/ZhuLinsen/daily_stock_analysis/blob/603c6efd8cca3cac45d2a52d2522779000ec1b10/src/services/decision_signal_data_quality.py)은 명시된 상태값을 읽고 품질 정보가 없으면 unknown을 유지한다. | 값이 비어 있는 위험·전략 데이터가 매수 근거로 인용되는 경로를 닫았다. 자료가 없는 역할의 관망 사유를 저장한다. 값이 있다는 사실만으로 그 출처의 정확성이나 최신성을 보증할 수는 없다. |
| public-api-lists | [카탈로그 생성](https://github.com/public-api-lists/public-api-lists/blob/6491e2fb2bc32dc7955b95ef6f64001d1b0db764/.github/scripts/build_api.py)은 README에서 인증·HTTPS·CORS 등의 메타데이터를 추출한다. [링크 검사](https://github.com/public-api-lists/public-api-lists/blob/6491e2fb2bc32dc7955b95ef6f64001d1b0db764/.github/scripts/check_all_links.py)는 URL의 HTTP 응답을 확인한다. | 공급처 후보를 찾는 자료로 사용한다. 가격 조정 방식이나 일봉 확정 시점을 검증하는 기능이 없어 카탈로그 항목을 자동 대체 시세로 연결하지 않았다. |
| 한국투자증권 open-trading-api | [해외 일봉](https://github.com/koreainvestment/open-trading-api/blob/f098dc73cd418042d74f3c09c8dc6b80ee50f6a0/examples_llm/overseas_stock/dailyprice/dailyprice.py)은 거래소·조회일·수정주가 여부를 받는다. [체결 조회](https://github.com/koreainvestment/open-trading-api/blob/f098dc73cd418042d74f3c09c8dc6b80ee50f6a0/examples_llm/overseas_stock/inquire_ccnl/inquire_ccnl.py)는 모의·실전 거래 ID와 연속 조회 키를 구분한다. | 로컬 시가 체결과 증권사 체결은 가격 출처와 체결 근거가 다르다. 현재 화면과 보고서는 기존 Yahoo 일봉으로 정산한 로컬 체결을 표시한다. |
| ai-hedge-fund | [위험 한도](https://github.com/virattt/ai-hedge-fund/blob/5c553b5222044f6a5527bd377b4104c50ee0ad28/hedge_fund/risk/limits.py)는 목표 비중을 계산한 뒤 변동성 예산을 넘으면 축소한다. [의견 결합](https://github.com/virattt/ai-hedge-fund/blob/5c553b5222044f6a5527bd377b4104c50ee0ad28/hedge_fund/portfolio/construction.py)은 기권을 투표에서 제외한다. | 단일 종목 계좌의 신규 매수에 변동성 한도를 적용하고 양쪽 원장에 같은 규칙을 쓴다. 자료 부족 기권은 위원장에게 따로 알린다. |
| ai-hedge-fund | [분석가 성적표](https://github.com/virattt/ai-hedge-fund/blob/5c553b5222044f6a5527bd377b4104c50ee0ad28/hedge_fund/scorecard/analysts.py)는 각 의견을 그 모델이 선언한 기간 뒤 벤치마크 대비 초과수익으로 채점하고 적중률과 slugging, 기권·대기 수를 함께 센다. [원장 정지 스위치](https://github.com/virattt/ai-hedge-fund/blob/5c553b5222044f6a5527bd377b4104c50ee0ad28/hedge_fund/paper/ledger.py)는 엔진이 먼저 확인하므로 어떤 실행 경로도 우회할 수 없다. | 네 판단 주체를 kaspflow 판단 기간으로 SPY 대비 채점한다. 원장 테이블에 정지 상태를 두고 기록·정산 함수가 직접 확인한다. 종목 간 순위 상관(IC)은 같은 날 세 종목 이상의 판단이 필요해 단일 종목 위주의 현재 원장에는 넣지 않았다. |
