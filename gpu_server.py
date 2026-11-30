#!/usr/bin/env python3
"""랩실 GPU 대시보드 중앙 서버.

표준 라이브러리만 사용 (Python 3.7+).

  수신 포트 (HTTPS): 에이전트가 POST /api/report 로 상태를 보냄. 서버별 토큰 + IP 확인.
  조회 포트 (HTTP) : 대시보드 페이지와 GET /api/status. 읽기 전용.

관리 명령:
  gpu_server.py serve          서버 실행 (systemd가 사용)
  gpu_server.py add-server     GPU 서버 등록 + 토큰 발급
  gpu_server.py rotate-token   토큰 재발급
  gpu_server.py remove-server  등록 해제
  gpu_server.py rename-server  이름 변경 (토큰 유지)
  gpu_server.py list-servers   등록 목록
"""

import argparse
import configparser
import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import signal
import socket
import ssl
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(HERE, "static")
DEFAULT_CONFIG = "/etc/gpu-dashboard/server.ini"

SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")
GPU_NAME_RE = re.compile(r"^[A-Za-z0-9 _.()/+-]{1,64}$")
EXE_BAD_CHARS = re.compile(r"[\x00-\x1f\x7f<>\"'`&\\]")
MAX_BODY = 64 * 1024
MAX_GPUS = 16
MAX_PROCS = 64
MAX_MIB = 10_000_000

log = logging.getLogger("gpu-dashboard")


# --------------------------------------------------------------------------- 설정

def load_config(path):
    cp = configparser.ConfigParser()
    if not cp.read(path, encoding="utf-8"):
        sys.exit("설정 파일을 읽을 수 없습니다: %s" % path)
    ing, view, st = cp["ingest"], cp["view"], cp["status"]
    networks = []
    for item in view.get("allow_networks", "").replace(",", " ").split():
        networks.append(ipaddress.ip_network(item, strict=False))
    return {
        "ingest_bind": ing.get("bind", "0.0.0.0"),
        "ingest_port": ing.getint("port", 8443),
        "cert": ing.get("cert"),
        "key": ing.get("key"),
        "servers_file": ing.get("servers_file", "/etc/gpu-dashboard/servers.json"),
        "min_interval": ing.getfloat("min_interval", 1.0),
        "view_bind": view.get("bind", "0.0.0.0"),
        "view_port": view.getint("port", 8080),
        "view_networks": networks,
        "offline_after": st.getfloat("offline_after", 30.0),
        "busy_util": st.getint("busy_util", 10),
        "busy_mem_mib": st.getint("busy_mem_mib", 1024),
    }


# ------------------------------------------------------------------ 서버 등록 정보

def hash_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def read_servers_file(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("servers 파일 형식 오류")
    return data


def write_servers_file(path, data):
    """원자적으로 교체하고 기존 파일의 소유자/그룹/권한을 유지한다."""
    d = os.path.dirname(os.path.abspath(path))
    try:
        st = os.stat(path)
        uid, gid, mode = st.st_uid, st.st_gid, st.st_mode & 0o777
    except FileNotFoundError:
        uid, gid, mode = None, None, 0o640
    fd, tmp = tempfile.mkstemp(prefix=".servers.", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)
            f.write("\n")
        if uid is not None:
            os.chown(tmp, uid, gid)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


class Registry:
    """servers.json 을 읽고, 파일이 바뀌면 자동으로 다시 읽는다 (재시작 불필요)."""

    def __init__(self, path):
        self.path = path
        self._key = object()
        self._by_hash = {}
        self._names = []
        self._lock = threading.Lock()

    def _reload_if_changed(self):
        try:
            st = os.stat(self.path)
            key = (st.st_mtime_ns, st.st_size, st.st_ino)
        except FileNotFoundError:
            key = None
        if key == self._key:
            return
        try:
            data = read_servers_file(self.path)
            by_hash = {}
            for name, ent in data.items():
                ips = frozenset(str(ipaddress.ip_address(ip)) for ip in ent.get("ips", []))
                by_hash[ent["token_sha256"]] = (name, ips)
        except Exception as e:
            log.error("servers 파일을 읽지 못해 이전 목록을 유지합니다: %s", e)
            self._key = key
            return
        self._by_hash = by_hash
        self._names = sorted(data)
        self._key = key
        log.info("등록 서버 %d대 로드: %s", len(self._names), ", ".join(self._names))

    def lookup(self, token):
        with self._lock:
            self._reload_if_changed()
            return self._by_hash.get(hash_token(token))

    def names(self):
        with self._lock:
            self._reload_if_changed()
            return list(self._names)


# --------------------------------------------------------------------- 입력 검증

def _int(v, lo, hi, field, nullable=False):
    if v is None and nullable:
        return None
    if isinstance(v, bool) or not isinstance(v, int) or not (lo <= v <= hi):
        raise ValueError("잘못된 값: " + field)
    return v


def _clean_gpu_name(v):
    if isinstance(v, str) and GPU_NAME_RE.match(v):
        return v
    return None


def _clean_exe(v):
    if isinstance(v, str) and 0 < len(v) <= 256 and not EXE_BAD_CHARS.search(v):
        return v
    return None


def validate_report(obj):
    """숫자/구조가 잘못되면 거부(ValueError), 문자열이 이상하면 None으로 바꾼다."""
    if not isinstance(obj, dict):
        raise ValueError("객체가 아님")
    gpus_in = obj.get("gpus")
    if not isinstance(gpus_in, list) or len(gpus_in) > MAX_GPUS:
        raise ValueError("gpus 형식 오류")
    sent_at = obj.get("sent_at")
    if sent_at is not None and (isinstance(sent_at, bool) or not isinstance(sent_at, (int, float))):
        raise ValueError("sent_at 형식 오류")
    gpus = []
    seen = set()
    for g in gpus_in:
        if not isinstance(g, dict):
            raise ValueError("gpu 형식 오류")
        index = _int(g.get("index"), 0, 63, "index")
        if index in seen:
            raise ValueError("중복 index")
        seen.add(index)
        procs_in = g.get("procs", [])
        if not isinstance(procs_in, list) or len(procs_in) > MAX_PROCS:
            raise ValueError("procs 형식 오류")
        procs = []
        for p in procs_in:
            if not isinstance(p, dict):
                raise ValueError("proc 형식 오류")
            procs.append({
                "pid": _int(p.get("pid"), 1, 2 ** 22, "pid"),
                "exe": _clean_exe(p.get("exe")),
                "mem": _int(p.get("mem"), 0, MAX_MIB, "proc.mem", nullable=True),
            })
        gpus.append({
            "index": index,
            "name": _clean_gpu_name(g.get("name")),
            "util": _int(g.get("util"), 0, 100, "util", nullable=True),
            "mem_used": _int(g.get("mem_used"), 0, MAX_MIB, "mem_used", nullable=True),
            "mem_total": _int(g.get("mem_total"), 0, MAX_MIB, "mem_total", nullable=True),
            "temp": _int(g.get("temp"), 0, 200, "temp", nullable=True),
            "procs": procs,
        })
    gpus.sort(key=lambda x: x["index"])
    return gpus, (float(sent_at) if sent_at is not None else None)


# ------------------------------------------------------------------------ 상태 저장

class App:
    def __init__(self, cfg):
        self.cfg = cfg
        self.registry = Registry(cfg["servers_file"])
        self._latest = {}       # name -> {"received_at", "sent_at", "gpus"}
        self._last_accept = {}  # name -> monotonic
        self._lock = threading.Lock()
        self.static = self._load_static()

    def _load_static(self):
        types = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}
        files = {}
        for fn in os.listdir(STATIC_DIR):
            ext = os.path.splitext(fn)[1]
            if ext in types:
                with open(os.path.join(STATIC_DIR, fn), "rb") as f:
                    files["/" + fn] = (f.read(), types[ext])
        files["/"] = files["/index.html"]
        return files

    def allow_report(self, name):
        """서버별 빈도 제한. 허용되면 True."""
        now = time.monotonic()
        with self._lock:
            last = self._last_accept.get(name)
            if last is not None and now - last < self.cfg["min_interval"]:
                return False
            self._last_accept[name] = now
            return True

    def store(self, name, gpus, sent_at):
        with self._lock:
            self._latest[name] = {"received_at": time.time(), "sent_at": sent_at, "gpus": gpus}

    def snapshot(self):
        cfg = self.cfg
        now = time.time()
        names = self.registry.names()
        with self._lock:
            latest = {n: self._latest.get(n) for n in names}
        servers = []
        total = idle = 0
        for name in names:
            rec = latest[name]
            if rec is None:
                servers.append({"name": name, "state": "never", "age": None, "gpus": []})
                continue
            age = now - rec["received_at"]
            online = age <= cfg["offline_after"]
            gpus = []
            for g in rec["gpus"]:
                busy = bool(g["procs"]) \
                    or (g["util"] is not None and g["util"] >= cfg["busy_util"]) \
                    or (g["mem_used"] is not None and g["mem_used"] >= cfg["busy_mem_mib"])
                gpus.append(dict(g, busy=busy))
                if online:
                    total += 1
                    idle += 0 if busy else 1
            servers.append({"name": name, "state": "online" if online else "offline",
                            "age": round(age, 1), "gpus": gpus})
        return {"now": now, "offline_after": cfg["offline_after"],
                "summary": {"gpus": total, "idle": idle}, "servers": servers}


# --------------------------------------------------------------------- HTTP 서버

class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, addr, handler, app, tls_ctx=None, max_conns=64):
        self.address_family = socket.AF_INET6 if ":" in addr[0] else socket.AF_INET
        self.app = app
        self.tls_ctx = tls_ctx
        self._slots = threading.BoundedSemaphore(max_conns)
        super().__init__(addr, handler)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)  # 동시 연결 과다
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def finish_request(self, request, client_address):
        request.settimeout(10)
        if self.tls_ctx is None:
            self.RequestHandlerClass(request, client_address, self)
            return
        # TLS 핸드셰이크를 요청 스레드에서 수행 (느린 클라이언트가 accept 루프를 막지 않도록)
        try:
            tls_sock = self.tls_ctx.wrap_socket(request, server_side=True)
        except (ssl.SSLError, OSError) as e:
            log.debug("TLS 핸드셰이크 실패 %s: %s", client_address[0], e)
            return
        try:
            self.RequestHandlerClass(tls_sock, client_address, self)
        finally:
            try:
                tls_sock.close()
            except OSError:
                pass

    def handle_error(self, request, client_address):
        log.warning("요청 처리 중 오류 (%s)", client_address[0], exc_info=True)


class BaseHandler(BaseHTTPRequestHandler):
    server_version = "gpu-dashboard"
    sys_version = ""
    protocol_version = "HTTP/1.0"

    def log_request(self, code="-", size="-"):
        pass  # 필요한 것만 직접 로깅

    def log_message(self, fmt, *args):
        log.debug("%s %s", self.client_address[0], fmt % args)

    def send_body(self, code, body, ctype, headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_text(self, code, text):
        self.send_body(code, (text + "\n").encode("utf-8"), "text/plain; charset=utf-8")

    def send_error(self, code, message=None, explain=None):
        # 기본 HTML 에러 페이지 대신 짧은 텍스트
        try:
            self.send_text(code, str(code))
        except OSError:
            pass


class IngestHandler(BaseHandler):
    def do_POST(self):
        app = self.server.app
        ip = self.client_address[0]
        if urlsplit(self.path).path != "/api/report":
            return self.send_text(404, "not found")

        # 본문을 먼저 (최대 64KB까지) 읽는다. 읽지 않은 채 응답하고 닫으면
        # TCP RST 때문에 클라이언트가 401/403 응답을 못 받고 연결 끊김만 볼 수 있다.
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self.send_text(411, "length required")
        if length < 0 or length > MAX_BODY:
            return self.send_text(413, "too large")
        body = self.rfile.read(length)

        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer ") or len(auth) > 200:
            log.warning("토큰 없음 %s", ip)
            return self.send_text(401, "unauthorized")
        ent = app.registry.lookup(auth[7:].strip())
        if ent is None:
            log.warning("잘못된 토큰 %s", ip)
            return self.send_text(401, "unauthorized")
        name, ips = ent
        if ips and ip not in ips:
            log.warning("%s: 허용되지 않은 IP %s 에서 전송", name, ip)
            return self.send_text(403, "forbidden")

        if not app.allow_report(name):
            return self.send_text(429, "too many requests")

        try:
            obj = json.loads(body.decode("utf-8"))
            gpus, sent_at = validate_report(obj)
        except (ValueError, UnicodeDecodeError) as e:
            log.warning("%s: 잘못된 데이터 (%s)", name, e)
            return self.send_text(400, "bad request")

        app.store(name, gpus, sent_at)
        log.debug("%s: GPU %d개 수신", name, len(gpus))
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        self.send_text(404, "not found")


SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                               "connect-src 'self'; img-src 'self' data:; base-uri 'none'; "
                               "form-action 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}


class ViewHandler(BaseHandler):
    def _allowed(self):
        nets = self.server.app.cfg["view_networks"]
        if not nets:
            return True
        try:
            ip = ipaddress.ip_address(self.client_address[0])
        except ValueError:
            return False
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        return any(ip in n for n in nets)

    def do_GET(self):
        if not self._allowed():
            log.warning("조회 거부 %s", self.client_address[0])
            return self.send_text(403, "forbidden")
        app = self.server.app
        path = urlsplit(self.path).path
        if path == "/api/status":
            body = json.dumps(app.snapshot(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers = dict(SECURITY_HEADERS, **{"Cache-Control": "no-store"})
            return self.send_body(200, body, "application/json; charset=utf-8", headers)
        if path in app.static:
            body, ctype = app.static[path]
            return self.send_body(200, body, ctype, dict(SECURITY_HEADERS, **{"Cache-Control": "no-cache"}))
        self.send_text(404, "not found")

    do_HEAD = do_GET


# ------------------------------------------------------------------------- 명령

def cmd_serve(args):
    cfg = load_config(args.config)
    app = App(cfg)

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cfg["cert"], cfg["key"])

    ingest = Server((cfg["ingest_bind"], cfg["ingest_port"]), IngestHandler, app, tls_ctx=ctx)
    view = Server((cfg["view_bind"], cfg["view_port"]), ViewHandler, app)

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in (ingest, view)]
    for t in threads:
        t.start()
    log.info("수신(HTTPS) %s:%d, 조회(HTTP) %s:%d",
             cfg["ingest_bind"], cfg["ingest_port"], cfg["view_bind"], cfg["view_port"])
    app.registry.names()  # 시작 시 등록 목록 로그
    stop.wait()
    log.info("종료")
    for s in (ingest, view):
        s.shutdown()
        s.server_close()


def _servers_path(args):
    return load_config(args.config)["servers_file"]


def _parse_ips(ips):
    out = []
    for ip in ips:
        try:
            out.append(str(ipaddress.ip_address(ip)))
        except ValueError:
            sys.exit("잘못된 IP: %s" % ip)
    return out


def _print_token(name, token):
    print("서버 '%s'의 토큰 (지금 한 번만 표시됩니다):\n" % name)
    print("  " + token + "\n")
    print("GPU 서버에서 install.sh 실행 시 이 토큰을 입력하세요.")


def cmd_add(args):
    if not SERVER_NAME_RE.match(args.name):
        sys.exit("이름은 영문/숫자/._- 32자 이내여야 합니다")
    path = _servers_path(args)
    data = read_servers_file(path)
    if args.name in data:
        sys.exit("이미 등록된 이름입니다. 토큰을 바꾸려면 rotate-token 을 사용하세요.")
    token = secrets.token_urlsafe(32)
    data[args.name] = {"token_sha256": hash_token(token), "ips": _parse_ips(args.ip)}
    write_servers_file(path, data)
    _print_token(args.name, token)


def cmd_rotate(args):
    path = _servers_path(args)
    data = read_servers_file(path)
    if args.name not in data:
        sys.exit("등록되지 않은 이름입니다")
    token = secrets.token_urlsafe(32)
    data[args.name]["token_sha256"] = hash_token(token)
    if args.ip:
        data[args.name]["ips"] = _parse_ips(args.ip)
    write_servers_file(path, data)
    print("이전 토큰은 즉시 무효화되었습니다.")
    _print_token(args.name, token)


def cmd_remove(args):
    path = _servers_path(args)
    data = read_servers_file(path)
    if data.pop(args.name, None) is None:
        sys.exit("등록되지 않은 이름입니다")
    write_servers_file(path, data)
    print("'%s' 등록 해제됨" % args.name)


def cmd_rename(args):
    if not SERVER_NAME_RE.match(args.new):
        sys.exit("이름은 영문/숫자/._- 32자 이내여야 합니다")
    path = _servers_path(args)
    data = read_servers_file(path)
    if args.old not in data:
        sys.exit("등록되지 않은 이름입니다: %s" % args.old)
    if args.new in data:
        sys.exit("이미 있는 이름입니다: %s" % args.new)
    data[args.new] = data.pop(args.old)  # 토큰/IP 유지 → 에이전트는 수정할 필요 없음
    write_servers_file(path, data)
    print("'%s' → '%s' 변경됨 (토큰은 그대로, 에이전트 수정 불필요)" % (args.old, args.new))


def cmd_list(args):
    data = read_servers_file(_servers_path(args))
    if not data:
        print("(등록된 서버 없음)")
    for name in sorted(data):
        print("%-20s %s" % (name, ", ".join(data[name].get("ips", [])) or "(IP 제한 없음)"))


def main():
    # --config / -v 는 하위 명령 앞뒤 어디에 써도 되도록 양쪽에 등록한다.
    # 하위 명령 쪽은 SUPPRESS 기본값이라, 지정하지 않으면 앞쪽 값을 덮어쓰지 않는다.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default=argparse.SUPPRESS)
    common.add_argument("-v", "--verbose", action="store_true", default=argparse.SUPPRESS)

    ap = argparse.ArgumentParser(description="랩실 GPU 대시보드 중앙 서버")
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, **kw):
        return sub.add_parser(name, parents=[common], **kw)

    add("serve", help="서버 실행").set_defaults(func=cmd_serve)

    p = add("add-server", help="GPU 서버 등록 + 토큰 발급")
    p.add_argument("name")
    p.add_argument("--ip", action="append", required=True, help="이 서버의 IP (여러 개면 반복)")
    p.set_defaults(func=cmd_add)

    p = add("rotate-token", help="토큰 재발급 (이전 토큰 즉시 무효)")
    p.add_argument("name")
    p.add_argument("--ip", action="append", help="IP 목록도 바꾸려면 지정")
    p.set_defaults(func=cmd_rotate)

    p = add("remove-server", help="등록 해제")
    p.add_argument("name")
    p.set_defaults(func=cmd_remove)

    p = add("rename-server", help="이름 변경 (토큰/IP 유지)")
    p.add_argument("old")
    p.add_argument("new")
    p.set_defaults(func=cmd_rename)

    add("list-servers", help="등록 목록").set_defaults(func=cmd_list)

    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)s %(message)s")
    args.func(args)


if __name__ == "__main__":
    main()
