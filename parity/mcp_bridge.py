#!/usr/bin/env python3
"""Compare mcp-remote and the Blood bridge in front of the same stand-in hosted server.

Usage: mcp_bridge.py BLOOD_BINARY [CASE...]

mcp-remote runs where it is installed. Elsewhere Blood is only held to what each case states.
"""
# The harness reports whatever a case raises, so that one failure does not hide the rest.
# pylint: disable=broad-exception-caught
# ruff: noqa: BLE001
import base64
import hashlib
import json
import os
import queue
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BLOOD = Path(sys.argv[1]).resolve()
ONLY = sys.argv[2:]
REMOTE = Path(os.environ["MCP_REMOTE_BIN"]) if os.environ.get("MCP_REMOTE_BIN") else Path("/nonexistent")
TMP = Path(tempfile.mkdtemp(prefix="bridge-parity-"))


def eq(a, b): assert a == b, f"\n  got  {a!r}\n  want {b!r}"


# mcp-remote names its files by the MD5 of the address, so this is a file name and not a safeguard.
def name_of(text): return hashlib.md5(text.encode(), usedforsecurity=False).hexdigest()


def free():
    with socket.socket() as s: s.bind(("127.0.0.1", 0)); return s.getsockname()[1]


def until(f, seconds=15, what="condition"):
    end = time.time() + seconds
    while True:
        got = f()
        if got: return got
        assert time.time() < end, f"waited too long for {what}"
        time.sleep(0.05)


class Fake:
    """A hosted MCP server and the service that signs its callers in."""

    def __init__(self):
        self.lock = threading.Lock()
        self.access, self.refresh, self.sessions = set(), None, set()
        self.seen, self.tokens, self.codes = [], [], {}
        self.hung_up, self.deny, self.down, self.registered, self.named = [], None, False, 0, None
        fake = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, format, *args): pass
            def do_GET(self): fake.get(self)
            def do_POST(self): fake.post(self)
            def do_DELETE(self): fake.say(self, 200)

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.http.daemon_threads = True
        self.base = f"http://127.0.0.1:{self.http.server_address[1]}"
        self.url = self.base + "/mcp"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def say(self, h, status, body=None, heads=()):
        data = b"" if body is None else json.dumps(body).encode()
        h.send_response(status)
        for k, v in heads: h.send_header(k, v)
        if data: h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)

    def get(self, h):
        path, _, query = h.path.partition("?")
        if self.down and path.startswith("/.well-known/"): return self.say(h, 503)
        if path == "/.well-known/oauth-protected-resource/mcp": return self.say(h, 200, {"resource": self.url, "authorization_servers": [self.named or self.base]})
        if path == "/.well-known/oauth-authorization-server":
            return self.say(h, 200, {"issuer": self.base, "authorization_endpoint": self.base + "/authorize", "token_endpoint": self.base + "/token", "registration_endpoint": self.base + "/register", "response_types_supported": ["code"], "grant_types_supported": ["authorization_code", "refresh_token"], "code_challenge_methods_supported": ["S256"], "token_endpoint_auth_methods_supported": ["none"], "scopes_supported": ["a", "b", "offline_access"]})
        if path == "/authorize":
            q = dict(urllib.parse.parse_qsl(query, keep_blank_values=True))
            code = secrets.token_hex(8)
            self.codes[code] = q
            return self.say(h, 302, heads=[("Location", q["redirect_uri"] + "?" + urllib.parse.urlencode({"code": code, "state": q["state"]}))])
        if path == "/mcp": return self.say(h, 405)
        self.say(h, 404)

    def grant(self):
        with self.lock:
            a, self.refresh = "at-" + secrets.token_hex(6), "rt-" + secrets.token_hex(6)
            self.access.add(a)
            return {"access_token": a, "token_type": "Bearer", "expires_in": 3600, "refresh_token": self.refresh, "scope": "a offline_access"}

    def post(self, h):
        raw = h.rfile.read(int(h.headers.get("Content-Length") or 0))
        path = h.path.partition("?")[0]
        if path == "/register":
            self.registered += 1
            asked = json.loads(raw)
            return self.say(h, 201, {**asked, "client_id": "client-new", "client_id_issued_at": 1})
        if path == "/token":
            f = dict(urllib.parse.parse_qsl(raw.decode(), keep_blank_values=True))
            self.tokens.append(f)
            if self.deny: return self.say(h, 400, {"error": self.deny})
            if f.get("grant_type") == "refresh_token":
                if f.get("refresh_token") != self.refresh: return self.say(h, 400, {"error": "invalid_grant"})
                return self.say(h, 200, self.grant())
            q = self.codes.pop(f.get("code"), None)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(f.get("code_verifier", "").encode()).digest()).decode().rstrip("=")
            if not q or q["code_challenge"] != challenge or q["redirect_uri"] != f.get("redirect_uri"): return self.say(h, 400, {"error": "invalid_grant"})
            return self.say(h, 200, self.grant())
        if path != "/mcp": return self.say(h, 404)
        m = json.loads(raw)
        auth = h.headers.get("Authorization") or ""
        self.seen.append((m, {k.lower(): v for k, v in h.headers.items()}))
        if auth.removeprefix("Bearer ") not in self.access:
            return self.say(h, 401, {"error": "invalid_token"}, [("WWW-Authenticate", f'Bearer resource_metadata="{self.base}/.well-known/oauth-protected-resource/mcp"')])
        sid = h.headers.get("Mcp-Session-Id")
        method, i, params = m.get("method"), m.get("id"), m.get("params") or {}
        if method == "initialize":
            sid = secrets.token_hex(8)
            self.sessions.add(sid)
            return self.say(h, 200, {"jsonrpc": "2.0", "id": i, "result": {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "1"}}}, [("Mcp-Session-Id", sid)])
        if sid not in self.sessions: return self.say(h, 404, {"jsonrpc": "2.0", "id": None, "error": {"code": -32001, "message": "Session not found"}})
        if i is None or method is None: return self.say(h, 202)
        ok = lambda r: self.say(h, 200, {"jsonrpc": "2.0", "id": i, "result": r})
        if method == "tools/list": return ok({"tools": [{"name": "one", "description": "Does é", "inputSchema": {"type": "object"}}]})
        a = params.get("arguments") or {}
        mode = a.get("mode")
        if mode == "refuse": return self.say(h, 200, {"jsonrpc": "2.0", "id": i, "error": {"code": -32602, "message": "bad é"}})
        if mode == "teapot": return self.say(h, 418, {"oops": True})
        if mode == "locked": return self.say(h, 401, {"error": "invalid_token"})
        if mode == "slow": time.sleep(a.get("seconds", 2))
        if mode == "forget": self.sessions.clear()
        result = {"jsonrpc": "2.0", "id": i, "result": {"content": [{"type": "text", "text": "é " + str(a.get("tag", ""))}]}}
        if mode == "big": result["result"]["content"][0]["text"] = "é" * 1500000
        if mode not in ("sse", "hang"): return self.say(h, 200, result)
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream")
        h.send_header("Connection", "close")
        h.end_headers()
        h.close_connection = True
        def event(o): h.wfile.write(f"event: message\ndata: {json.dumps(o)}\n\n".encode()); h.wfile.flush()
        token = (params.get("_meta") or {}).get("progressToken")
        try:
            h.wfile.write(b": hello\n\nevent: endpoint\ndata: not a message\n\n")
            if token is not None: event({"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progressToken": token, "progress": 1}})
            if mode == "sse": event(result)
            # Held open: the client has to hang up.
            for _ in range(100):
                time.sleep(0.1)
                h.wfile.write(b": still here\n\n"); h.wfile.flush()
        except OSError:
            self.hung_up.append(i)


class Bridge:
    def __init__(self, kind, fake, extra=(), port=None, root=None, url=None):
        self.kind, self.fake = kind, fake
        self.dir = root or Path(tempfile.mkdtemp(prefix=kind + "-", dir=TMP))
        self.auth = self.dir / "auth"
        self.port = port or free()
        args = [url or fake.url, str(self.port), "--host", "127.0.0.1", "--auth-timeout", "30", *extra]
        cmd = [str(BLOOD), *args] if kind == "blood" else ["/usr/bin/node", str(REMOTE), *args, "--allow-http"]
        self.log_path = self.dir / f"{kind}-{self.port}.err"
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.dir), "MCP_REMOTE_CONFIG_DIR": str(self.auth), "BROWSER": "/bin/true"}
        # The program keeps its own copy of the log file.
        with open(self.log_path, "a") as err: self.p = subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err)
        self.got = queue.Queue()
        self.all = []
        threading.Thread(target=self.read, daemon=True).start()
        self.n = 0

    def read(self):
        for line in self.p.stdout:
            m = json.loads(line)
            self.all.append(m)
            self.got.put(m)

    def errors(self): return self.log_path.read_text()[-2500:]

    def send(self, o):
        self.p.stdin.write((json.dumps(o) + "\n").encode())
        self.p.stdin.flush()

    def ask(self, method, params=None):
        self.n += 1
        self.send({"jsonrpc": "2.0", "id": self.n, "method": method, **({} if params is None else {"params": params})})
        return self.n

    def answer(self, i, seconds=20):
        end = time.time() + seconds
        kept = []
        while True:
            try: m = self.got.get(timeout=max(0.01, end - time.time()))
            except queue.Empty: raise AssertionError(f"no answer to {i}\n{self.errors()}") from None
            if m.get("id") == i and "method" not in m:
                for k in kept: self.got.put(k)
                return m
            kept.append(m)

    def rpc(self, method, params=None, **k):
        m = self.answer(self.ask(method, params), **k)
        return m["result"] if "result" in m else m["error"]

    def hello(self, **k):
        r = self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}, **k)
        def told(): return sum(m.get("method") == "notifications/initialized" for m, _ in self.fake.seen)
        before = told()
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        # So that what a case changes next does not catch this on the way.
        until(lambda: told() > before, what="the greeting to end")
        return r

    def call(self, **a): return self.rpc("tools/call", {"name": "one", "arguments": a})

    def stop(self):
        if self.p.poll() is None:
            self.p.kill()
            self.p.wait()

    def files(self):
        d = self.auth / "mcp-remote-v1"
        return {f.name.partition("_")[2]: f for f in d.iterdir()} if d.exists() else {}

    def saved(self, name="tokens.json"): return json.loads(self.files()[name].read_text())


def seed(root, fake, port, expires_in=3600, access=None, client=True, url=None):
    """A login as mcp-remote would have saved it."""
    d = root / "auth/mcp-remote-v1"
    d.mkdir(parents=True, exist_ok=True)
    h = name_of(url or fake.url)
    t = fake.grant()
    if access: t["access_token"] = access
    t["expires_at"] = int((time.time() + expires_in) * 1000)
    t["requested_scope"] = "a b offline_access"
    (d / f"{h}_tokens.json").write_text(json.dumps(t))
    if client: (d / f"{h}_client_info.json").write_text(json.dumps({"client_id": "client-old", "redirect_uris": [f"http://127.0.0.1:{port}/oauth/callback"], "token_endpoint_auth_method": "none", "issuer": fake.base}))
    return d, h, t


def seeded(kind, fake, extra=(), **k):
    root = Path(tempfile.mkdtemp(prefix=kind + "-", dir=TMP))
    port = free()
    _, _, t = seed(root, fake, port, **k)
    return Bridge(kind, fake, extra, port, root), t


def visit(bridge, seconds=20):
    """What the person does: opens the address the program prints."""
    def address():
        for line in bridge.log_path.read_text().splitlines():
            if line.startswith(bridge.fake.base + "/authorize?"): return line
    url = until(address, seconds, "the sign-in address")
    with urllib.request.urlopen(url, timeout=10) as r: r.read()
    return urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query, keep_blank_values=True)


CASES = []
def case(*kinds):
    def add(f):
        CASES.append((f, kinds or ("node", "blood")))
        return f
    return add


@case()
def a_saved_login_is_used(kind, fake, open_):
    b, t = open_(*seeded(kind, fake))
    hello = b.hello()
    tools = b.rpc("tools/list")
    text = b.call(tag="x")
    heads = [h for m, h in fake.seen if m.get("method") == "tools/call"][-1]
    eq(heads["authorization"], "Bearer " + t["access_token"])
    assert heads["mcp-session-id"] in fake.sessions
    eq(heads["mcp-protocol-version"], "2025-06-18")
    eq(fake.tokens, [])
    return [hello, tools, text]


@case()
def an_old_token_is_renewed_and_saved(kind, fake, open_):
    b, t = open_(*seeded(kind, fake, expires_in=-5))
    b.hello()
    b.call()
    eq(len(fake.tokens), 1)
    now = b.saved()
    assert now["refresh_token"] == fake.refresh and now["refresh_token"] != t["refresh_token"] and now["access_token"] != t["access_token"]
    assert abs(now["expires_at"] / 1000 - time.time() - 3600) < 30
    f = fake.tokens[0]
    return [sorted(f), f["grant_type"], f["client_id"], f.get("resource"), f.get("scope"), now["requested_scope"], now["token_type"]]


@case()
def a_refused_token_is_renewed(kind, fake, open_):
    b, _ = open_(*seeded(kind, fake, access="at-revoked"))
    fake.access.discard("at-revoked")
    fake.access.clear()
    b.hello()
    b.call()
    eq(len(fake.tokens), 1)
    return [fake.tokens[0]["grant_type"]]


@case()
def server_errors_pass(kind, fake, open_):
    b, _ = open_(*seeded(kind, fake))
    b.hello()
    e = b.call(mode="refuse")
    return [e["code"], "bad é" in e["message"]]


@case()
def a_stream_held_open_is_left(kind, fake, open_):
    b, _ = open_(*seeded(kind, fake))
    b.hello()
    at = time.time()
    i = b.ask("tools/call", {"name": "one", "arguments": {"mode": "sse"}, "_meta": {"progressToken": "p"}})
    r = b.answer(i)
    assert time.time() - at < 5
    notes = [m["params"] for m in b.all if m.get("method") == "notifications/progress"]
    return [r["result"], notes]


@case()
def a_big_answer(kind, fake, open_):
    b, _ = open_(*seeded(kind, fake))
    b.hello()
    return [len(b.call(mode="big")["content"][0]["text"])]


@case()
def calls_run_together(kind, fake, open_):
    b, _ = open_(*seeded(kind, fake))
    b.hello()
    slow = b.ask("tools/call", {"name": "one", "arguments": {"mode": "slow", "seconds": 3, "tag": "s"}})
    time.sleep(0.3)
    at = time.time()
    b.call(tag="q")
    assert time.time() - at < 2
    return [b.answer(slow)["result"]]


@case("blood")
def many_at_once(kind, fake, open_):
    b, _ = open_(*seeded(kind, fake, expires_in=-5))
    b.hello()
    ids = [b.ask("tools/call", {"name": "one", "arguments": {"tag": str(n)}}) for n in range(80)]
    eq([b.answer(i)["result"]["content"][0]["text"] for i in ids], [f"é {n}" for n in range(80)])
    eq(len(fake.tokens), 1)


@case("blood")
def calls_that_find_the_token_gone_renew_it_once(kind, fake, open_):
    b, _ = open_(*seeded(kind, fake))
    b.hello()
    fake.access.clear()
    ids = [b.ask("tools/call", {"name": "one", "arguments": {"tag": str(n)}}) for n in range(20)]
    for i in ids: assert "result" in b.answer(i)
    eq(len(fake.tokens), 1)


@case("blood")
def cancelling_hangs_up(kind, fake, open_):
    b, _ = open_(*seeded(kind, fake))
    b.hello()
    i = b.ask("tools/call", {"name": "one", "arguments": {"mode": "hang"}})
    until(lambda: any(m.get("id") == i for m, _ in fake.seen), what="the call")
    b.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": i}})
    until(lambda: i in fake.hung_up, what="the hang up")
    until(lambda: any(m.get("method") == "notifications/cancelled" for m, _ in fake.seen), what="the notice")
    b.call()
    assert not [m for m in b.all if m.get("id") == i]


@case("blood")
def a_forgotten_session_is_opened_again(kind, fake, open_):
    b, _ = open_(*seeded(kind, fake))
    b.hello()
    fake.sessions.clear()
    eq(b.call(tag="x")["content"][0]["text"], "é x")
    eq([m.get("method") for m, _ in fake.seen][-4:], ["tools/call", "initialize", "notifications/initialized", "tools/call"])
    # The reply to the new initialize is the bridge's own business.
    eq(len([m for m in b.all if m.get("id") == 1]), 1)


@case("blood")
def an_odd_status_is_told(kind, fake, open_):
    b, _ = open_(*seeded(kind, fake))
    b.hello()
    eq(b.call(mode="teapot"), {"code": -32603, "message": "upstream MCP: HTTP 418"})


@case("blood")
def a_refused_renewal_ends_the_program(kind, fake, open_):
    b, _ = open_(*seeded(kind, fake))
    b.hello()
    fake.access.clear()
    fake.deny = "invalid_grant"
    e = b.call()
    assert e["message"].startswith("Sign-in needed:") and "invalid_grant" in e["message"], e
    eq(b.p.wait(10), 1)


@case("blood")
def one_refused_request_leaves_the_program_running(kind, fake, open_):
    b, _ = open_(*seeded(kind, fake))
    b.hello()
    eq(b.call(mode="locked"), {"code": -32603, "message": "upstream MCP: HTTP 401"})
    assert "content" in b.call()


@case("blood")
def a_renewal_goes_to_the_service_that_issued_the_login(kind, fake, open_):
    other = Fake()
    b, _ = open_(*seeded(kind, fake, expires_in=-5))
    fake.named = other.base
    b.hello()
    eq((len(fake.tokens), other.tokens), (1, []))
    eq(b.saved()["issuer"], fake.base)


@case("blood")
def an_outage_keeps_the_login_and_the_program(kind, fake, open_):
    b, _ = open_(*seeded(kind, fake))
    b.hello()
    fake.access.clear()
    fake.down = True
    assert "could not read" in b.call()["message"]
    fake.down = False
    assert "content" in b.call()
    eq(len(fake.tokens), 1)


@case("blood")
def another_process_renewing_is_waited_for(kind, fake, open_):
    b, _ = open_(*seeded(kind, fake, expires_in=-5))
    d = b.auth / "mcp-remote-v1"
    h = name_of(fake.url)
    lease = d / f"{h}_refresh_in_progress.json"
    lease.write_text(json.dumps({"pid": os.getpid(), "nonce": "other", "at": int(time.time() * 1000)}))
    def other():
        time.sleep(1.5)
        new = fake.grant()
        new["expires_at"] = int((time.time() + 3600) * 1000)
        (d / f"{h}_tokens.json").write_text(json.dumps(new))
        lease.unlink()
    threading.Thread(target=other).start()
    b.hello()
    eq(fake.tokens, [])


@case("blood")
def an_empty_fresh_lease_is_not_clobbered(kind, fake, open_):
    b, _ = open_(*seeded(kind, fake, expires_in=-5))
    d = b.auth / "mcp-remote-v1"
    h = name_of(fake.url)
    lease = d / f"{h}_refresh_in_progress.json"
    # Simulates another process between CreateNew and write_all.
    lease.write_text("")
    def other():
        time.sleep(1.0)
        new = fake.grant()
        new["expires_at"] = int((time.time() + 3600) * 1000)
        (d / f"{h}_tokens.json").write_text(json.dumps(new))
        lease.unlink()
    threading.Thread(target=other).start()
    b.hello()
    eq(fake.tokens, [])


@case("blood")
def a_dead_processs_lease_is_cleared(kind, fake, open_):
    b, _ = open_(*seeded(kind, fake, expires_in=-5))
    done = subprocess.Popen(["/bin/true"]); done.wait()
    lease = b.auth / "mcp-remote-v1" / f"{name_of(fake.url)}_refresh_in_progress.json"
    lease.write_text(json.dumps({"pid": done.pid, "nonce": "gone", "at": int(time.time() * 1000)}))
    at = time.time()
    b.hello()
    assert time.time() - at < 10
    eq(len(fake.tokens), 1)
    assert not lease.exists()


@case()
def signing_in(kind, fake, open_):
    b = open_(Bridge(kind, fake), None)[0]
    i = b.ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
    q = dict(visit(b))
    assert "result" in b.answer(i), b.errors()
    eq(fake.registered, 1)
    now = b.saved()
    eq(now["access_token"] in fake.access, True)
    client = b.saved("client_info.json")
    eq((client["client_id"], client["issuer"]), ("client-new", fake.base))
    for f in b.files().values():
        if f.name.endswith(("tokens.json", "client_info.json")) and kind == "blood": eq(f.stat().st_mode & 0o777, 0o600)
    f = fake.tokens[0]
    q = {k: v for k, v in q.items() if k not in ("state", "code_challenge", "redirect_uri", "resource")}
    return [q, f["grant_type"], sorted(f), now["requested_scope"]]


@case()
def the_authorization_address_takes_given_parameters(kind, fake, open_):
    b = open_(Bridge(kind, fake, ["--authorize-param", "scope=", "--disable-resource-parameter"]), None)[0]
    i = b.ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
    q = dict(visit(b))
    assert "result" in b.answer(i), b.errors()
    assert "resource" not in q and "resource" not in fake.tokens[0]
    eq(q["scope"], "")
    name = next(n for n in (b.auth / "mcp-remote-v1").iterdir() if n.name.endswith("_tokens.json")).name.split("_")[0]
    eq(name, name_of(fake.url + '|{"scope":""}'))
    return [sorted(q), name != ""]


@case()
def a_given_client_is_not_registered(kind, fake, open_):
    root = Path(tempfile.mkdtemp(prefix=kind + "-", dir=TMP))
    (root / "client.json").write_text(json.dumps({"client_id": "client-given", "redirect_uris": ["http://127.0.0.1/oauth/callback"], "token_endpoint_auth_method": "none"}))
    b = open_(Bridge(kind, fake, ["--static-oauth-client-info", f"@{root}/client.json"], root=root), None)[0]
    i = b.ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
    q = dict(visit(b))
    assert "result" in b.answer(i), b.errors()
    eq(fake.registered, 0)
    return [q["client_id"], fake.tokens[0]["client_id"]]


@case()
def a_header_file_needs_no_sign_in(kind, fake, open_):
    root = Path(tempfile.mkdtemp(prefix=kind + "-", dir=TMP))
    fake.access.add("static-token")
    (root / "headers").write_text("# token\nAuthorization: Bearer static-token\n")
    b = open_(Bridge(kind, fake, ["--header-file", str(root / "headers")], root=root), None)[0]
    b.hello()
    r = b.call(tag="h")
    eq(fake.tokens, [])
    fake.access.discard("static-token")
    if kind == "blood": assert "header file is refused" in b.call()["message"]
    return [r]


def one(f, kind, fake):
    bridges = []
    def open_(bridge, token):
        bridges.append(bridge)
        return bridge, token
    try: return f(kind, fake, open_)
    except Exception as e:
        raise AssertionError(f"{type(e).__name__}: {e}\n" + "\n".join(b.errors() for b in bridges)) from None
    finally:
        for b in bridges: b.stop()


def handover():
    """A sign-in by either program serves the other, so switching back needs no new one."""
    for first, second in (("blood", "node"), ("node", "blood")):
        fake = Fake()
        b = Bridge(first, fake)
        try:
            i = b.ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
            visit(b)
            assert "result" in b.answer(i), b.errors()
        finally: b.stop()
        saved = b.saved()
        # Expired, so the second program has to renew what the first one saved.
        saved["expires_at"] = int(time.time() * 1000) - 1000
        b.files()["tokens.json"].write_text(json.dumps(saved))
        c = Bridge(second, fake, port=b.port, root=b.dir)
        try:
            c.hello()
            assert "content" in c.call(), c.errors()
            eq((fake.registered, len(fake.tokens), fake.tokens[-1]["grant_type"]), (1, 2, "refresh_token"))
            assert c.saved()["refresh_token"] == fake.refresh, c.errors()
        finally: c.stop()


def command_line():
    for args in ([], ["http://example.com/mcp"], ["https://a.example", "--nope", "1"]):
        eq(subprocess.run([BLOOD, *args], env={"HOME": str(TMP)}, capture_output=True, timeout=20, stdin=subprocess.DEVNULL, check=False).returncode, 2)


def main():
    failed = 0
    for f, kinds in CASES:
        if ONLY and f.__name__ not in ONLY: continue
        seen = {}
        for kind in kinds:
            if kind == "node" and not REMOTE.exists(): continue
            try: seen[kind] = one(f, kind, Fake())
            except AssertionError as e:
                failed += 1
                print(f"FAIL {f.__name__} [{kind}] {e}")
        want = {k for k in kinds if k != "node" or REMOTE.exists()}
        if set(seen) != want: continue
        # The fake's address differs from run to run.
        text = {k: json.dumps(v, sort_keys=True) for k, v in seen.items()}
        text = {k: re.sub(r"127\.0\.0\.1:\d+|client-new|[0-9a-f]{32}", "X", v) for k, v in text.items()}
        if len(text) == 2 and text["node"] != text["blood"]:
            failed += 1
            print(f"DIFF {f.__name__}\n  node  {text['node'][:700]}\n  blood {text['blood'][:700]}")
        else: print(f"ok   {f.__name__} [{'+'.join(seen)}]")
    for extra in (command_line, handover):
        if ONLY and extra.__name__ not in ONLY: continue
        if extra is handover and not REMOTE.exists(): continue
        try: extra(); print(f"ok   {extra.__name__}")
        except Exception as e:
            failed += 1
            print(f"FAIL {extra.__name__} {type(e).__name__}: {e}")
    print(f"{len(CASES)} cases, {failed} failures")
    sys.exit(1 if failed else 0)


main()
