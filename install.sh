#!/usr/bin/env bash
# GPU 에이전트 설치 스크립트
#   sudo ./install.sh --url https://<중앙서버IP>:8443/api/report --cert ./central.crt
# 토큰은 인자로 받지 않고 입력받는다 (셸 히스토리에 남지 않도록).
set -euo pipefail

usage() {
    echo "사용법: sudo $0 --url https://<중앙서버IP>:8443/api/report --cert <중앙서버 cert.pem 경로>"
    exit 1
}

[[ $EUID -eq 0 ]] || { echo "root 권한이 필요합니다 (sudo로 실행)"; exit 1; }

URL=""
CERT=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --url) URL="$2"; shift 2 ;;
        --cert) CERT="$2"; shift 2 ;;
        *) usage ;;
    esac
done
[[ -n "$URL" && -n "$CERT" ]] || usage
[[ "$URL" == https://* ]] || { echo "url은 https:// 로 시작해야 합니다"; exit 1; }
[[ -f "$CERT" ]] || { echo "인증서 파일이 없습니다: $CERT"; exit 1; }
command -v nvidia-smi >/dev/null || { echo "nvidia-smi를 찾을 수 없습니다"; exit 1; }

REPO="$(cd "$(dirname "$0")" && pwd)"
case "$REPO" in
    /home/*|/root/*)
        echo "서비스가 ProtectHome=true 로 실행되므로 저장소를 /home 밖(예: /opt/gpu-agent)에 clone 하세요."
        exit 1 ;;
esac

read -r -s -p "토큰 입력 (중앙 서버에서 add-server로 발급): " TOKEN
echo
[[ -n "$TOKEN" ]] || { echo "토큰이 비어 있습니다"; exit 1; }

id gpu-agent &>/dev/null || useradd --system --no-create-home --shell /usr/sbin/nologin gpu-agent

install -d -m 750 -o root -g gpu-agent /etc/gpu-agent
install -m 644 -o root -g root "$CERT" /etc/gpu-agent/central.crt

umask 027
cat > /etc/gpu-agent/agent.ini <<EOF
[agent]
url = $URL
token = $TOKEN
ca_cert = /etc/gpu-agent/central.crt
interval = 5
timeout = 10
EOF
chown root:gpu-agent /etc/gpu-agent/agent.ini
chmod 640 /etc/gpu-agent/agent.ini

sed "s#@REPO@#$REPO#g" "$REPO/systemd/gpu-agent.service" > /etc/systemd/system/gpu-agent.service
systemctl daemon-reload
systemctl enable gpu-agent >/dev/null
systemctl restart gpu-agent

sleep 2
systemctl --no-pager --lines=5 status gpu-agent || true
echo
echo "설치 완료. 로그 확인: journalctl -u gpu-agent -f"
