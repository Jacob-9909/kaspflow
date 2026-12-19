# kaspflow

[English](README.md) | **한국어**

[![Backend CI](https://github.com/Jacob-9909/kaspflow/actions/workflows/ci-backend.yml/badge.svg)](https://github.com/Jacob-9909/kaspflow/actions/workflows/ci-backend.yml)
[![Frontend CI](https://github.com/Jacob-9909/kaspflow/actions/workflows/ci-frontend.yml/badge.svg)](https://github.com/Jacob-9909/kaspflow/actions/workflows/ci-frontend.yml)

미국 주식의 매수·관망·매도를 판단하는 검증기입니다. 종목을 고르고 버튼을 누르면 기술적 분석, 통계 검증을 거친 전략 백테스트, 몬테카를로 시뮬레이션, 가치평가, 뉴스 감성, 투자 대가 6인의 체크리스트를 한 번에 돌려 기간별(1개월, 3개월, 1년) 판단을 냅니다.

- 데모: https://bit-kaspflow.duckdns.org (결과 보기는 공개, 실행은 비밀번호 필요)
- 모의투자: 대시보드의 **모의투자**에서 규칙 기반 판단과 AI 판단의 가상 계좌를 비교합니다. 주소는 https://bit-kaspflow.duckdns.org/paper/ 와 [백테스트](https://bit-kaspflow.duckdns.org/paper/backtest/)입니다. 예전 `kaspflow-paper.vercel.app` 주소는 이곳으로 넘어옵니다.

```
Yahoo Finance ─┐                                   ┌─ 기간별 판단 (계량 엔진, 재현 가능)
Google News  ──┼─▶ FastAPI 파이프라인 (8단계) ─────┤
NVIDIA NIM   ──┘     PostgreSQL 캐시 + 실행 기록    └─ React 대시보드 (SSE 진행, 차트)
```

## 트레이딩 데스크

로그인하면 종목 발굴, 전략 연구실, 보유 원장, 가격 알림을 사용합니다.

- 나스닥100·S&P500의 현재 구성 종목을 일봉으로 검색합니다. 보유·관심 종목은 장중 5분봉을 확인합니다.
- 기본 전략과 등록된 Python 전략을 복제하거나 조건식을 작성하고, 여러 종목을 한 현금 잔고에서 검증합니다. 매수·매도 체결과 비용 차감 손익을 차트에서 복기합니다.
- 검증된 일봉 전략을 가상 계좌에 등록합니다. 실전 원장에서는 보유량, 체결, 투자 가설과 매매일지를 직접 기록합니다.
- 진입가, 손절가, 목표가 알림을 설정하고 계획 수량을 계산합니다. 휴대폰 알림은 알림 센터에서 ntfy 구독을 활성화해야 합니다.

- SEC EDGAR Companyfacts로 공시 시점별 매출·희석 EPS 성장률, 순이익 및 순이익률을 조건식에 적용합니다. 공시 당일 값은 다음 거래일에 반영합니다.
- 분봉 검증은 저장한 정규장 5분봉에서 가격 돌파·이동평균·RSI 전략을 당일 청산 기준으로 검증합니다. 부족한 거래일은 제외하고 데이터 충족률을 표시합니다.
- 2023년 7월부터 공개 월별 지수 구성 종목을 조회하고, 직접 관측한 거래일별 목록도 검색할 수 있습니다.
- 기존 모의투자 네 원장의 PostgreSQL 조회, 해시 검증 및 SQLite 복원 파일을 제공합니다.

무료 시세는 지연·누락될 수 있습니다. 월별 지수 구성 목록은 정확한 일별 편입 이력을 보장하지 않으며, 상장폐지 주식 가격 확보에는 제약이 있습니다. 모의·일봉 포트폴리오 검증은 조정주가를 사용합니다.

## 무엇을 검증하나

- **검증된 전략 신호**: 전략 11개(midas-touch 이식 6개 + 터틀 돌파, 시계열 모멘텀, 10개월 추세 필터, RSI(2), 변동성 돌파), 파라미터 변형 30개. 워크포워드 표본 밖 성과, 타이밍 실력을 보는 몬테카를로 순열 검정, DSR(다중 검정 보정 샤프). 통과한 전략만 투표합니다.
- **시뮬레이션**: CAPM 드리프트를 쓴 블록 부트스트랩 가격 경로 2,000개, 손절·목표 도달 확률, 비중, 과거 유사 국면.
- **가치평가·재무 품질**: FCFF DCF와 WACC x 영구성장률 민감도, 역DCF, PEG, 그레이엄, EPV, 피오트로스키 F, 알트만 Z, 애널리스트 컨센서스와 EPS 추정치 변화.
- **뉴스·투자 대가**: NIM이 최근 기사 제목을 분류하고, 버핏·그레이엄·린치·멍거·캐시 우드·드러켄밀러 체크리스트에 LLM 의견을 더합니다.
- **사후 검증**: 모든 실행을 저장하고 판단 기간이 지나면 적중 여부를 매깁니다.

판단은 코드가 계산하고 재현됩니다. LLM은 이유를 설명하지만 판단을 바꾸지 못합니다. 자세한 내용은 [docs/methodology.md](docs/methodology.md).

> 투자 권유가 아닙니다. 백테스트와 시뮬레이션은 미래 수익을 보장하지 않습니다.

## 기술 스택

- 백엔드: Python 3.12, FastAPI, pandas/numpy, yfinance, psycopg 3, PostgreSQL 17
- LLM: NVIDIA NIM (OpenAI 호환, JSON 구조화 출력)
- 프론트엔드: React, Vite, TypeScript, TradingView lightweight-charts, Pretendard
- 인프라: Docker Compose ([kiri](https://github.com/libracoder/kiri) 런타임, 맥과 VM 모두), GitHub Actions, GHCR (amd64 + arm64), Oracle Cloud ARM VM, Caddy

## 실행

```bash
cp .env.example .env          # NVIDIA_API_KEY(선택), APP_PASSWORD 채우기
docker compose up --build     # http://localhost:8501
```

테스트: `cd backend && python -m unittest discover -s tests` (`TEST_DATABASE_URL` 을 주면 PostgreSQL 테스트도 돕니다).

## 문서

- [아키텍처](docs/architecture.md) · [검증 방법론](docs/methodology.md) · [운영 점검과 보강](docs/hardening.md) · [oracle_vm 런북](infra/vm-setup.md)
- [모의투자 운영과 전환](paper-trading/docs/integration.md) · [모의투자 상세 가이드](paper-trading/docs/guide.md)
