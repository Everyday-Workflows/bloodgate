#!/usr/bin/env python3
"""Compare mcp-proxy and the Blood gateway in front of the same stand-in MCP server.

Usage: mcp_gateway.py BLOOD_BINARY [CASE...]

mcp-proxy runs where it is installed. Elsewhere Blood is only held to what each case states.
"""
# The harness reports whatever a case raises, so that one failure does not hide the rest.
# pylint: disable=broad-exception-caught
# ruff: noqa: BLE001
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

BLOOD = Path(sys.argv[1]).resolve()
ONLY = sys.argv[2:]
PROXY = Path(os.environ["MCP_PROXY_BIN"]) if os.environ.get("MCP_PROXY_BIN") else Path("/nonexistent")
TMP = Path(tempfile.mkdtemp(prefix="gateway-parity-"))
KEY = "gateway-key"

FAKE = r'''#!/usr/bin/python3 -B
import json, os, sys, threading, time
log, lock = open(sys.argv[1], "a"), threading.Lock()
def note(**k):
    with lock: log.write(json.dumps(k) + "\n"); log.flush()
def out(**m):
    with lock: sys.stdout.write(json.dumps({"jsonrpc": "2.0", **m}) + "\n"); sys.stdout.flush()
asked, answers = {}, {}
def ask(i, method):
    asked[i] = threading.Event()
    out(id=i, method=method)
    asked[i].wait(5)
    return answers.get(i)
def schema(): return {"type": "object", "properties": {"mode": {"type": "string"}, "seconds": {"type": "number"}, "tag": {"type": "string"}}}
def tool(n): return {"name": n, "description": "Does a thing é", "inputSchema": schema(), "annotations": {"readOnlyHint": True}}
note(env=sorted(os.environ))
def call(m):
    p, i = m["params"], m["id"]
    a = p.get("arguments") or {}
    mode = a.get("mode")
    token = (p.get("_meta") or {}).get("progressToken")
    if mode == "die": os._exit(1)
    if mode == "flood":
        with lock:
            try:
                chunk = "x" * (1024 * 1024)
                for _ in range(70): sys.stdout.write(chunk); sys.stdout.flush()
            except BrokenPipeError: pass
        return
    if mode in ("hang", "progress"):
        for step in range(3):
            if mode == "progress" and token is not None: out(method="notifications/progress", params={"progressToken": token, "progress": step + 1, "total": 3, "message": a.get("tag", "")})
            time.sleep(a.get("seconds", 0.6) / 3)
    if mode == "refuse": return out(id=i, error={"code": -32602, "message": "bad é", "data": {"why": "x"}})
    text = json.dumps([p["name"], a], sort_keys=True)
    if mode == "big": text = "é" * 1500000
    if mode == "chat":
        out(method="notifications/message", params={"level": "info", "data": "x"})
        with lock: sys.stdout.write("not json\n\n")
        text = json.dumps([ask("q", "ping").get("result"), ask(7, "roots/list")["error"]["code"]])
    r = {"content": [{"type": "text", "text": text}]}
    if mode == "bad": r["isError"] = True
    if mode == "plain": r["structuredContent"] = {"n": 1.50, "big": 9007199254740993, "s": "\u2028"}
    out(id=i, result=r)
    if mode == "later": time.sleep(0.2); os._exit(1)
for line in sys.stdin:
    m = json.loads(line)
    note(got=m.get("method"), id=m.get("id"), params=m.get("params"))
    if "method" not in m:
        answers[m["id"]] = m; asked[m["id"]].set(); continue
    if "id" not in m: continue
    p, ok = m.get("params") or {}, lambda r: out(id=m["id"], result=r)
    if m["method"] == "initialize":
        time.sleep(float(os.environ.get("SLOW_START", "0")))
        ok({"protocolVersion": p["protocolVersion"], "capabilities": {"tools": {"listChanged": True}, "prompts": {"listChanged": True}, "resources": {"listChanged": True, "subscribe": True}}, "serverInfo": {"name": "fake-mcp", "version": "1.2.3"}, "instructions": "Build é parts."})
    elif m["method"] == "ping": ok({})
    elif m["method"] == "tools/list":
        if p.get("cursor"): ok({"tools": [tool("two")]})
        else: ok({"tools": [tool("one")], "nextCursor": "next"})
    elif m["method"] == "prompts/list": ok({"prompts": [{"name": "p1"}]})
    elif m["method"] == "prompts/get": ok({"messages": [{"role": "user", "content": {"type": "text", "text": p["name"]}}]}) if p["name"] == "p1" else out(id=m["id"], error={"code": -32602, "message": "no such prompt"})
    elif m["method"] == "resources/list": ok({"resources": [{"uri": "a:b", "name": "r1"}]})
    elif m["method"] == "resources/templates/list": out(id=m["id"], error={"code": -32601, "message": "none"})
    elif m["method"] == "resources/read": ok({"contents": [{"uri": p["uri"], "text": "é"}]})
    elif m["method"] == "tools/call": threading.Thread(target=call, args=(m,), daemon=True).start()
    else: out(id=m["id"], error={"code": -32601, "message": "Method not found"})
'''


def eq(a, b): assert a == b, f"\n  got  {a!r}\n  want {b!r}"


def free():
    with socket.socket() as s: s.bind(("127.0.0.1", 0)); return s.getsockname()[1]


class Client:
    def __init__(self, port, sid=None, version="2025-06-18"):
        self.url, self.sid, self.n, self.notes = f"http://127.0.0.1:{port}/mcp", sid, 0, []
        if sid is None:
            self.hello = self.ask("initialize", {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
            self.say("notifications/initialized")

    def http(self, method, body=None, path="/mcp", timeout=60, **heads):
        h = {"X-API-Key": KEY, "Content-Type": "application/json", "Accept": "application/json, text/event-stream", **({"Mcp-Session-Id": self.sid} if self.sid else {}), **{k.replace("_", "-"): v for k, v in heads.items()}}
        r = urllib.request.Request(self.url.replace("/mcp", path), body, {k: v for k, v in h.items() if v is not None}, method=method)
        try:
            with urllib.request.urlopen(r, timeout=timeout) as got: return got.status, got.headers, got.read().decode()
        except urllib.error.HTTPError as e: return e.code, e.headers, e.read().decode()

    def ask(self, method, params=None, rid=None, **k):
        self.n += 1
        rid = self.n if rid is None else rid
        status, heads, text = self.http("POST", json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, **({} if params is None else {"params": params})}).encode(), **k)
        assert status == 200, (status, text)
        self.sid = heads.get("Mcp-Session-Id") or self.sid
        if "event-stream" in heads["Content-Type"]:
            sent = [json.loads(l[6:]) for l in text.split("\n") if l.startswith("data: ")]
            self.notes, m = sent[:-1], sent[-1]
        else: m = json.loads(text)
        eq(m["id"], rid)
        return m["result"] if "result" in m else m["error"]

    def say(self, method, params=None): eq(self.http("POST", json.dumps({"jsonrpc": "2.0", "method": method, "params": params or {}}).encode())[0], 202)

    def call(self, **a): return self.ask("tools/call", {"name": "one", "arguments": a})

    def text(self, **a): return self.call(**a)["content"][0]["text"]


class Gateway:
    def __init__(self, kind, env=None, connect=None):
        self.kind, self.port = kind, free()
        self.dir = Path(tempfile.mkdtemp(prefix=kind + "-", dir=TMP))
        (self.dir / "fake").write_text(FAKE); (self.dir / "fake").chmod(0o755)
        self.log_path = self.dir / "log"
        self.log_path.write_text("")
        server = [str(self.dir / "fake"), str(self.log_path)]
        extra = ["--connect-seconds", str(connect)] if connect else []
        if kind == "blood": cmd = [str(BLOOD), f"127.0.0.1:{self.port}", *extra, "--", *server]
        else: cmd = ["/usr/bin/node", str(PROXY), "--port", str(self.port), "--host", "127.0.0.1", "--", *server]
        # The program keeps its own copy of the log file.
        with open(self.dir / "err", "w") as err: self.p = subprocess.Popen(cmd, env={"PATH": "/usr/bin:/bin", "HOME": str(self.dir), "MCP_PROXY_API_KEY": KEY, "OTHER": "kept", **(env or {})}, stdout=err, stderr=err)

    def ready(self):
        until = time.time() + 20
        while True:
            try: socket.create_connection(("127.0.0.1", self.port), 1).close(); return self
            except OSError:
                assert self.p.poll() is None and time.time() < until, self.errors()
                time.sleep(0.05)

    def errors(self): return (self.dir / "err").read_text()
    def log(self): return [json.loads(l) for l in self.log_path.read_text().splitlines()]
    def got(self, method): return [l for l in self.log() if l.get("got") == method]
    def stop(self):
        self.p.kill(); self.p.wait()
    def client(self, **k): return Client(self.port, **k)


def together(*calls):
    out, errors = [None] * len(calls), []
    def run(i, f):
        try: out[i] = f()
        except Exception as e: errors.append(e)
    threads = [threading.Thread(target=run, args=(i, f)) for i, f in enumerate(calls)]
    for t in threads: t.start()
    for t in threads: t.join(30)
    if errors: raise errors[0]
    return out


def soon(f, want, seconds=10):
    until = time.time() + seconds
    while True:
        got = f()
        if got == want or time.time() > until: return eq(got, want)
        time.sleep(0.05)


CASES = []
def case(*kinds):
    def add(f):
        CASES.append((f, kinds or ("node", "blood")))
        return f
    return add


@case()
def greeting(g):
    c = g.client()
    h = c.hello
    return [h["protocolVersion"], h["serverInfo"], h["instructions"], sorted(h["capabilities"])]


@case("blood")
def capabilities_promise_no_messages(g):
    caps = g.client().hello["capabilities"]
    eq(caps, {"tools": {"listChanged": False}, "prompts": {"listChanged": False}, "resources": {"listChanged": False, "subscribe": False}})


@case("blood")
def versions(g):
    eq(g.client(version="2024-11-05").hello["protocolVersion"], "2024-11-05")
    eq(g.client(version="1999-01-01").hello["protocolVersion"], "2025-11-25")


@case()
def lists(g):
    c = g.client()
    # mcp-proxy gathers the pages into one, and Blood passes them on as they are.
    tools, page = [], c.ask("tools/list")
    while True:
        tools += page["tools"]
        if not page.get("nextCursor"): break
        page = c.ask("tools/list", {"cursor": page["nextCursor"]})
    names = [[t["name"], t["description"], t["inputSchema"], t["annotations"]] for t in tools]
    return [names, c.ask("prompts/list")["prompts"], c.ask("resources/list")["resources"], c.ask("prompts/get", {"name": "p1"}), c.ask("resources/read", {"uri": "a:b"})["contents"]]


@case()
def errors_pass(g):
    c = g.client()
    return [c.call(mode="refuse")["code"], "bad é" in c.call(mode="refuse")["message"], c.ask("prompts/get", {"name": "p2"})["code"], c.ask("resources/templates/list")["code"], c.ask("nothing/here")["code"], c.ask("ping")]


@case()
def results(g):
    c = g.client()
    return [c.call(tag="é"), c.call(mode="bad"), len(c.text(mode="big"))]


@case("blood")
def numbers_keep_their_digits(g):
    c = g.client()
    r = c.call(mode="plain")["structuredContent"]
    eq((r["big"], r["n"], r["s"]), (9007199254740993, 1.5, "\u2028"))


@case("blood")
def json_reply_when_no_stream_is_taken(g):
    c = g.client()
    status, heads, text = c.http("POST", json.dumps({"jsonrpc": "2.0", "id": "a", "method": "tools/call", "params": {"name": "one"}}).encode(), Accept="application/json")
    eq((status, heads["Content-Type"], json.loads(text)["id"]), (200, "application/json", "a"))


@case()
def progress_keeps_the_clients_token(g):
    c = g.client()
    c.ask("tools/call", {"name": "one", "arguments": {"mode": "progress", "tag": "mine"}, "_meta": {"progressToken": "tok"}})
    return [[n["params"]["progressToken"], n["params"]["progress"], n["params"]["message"]] for n in c.notes]


@case()
def two_clients_do_not_cross(g):
    a, b = g.client(), g.client()
    def ask(c, tag, seconds):
        r = c.ask("tools/call", {"name": "one", "arguments": {"mode": "progress", "tag": tag, "seconds": seconds}, "_meta": {"progressToken": 1}}, rid=5)
        return [r["content"][0]["text"], sorted({n["params"]["message"] for n in c.notes}), len(c.notes)]
    return together(lambda: ask(a, "a", 1.2), lambda: ask(b, "b", 0.3))


@case()
def calls_run_together(g):
    a, b = g.client(), g.client()
    at = time.time()
    order = []
    def slow(): a.call(mode="hang", seconds=2); order.append("slow")
    def quick(): time.sleep(0.3); b.call(); order.append("quick")
    together(slow, quick)
    assert time.time() - at < 3.5
    return order


@case("blood")
def many_at_once(g):
    clients = [g.client() for _ in range(40)]
    out = together(*[lambda c=c, i=i: json.loads(c.text(mode="hang", seconds=0.5, tag=str(i)))[1]["tag"] for i, c in enumerate(clients)])
    eq(out, [str(i) for i in range(40)])


@case("blood")
def cancelling_reaches_the_server(g):
    a, b = g.client(), g.client()
    def call():
        status, _, text = a.http("POST", json.dumps({"jsonrpc": "2.0", "id": 77, "method": "tools/call", "params": {"name": "one", "arguments": {"mode": "hang", "seconds": 20}}}).encode())
        return status, [l for l in text.split("\n") if l.startswith("data: ")]
    def cancel():
        time.sleep(0.5)
        # Another client's notice for the same id is not this one's.
        b.say("notifications/cancelled", {"requestId": 77})
        time.sleep(0.5)
        eq(g.got("notifications/cancelled"), [])
        a.say("notifications/cancelled", {"requestId": 77})
    at = time.time()
    out, _ = together(call, cancel)
    eq(out, (200, []))
    assert time.time() - at < 5
    asked = g.got("tools/call")[-1]["id"]
    soon(lambda: [l["params"]["requestId"] for l in g.got("notifications/cancelled")], [asked])
    eq(a.text(), '["one", {}]')


@case()
def the_server_may_ping_and_is_refused_the_rest(g):
    return g.client().text(mode="chat")


@case("blood")
def the_key_is_not_handed_on(g):
    g.client()
    env = g.log()[0]["env"]
    assert "OTHER" in env and "MCP_PROXY_API_KEY" not in env, env


@case("blood")
def guarded(g):
    c = g.client()
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
    eq([c.http("POST", body, X_API_Key="no")[0], c.http("POST", body, X_API_Key=None)[0]], [401, 401])
    # Unauthenticated request with declared large body and no body sent is rejected at the headers.
    at = time.time()
    with socket.create_connection(("127.0.0.1", g.port), 5) as s:
        s.sendall(b"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: 4194304\r\n\r\n")
        s.settimeout(3)
        head = s.recv(4096).decode(errors="replace")
    assert head.startswith("HTTP/1.1 401 ") and time.time() - at < 2, (head, time.time() - at)
    eq(c.http("GET", None, "/ping", X_API_Key=None)[::2], (200, "pong"))
    eq([c.http("GET")[0], c.http("GET", None, "/other")[0], c.http("GET", None, "/sse")[0]], [405, 404, 404])
    eq([c.http("POST", b"{")[0], c.http("POST", b"[]")[0], c.http("POST", body, Content_Type="text/plain")[0]], [400, 400, 415])
    eq(c.http("POST", json.dumps({"jsonrpc": "2.0", "id": 9, "result": {}}).encode())[0], 202)
    eq(c.ask("server/discover", {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}})["code"], -32601)
    eq(c.http("DELETE")[0], 200)
    eq(len(g.got("tools/list")), 0)
    eq(len(g.got("server/discover")), 0)


@case("blood")
def empty_session_cannot_cancel_another_caller(g):
    a, b = g.client(sid=""), g.client(sid="")
    def call(): return a.ask("tools/call", {"name": "one", "arguments": {"mode": "hang", "seconds": 1.0, "tag": "kept"}}, rid=77)
    def cancel():
        time.sleep(0.2)
        b.say("notifications/cancelled", {"requestId": 77})
    r, _ = together(call, cancel)
    eq(json.loads(r["content"][0]["text"])[1]["tag"], "kept")
    eq(g.got("notifications/cancelled"), [])


@case("blood")
def oversized_child_output_ends_the_gateway(g):
    c = g.client()
    r = c.call(mode="flood")
    eq(r, {"code": -32603, "message": "The server has ended."})
    soon(lambda: g.p.poll(), 1)


@case("blood")
def a_session_from_before_a_restart_still_works(g):
    old = g.client(sid="11111111-2222-3333-4444-555555555555")
    eq(old.text(), '["one", {}]')


@case()
def the_gateway_ends_with_its_server(g):
    c = g.client()
    c.call(mode="later")
    soon(lambda: g.p.poll() is not None, True)
    return g.p.returncode != 0


@case("blood")
def a_call_in_hand_hears_that_the_server_ended(g):
    a, b = g.client(), g.client()
    def die(): time.sleep(0.5); b.http("POST", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "one", "arguments": {"mode": "die"}}}).encode())
    r, _ = together(lambda: a.call(mode="hang", seconds=20), die)
    eq(r, {"code": -32603, "message": "The server has ended."})
    soon(lambda: g.p.poll(), 1)


def blood_only():
    for args in ([], ["127.0.0.1:1"], ["127.0.0.1:1", "--"], ["nowhere", "--", "x"], ["127.0.0.1:1", "--connect-seconds", "0", "--", "x"]):
        eq(subprocess.run([BLOOD, *args], env={"MCP_PROXY_API_KEY": "k"}, capture_output=True, timeout=20, check=False).returncode, 2)
    eq(subprocess.run([BLOOD, "127.0.0.1:1", "--", "/bin/true"], env={}, capture_output=True, timeout=20, check=False).returncode, 2)
    g = Gateway("blood", env={"SLOW_START": "3"}, connect=1)
    eq(g.p.wait(20), 1)
    assert "did not start" in g.errors(), g.errors()
    g = Gateway("blood", env={"SLOW_START": "2"}).ready()
    try: eq(g.client().text(), '["one", {}]')
    finally: g.stop()


def main():
    failed = 0
    for f, kinds in CASES:
        if ONLY and f.__name__ not in ONLY: continue
        seen = {}
        for kind in kinds:
            if kind == "node" and not PROXY.exists(): continue
            g = Gateway(kind)
            try: seen[kind] = f(g.ready())
            except Exception as e:
                failed += 1
                print(f"FAIL {f.__name__} [{kind}] {type(e).__name__}: {e}\n{g.errors()[-1500:]}")
            finally: g.stop()
        if len(seen) == 2 and seen["node"] != seen["blood"]:
            failed += 1
            print(f"DIFF {f.__name__}\n  node  {str(seen['node'])[:600]}\n  blood {str(seen['blood'])[:600]}")
        else: print(f"ok   {f.__name__} [{'+'.join(seen)}]")
    if not ONLY:
        try: blood_only(); print("ok   command_line_and_start [blood]")
        except Exception as e:
            failed += 1
            print(f"FAIL command_line_and_start {type(e).__name__}: {e}")
    print(f"{len(CASES)} cases, {failed} failures")
    sys.exit(1 if failed else 0)


main()
