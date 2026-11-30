#!/usr/bin/env python3
"""GPU 상태 수집 에이전트.

몇 초마다 nvidia-smi로 GPU 상태를 읽어 중앙 서버로 HTTPS POST 한다.
- 표준 라이브러리만 사용 (Python 3.7+)
- 밖으로 나가는 연결만 사용, 열어두는 포트 없음
- 보내는 것: GPU 번호/이름/사용률/메모리/온도, GPU를 쓰는 프로세스의 PID와 실행 파일 경로
- 보내지 않는 것: 명령줄 인자, 사용자명, 호스트명 (서버 이름은 중앙 서버가 토큰으로 결정)
"""

import argparse
import configparser
import json
import logging
import os
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request

VERSION = 1
GPU_QUERY = "index,uuid,utilization.gpu,memory.used,memory.total,temperature.gpu,name"
APP_QUERY = "gpu_uuid,pid,used_memory,process_name"
MAX_PROCS_PER_GPU = 64
MAX_EXE_LEN = 256

log = logging.getLogger("gpu-agent")


def run_smi(args, timeout):
    proc = subprocess.run(
        ["nvidia-smi"] + args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        universal_newlines=True,
        timeout=timeout,
        check=True,
    )
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def to_int(text):
    """'37' -> 37, '[N/A]' 등 숫자가 아니면 None."""
    try:
        return int(float(text.strip()))
    except ValueError:
        return None


def exe_path(pid, smi_name):
    """프로세스 실행 파일 경로만 반환한다 (인자는 절대 포함하지 않음).

    /proc/<pid>/exe 는 같은 사용자이거나 root일 때만 읽을 수 있으므로,
    읽지 못하면 nvidia-smi가 알려준 이름의 첫 토큰만 사용한다.
    """
    try:
        path = os.readlink("/proc/%d/exe" % pid)
        if path.endswith(" (deleted)"):
            path = path[: -len(" (deleted)")]
        return path[:MAX_EXE_LEN]
    except OSError:
        pass
    name = smi_name.strip()
    if not name or name.startswith("["):  # [Not Found], [Insufficient Permissions]
        return None
    return name.split()[0][:MAX_EXE_LEN]


def collect(timeout):
    gpus_by_uuid = {}
    gpus = []
    for line in run_smi(["--query-gpu=" + GPU_QUERY, "--format=csv,noheader,nounits"], timeout):
        f = [x.strip() for x in line.split(",", 6)]  # 이름은 맨 뒤 (쉼표가 들어갈 수 있음)
        if len(f) != 7:
            continue
        index = to_int(f[0])
        if index is None:
            continue
        gpu = {
            "index": index,
            "name": f[6][:64],
            "util": to_int(f[2]),
            "mem_used": to_int(f[3]),
            "mem_total": to_int(f[4]),
            "temp": to_int(f[5]),
            "procs": [],
        }
        gpus_by_uuid[f[1]] = gpu
        gpus.append(gpu)

    try:
        lines = run_smi(["--query-compute-apps=" + APP_QUERY, "--format=csv,noheader,nounits"], timeout)
    except subprocess.CalledProcessError as e:
        log.warning("프로세스 목록 조회 실패: %s", e)
        lines = []
    for line in lines:
        f = [x.strip() for x in line.split(",", 3)]
        if len(f) != 4:
            continue  # "No running processes found" 등
        gpu = gpus_by_uuid.get(f[0])
        pid = to_int(f[1])
        if gpu is None or pid is None or len(gpu["procs"]) >= MAX_PROCS_PER_GPU:
            continue
        gpu["procs"].append({"pid": pid, "exe": exe_path(pid, f[3]), "mem": to_int(f[2])})
    return gpus


def send(url, token, ctx, payload, timeout):
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + token,
            "User-Agent": "gpu-agent/%d" % VERSION,
        },
    )
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        resp.read()


def load_config(path):
    cp = configparser.ConfigParser()
    if not cp.read(path, encoding="utf-8"):
        sys.exit("설정 파일을 읽을 수 없습니다: %s" % path)
    sec = cp["agent"]
    cfg = {
        "url": sec.get("url", "").strip(),
        "token": sec.get("token", "").strip(),
        "ca_cert": sec.get("ca_cert", "").strip(),
        "interval": sec.getfloat("interval", 5.0),
        "timeout": sec.getfloat("timeout", 10.0),
    }
    if not cfg["url"].startswith("https://"):
        sys.exit("url은 https:// 로 시작해야 합니다 (토큰이 평문으로 전송되지 않도록)")
    if not cfg["token"] or cfg["token"] == "CHANGE_ME":
        sys.exit("token이 설정되지 않았습니다")
    if not cfg["ca_cert"] or not os.path.isfile(cfg["ca_cert"]):
        sys.exit("ca_cert 파일이 없습니다: %r" % cfg["ca_cert"])
    cfg["interval"] = max(1.0, cfg["interval"])
    return cfg


def make_tls_context(ca_cert):
    # 시스템 CA는 믿지 않고, 중앙 서버 인증서 파일 하나만 신뢰한다 (인증서 고정).
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.check_hostname = True
    ctx.load_verify_locations(cafile=ca_cert)
    return ctx


def main():
    ap = argparse.ArgumentParser(description="GPU 상태 수집 에이전트")
    ap.add_argument("--config", default="/etc/gpu-agent/agent.ini")
    ap.add_argument("--dry-run", action="store_true", help="한 번 수집해서 출력만 하고 종료 (전송 안 함)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s",
    )

    if args.dry_run:
        print(json.dumps({"v": VERSION, "gpus": collect(10.0)}, ensure_ascii=False, indent=2))
        return

    cfg = load_config(args.config)
    ctx = make_tls_context(cfg["ca_cert"])
    log.info("시작: %s 로 %.0f초마다 전송", cfg["url"], cfg["interval"])

    failures = 0
    last_error = None
    while True:
        started = time.monotonic()
        try:
            payload = {"v": VERSION, "sent_at": time.time(), "gpus": collect(cfg["timeout"])}
            send(cfg["url"], cfg["token"], ctx, payload, cfg["timeout"])
            if failures:
                log.info("전송 복구 (연속 실패 %d회 후)", failures)
            failures = 0
            last_error = None
        except Exception as e:  # 어떤 오류든 에이전트는 계속 돌아야 한다
            failures += 1
            if isinstance(e, urllib.error.HTTPError):
                msg = "HTTP %d" % e.code
            else:
                msg = "%s: %s" % (type(e).__name__, e)
            # 같은 오류가 반복되면 로그를 줄인다
            if msg != last_error or failures % 60 == 0:
                log.warning("전송 실패 (%d회째): %s", failures, msg)
            last_error = msg
        # 실패가 이어지면 간격을 늘린다 (최대 60초)
        delay = cfg["interval"] if failures == 0 else min(60.0, cfg["interval"] * (2 ** min(failures, 6)))
        time.sleep(max(0.0, delay - (time.monotonic() - started)))


if __name__ == "__main__":
    main()
