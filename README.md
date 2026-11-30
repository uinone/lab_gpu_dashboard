# 랩실 GPU 모니터링 대시보드

랩실 GPU 서버들의 사용 현황(GPU별 사용률/메모리, 실행 중인 프로그램 경로)을 한 페이지에서 확인합니다.

## 브랜치 구성

| 브랜치 | 내용 | 설치 위치 |
|---|---|---|
| `main` | 이 안내 | - |
| `server` | 중앙 서버 (수신 포트 + 조회 포트) | 중앙 서버 1대 |
| `agent` | GPU 상태를 읽어 중앙 서버로 보내는 에이전트 | 각 GPU 서버 |

각 브랜치는 서로 독립적입니다. 필요한 브랜치만 받으면 됩니다.

```bash
# 중앙 서버
sudo git clone -b server --single-branch <저장소 URL> /opt/gpu-dashboard

# 각 GPU 서버
sudo git clone -b agent --single-branch <저장소 URL> /opt/gpu-agent
```

업데이트:

```bash
sudo git -C /opt/gpu-dashboard pull && sudo systemctl restart gpu-dashboard   # 중앙 서버
sudo git -C /opt/gpu-agent pull && sudo systemctl restart gpu-agent           # GPU 서버
```

자세한 설치 방법은 각 브랜치의 README를 참고하세요.
