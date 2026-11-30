# 중앙 서버 (`server` 브랜치)

GPU 서버들이 보낸 상태를 받아 대시보드로 보여줍니다.

| 포트 | 용도 | 보호 |
|---|---|---|
| 8443 (HTTPS) | 에이전트 수신 `POST /api/report` | 방화벽(GPU 서버 IP만) + 서버별 토큰 + 등록된 IP 확인 + 빈도/크기 제한 |
| 8080 (HTTP) | 대시보드 `/`, `GET /api/status` | 방화벽(랩실 대역만), 읽기 전용 |

- Python 3.7 이상, 표준 라이브러리만 사용 (pip 설치 불필요)
- 최신 상태만 메모리에 보관하고 이력은 남기지 않습니다. 재시작하면 몇 초 안에 다시 채워집니다.
- 토큰은 `servers.json`에 SHA-256 해시로만 저장합니다.
- 마지막 수신 후 30초가 지나면 "오프라인"으로 표시합니다. 기준은 서버가 받은 시각입니다.
- 화면에 값을 넣을 때는 `textContent`만 씁니다. CSP로 인라인 스크립트도 막습니다(XSS 방지).

## 설치

```bash
sudo git clone -b server --single-branch <저장소 URL> /opt/gpu-dashboard
sudo /opt/gpu-dashboard/install.sh <중앙서버IP>
```

`/home` 아래에 clone하면 서비스가 실행되지 않습니다(`ProtectHome=true`).

## GPU 서버 등록

```bash
sudo python3 /opt/gpu-dashboard/gpu_server.py add-server gpu01 --ip <GPU서버IP>
```

- 토큰은 **한 번만** 표시됩니다. GPU 서버에서 에이전트를 설치할 때 입력하세요.
- `/etc/gpu-dashboard/cert.pem`을 GPU 서버로 복사하세요(에이전트가 이 인증서만 신뢰합니다).
- 등록 파일이 바뀌면 서버가 자동으로 다시 읽으므로 재시작할 필요가 없습니다.

| 명령 | 설명 |
|---|---|
| `add-server <이름> --ip <IP>` | 등록 + 토큰 발급 (`--ip` 반복 가능) |
| `rotate-token <이름> [--ip <IP>]` | 토큰 재발급, 이전 토큰 즉시 무효 |
| `remove-server <이름>` | 등록 해제 |
| `rename-server <기존> <새 이름>` | 이름 변경 (토큰/IP 유지, 에이전트 수정 불필요) |
| `list-servers` | 목록 |

## 방화벽 (ufw)

**SSH 허용 규칙을 반드시 먼저** 넣으세요. 그래야 ufw를 켤 때 접속이 끊기지 않습니다.

```bash
sudo ufw allow 22/tcp                                          # SSH 먼저
sudo ufw allow from <GPU서버 IP> to any port 8443 proto tcp    # GPU 서버마다 반복
sudo ufw allow from <랩실 대역> to any port 8080 proto tcp     # 예: 192.168.10.0/24
sudo ufw default deny incoming
sudo ufw enable
sudo ufw status numbered
```

랩실 대역은 접속 로그로 파악합니다(`journalctl -u gpu-dashboard`, `ss -tn`). 이 서버가 다른 서비스도 운영 중이라면 해당 포트도 허용해야 합니다.

방화벽에 더해 앱에서도 조회 대역을 제한하려면 `/etc/gpu-dashboard/server.ini`의 `allow_networks`를 설정하고 재시작합니다.

## 업데이트

```bash
sudo git -C /opt/gpu-dashboard pull && sudo systemctl restart gpu-dashboard
```

`/etc/gpu-dashboard`의 설정, 등록 정보, 인증서는 저장소 밖에 있으므로 `git pull`로 바뀌지 않습니다.

## 설정

`/etc/gpu-dashboard/server.ini` (예시는 `server.example.ini`)

- `[status] offline_after`: 오프라인 판정 시간(초)
- `[status] busy_util`, `busy_mem_mib`: 프로세스가 없어도 이 값을 넘으면 "사용 중"으로 표시
- `[ingest] min_interval`: 서버별 최소 전송 간격(초)

## 인증서 교체

`/etc/gpu-dashboard/cert.pem`과 `key.pem`을 지우고 `install.sh`를 다시 실행합니다. 그런 다음 새 `cert.pem`을 모든 GPU 서버의 `/etc/gpu-agent/central.crt`에 복사하고 에이전트를 재시작합니다.
