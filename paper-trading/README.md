# kaspflow 모의투자

미국 주식 장 마감 후 LLM 분석팀의 판단과 kaspflow의 기존 판단을 두 모의 계좌에서 비교합니다. 대시보드에서 판단 근거, 체결 내역, 계좌 수익률을 확인할 수 있습니다.

**[모의매매 대시보드](https://bit-kaspflow.duckdns.org/paper/)** · [저장된 분석 백테스트](https://bit-kaspflow.duckdns.org/paper/backtest/)

## 로컬 데모

Python 3.11 이상과 uv가 필요합니다. 데모는 가상 데이터로 실행되며 API 키가 필요 없습니다.

```sh
uv venv --python '>=3.11'
uv pip install -r requirements.txt
.venv/bin/python -m paper demo
.venv/bin/python -m paper --db demo.db serve
```

[로컬 대시보드](http://127.0.0.1:8787)를 엽니다.

실제 분석 연결, 모델 설정과 정산 규칙은 [운영 가이드](docs/guide.md), 통합 배포 절차는 [통합 운영 가이드](docs/integration.md)에 있습니다.
