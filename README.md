# GPU 에이전트 (`agent` 브랜치)

각 GPU 서버에서 몇 초마다 `nvidia-smi`로 상태를 읽어 중앙 서버로 보냅니다.

- Python 3.7 이상, 표준 라이브러리만 사용 (pip 설치 불필요)
- 밖으로 나가는 HTTPS 연결만 사용하며, 열어두는 포트는 없습니다
- 전용 계정 `gpu-agent`로 실행하고 systemd로 권한을 제한합니다 (root 아님)

## 보내는 데이터

| 보냄 | 보내지 않음 |
|---|---|
| GPU 번호, 이름, 사용률, 메모리 사용/전체, 온도 | 명령줄 인자 |
| GPU를 쓰는 프로세스의 PID, 실행 파일 경로(예: `/opt/conda/bin/python`), GPU 메모리 | 사용자명, 호스트명 |

보내는 내용을 직접 확인하려면 다음을 실행합니다.

```bash
python3 gpu_agent.py --dry-run
```

## 설치

1. 중앙 서버에서 이 GPU 서버를 등록하고 토큰을 발급받습니다. 토큰은 한 번만 표시됩니다.
   ```bash
   sudo python3 /opt/gpu-dashboard/gpu_server.py add-server gpu01 --ip <이 GPU 서버 IP>
   ```
2. 중앙 서버의 `/etc/gpu-dashboard/cert.pem`을 이 서버로 복사합니다(예: `~/central.crt`).
3. 저장소를 받아 설치합니다. 토큰은 설치 중에 입력합니다.
   ```bash
   sudo git clone -b agent --single-branch <저장소 URL> /opt/gpu-agent
   sudo /opt/gpu-agent/install.sh --url https://<중앙서버IP>:8443/api/report --cert ~/central.crt
   ```
4. 로그를 확인합니다.
   ```bash
   journalctl -u gpu-agent -f
   ```

`/home` 아래에 clone하면 서비스가 실행되지 않습니다(`ProtectHome=true`). `/opt/gpu-agent`처럼 `/home` 밖에 두세요.

## 업데이트

```bash
sudo git -C /opt/gpu-agent pull && sudo systemctl restart gpu-agent
```

## 토큰 교체

중앙 서버에서 `rotate-token`으로 새 토큰을 받은 뒤, `/etc/gpu-agent/agent.ini`의 `token`을 바꾸고 `sudo systemctl restart gpu-agent`를 실행합니다.

## 알려진 제한

- **Docker 컨테이너 안의 프로세스**는 PID 네임스페이스 때문에 호스트의 `nvidia-smi`에 보이지 않을 수 있습니다. 이 경우 GPU 메모리와 사용률은 표시되지만 프로세스 목록은 비어 있습니다.
- 다른 사용자의 `/proc/<pid>/exe`는 일반 계정으로 읽을 수 없습니다. 이때는 `nvidia-smi`가 알려준 프로세스 이름을 대신 사용합니다. 이름에 공백이 있으면 첫 토큰만 사용하므로, 인자는 보내지 않습니다.
