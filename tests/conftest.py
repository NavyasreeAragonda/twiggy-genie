import json, os, socket, sys, tempfile, threading, time, urllib.error, urllib.request
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.update(TWIGGY_DB=os.path.join(tempfile.mkdtemp(), "t.db"), TWIGGY_NOW="13:00", TWIGGY_EVAL="1", TWIGGY_SYNTHETIC="1")
import pytest, uvicorn

@pytest.fixture(scope="session")
def base():
    from twiggy.app import app
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")); threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started: time.sleep(.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True

@pytest.fixture(scope="session")
def api(base):
    def call(method, path, body=None, tok=None):
        r = urllib.request.Request(base + path, json.dumps(body).encode() if body is not None else None, {"Authorization": f"Bearer {tok}"} if tok else {}, method=method)
        try:
            with urllib.request.urlopen(r) as f: return f.status, json.load(f)
        except urllib.error.HTTPError as e: return e.code, json.loads(e.read() or b"{}")
    return call

@pytest.fixture()
def mk(api):
    def make(diet="nonveg", allergens=(), city="Bengaluru", budget=500):
        st, j = api("POST", "/api/eval/token", {"diet": diet, "allergens": list(allergens), "city": city, "budget": budget}); assert st == 200
        return j["token"]
    return make

@pytest.fixture(scope="session")
def mcp(base):
    import asyncio
    from mcp import ClientSession
    from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
    async def _go(tok, calls):
        out = []
        async with streamable_http_client(base + "/mcp", http_client=create_mcp_http_client(headers={"Authorization": f"Bearer {tok}"})) as (r, w, *_):
            async with ClientSession(r, w) as s:
                await s.initialize()
                for name, args in calls: out.append(await s.call_tool(name, args) if name != "__list__" else await s.list_tools())
        return out
    def run(tok, name, args=None): return asyncio.run(_go(tok, [(name, args or {})]))[0]
    run.structured = lambda tok, name, args=None: run(tok, name, args).structured_content
    return run
