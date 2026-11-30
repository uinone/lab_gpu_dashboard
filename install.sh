#!/usr/bin/env bash
# 중앙 서버 설치 스크립트
#   sudo ./install.sh <이 서버의 IP>
# - 전용 계정 gpu-dash 생성
# - /etc/gpu-dashboard 에 설정, 등록 파일, 자체 서명 인증서 생성 (이미 있으면 유지)
# - systemd 서비스 등록 및 시작
# 방화벽(ufw)은 건드리지 않는다. README의 방화벽 절차를 따로 진행할 것.
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "root 권한이 필요합니다 (sudo로 실행)"; exit 1; }
IP="${1:-}"
[[ -n "$IP" ]] || { echo "사용법: sudo $0 <이 서버의 IP>"; exit 1; }

REPO="$(cd "$(dirname "$0")" && pwd)"
case "$REPO" in
    /home/*|/root/*)
        echo "서비스가 ProtectHome=true 로 실행되므로 저장소를 /home 밖(예: /opt/gpu-dashboard)에 clone 하세요."
        exit 1 ;;
esac

ETC=/etc/gpu-dashboard
id gpu-dash &>/dev/null || useradd --system --no-create-home --shell /usr/sbin/nologin gpu-dash
install -d -m 750 -o root -g gpu-dash "$ETC"

if [[ ! -f "$ETC/server.ini" ]]; then
    install -m 640 -o root -g gpu-dash "$REPO/server.example.ini" "$ETC/server.ini"
    echo "설정 생성: $ETC/server.ini"
fi

if [[ ! -f "$ETC/servers.json" ]]; then
    echo '{}' > "$ETC/servers.json"
    chown root:gpu-dash "$ETC/servers.json"
    chmod 640 "$ETC/servers.json"
fi

if [[ ! -f "$ETC/cert.pem" ]]; then
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
        -days 3650 -subj "/CN=gpu-dashboard" -addext "subjectAltName=IP:$IP" \
        -keyout "$ETC/key.pem" -out "$ETC/cert.pem" 2>/dev/null
    chown root:gpu-dash "$ETC/key.pem"
    chmod 640 "$ETC/key.pem"
    chmod 644 "$ETC/cert.pem"
    echo "인증서 생성: $ETC/cert.pem (IP: $IP, 10년)"
fi

sed "s#@REPO@#$REPO#g" "$REPO/systemd/gpu-dashboard.service" > /etc/systemd/system/gpu-dashboard.service
systemctl daemon-reload
systemctl enable gpu-dashboard >/dev/null
systemctl restart gpu-dashboard

sleep 1
systemctl --no-pager --lines=5 status gpu-dashboard || true
cat <<EOF

설치 완료.
  대시보드:   http://$IP:8080/
  서버 등록:  sudo python3 $REPO/gpu_server.py add-server <이름> --ip <GPU서버 IP>
  인증서:     $ETC/cert.pem  (각 GPU 서버로 복사)
  로그:       journalctl -u gpu-dashboard -f
EOF
