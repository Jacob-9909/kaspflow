# Nemotron 판단 검증 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 기존 판단을 반론 검토와 최종 검증으로 보완한다.

**Architecture:** `paper/agents.py`에서 판단과 검증을 소유한다. 검증 이력은 기존 snapshot에 저장하여 DB 스키마와 세 역할의 채점 계약을 유지한다.

**Tech Stack:** Python 표준 라이브러리, unittest, 기존 SQLite 원장.

**Spec:** `docs/superpowers/specs/2026-12-12-deliberation-review-design.md`

## Global Constraints

- Nemotron 유지, 기본 5회·최대 7회, 재검증 거절 시 원장 저장 금지.
- NVIDIA 요청 간격 최소 1.5초, 기본 응답 한도 8,192토큰.
- 기존 일일 예산, 기권, 시간 제한, 양측 인용, 정산 계약 유지.
- 최초 구현에서는 커밋·푸시·운영 배포를 제외했으나, 후속 사용자 요청으로 이 세 작업과 운영 예산 조정을 진행한다. OpenAI 키를 비교 실험에 쓰지 않는다.

## Review Focus

- 검증기가 불리언 대신 문자열을 반환하면 저장을 거절한다.
- 이전 날짜의 지표만 인용하거나 알려지지 않은 키를 인용하면 거절한다.
- 수정본에서도 양측 인용 규칙을 적용한다.
- 원자료가 없으면 추가 LLM 호출을 하지 않는다.
- 과거 원장은 검증 이력 없이 그대로 표시할 수 있어야 한다.

### Task 1: 판단·검증과 호출 계약

**Files:** `paper/agents.py`, `paper/__main__.py`, `paper/demo.py`, `paper/ledger.py`, `tests/test_deliberation.py`, `tests/test_paper.py`.

**Interfaces:** `deliberate(snap, ask, inputs=None)`의 반환은 기존 세 역할 의견을 유지한다. `llm_call(..., schema=SCHEMA)`가 검증용 스키마도 처리한다.

- [x] 정상 5회, 수정 7회, 거절·잘못된 응답·기권·요청 간격 테스트를 작성하고 실패를 확인한다.
- [x] 반론·검증·한 번의 수정과 저장 이력, 검증용 스키마, 호출 간격을 구현한다.
- [x] CLI·재생·데모 호출자를 갱신하고 입력 버전을 3으로 변경한다.
- [x] 관련 테스트와 전체 unittest를 실행한다.

### Task 2: 검증 이력 표시와 운영 설명

**Files:** `paper/dashboard.py`, `docs/guide.md`, `tests/test_deliberation.py`.

- [x] 저장된 반론·검증 결과의 표시 및 HTML 이스케이프 테스트를 작성하고 실패를 확인한다.
- [x] 기존 상세 화면 패턴으로 검증 이력을 표시하고 운영 가이드를 갱신한다.
- [x] 전체 테스트와 임시 DB의 데모·정적 내보내기를 실행한다.
- [x] 실제 Nemotron 가상 입력 5단계의 최종 검증 통과를 확인한다.

### Task 3: 후속 운영 반영과 비교

- [x] 같은 과거 입력 세 건의 변경 전후 호출과 동일 기준 검토 결과를 기록한다.
- [x] `deploy/kaspflow-paper-review.conf`로 일일 서비스 예산 600,000과 응답 한도 8,192를 적용한다.
- [x] 커밋·푸시 후 GitHub Actions 테스트 및 VM 배포를 확인한다.
- [x] 운영 원장을 재판단하지 않고 정적 사이트를 내보내고 Vercel에 게시한다.
- [x] 서버 상태를 재수집하고 운영 문서·위키를 갱신한다.
