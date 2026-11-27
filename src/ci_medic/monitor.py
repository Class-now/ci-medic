"""Live monitor: one page on http://localhost:8765 streaming the trace over SSE, with a STOP button."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>ci-medic monitor</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root{--bg:#0d1117;--fg:#e6edf3;--mute:#8b949e;--ok:#3fb950;--bad:#f85149;--warn:#d29922;--acc:#58a6ff;--card:#161b22;--line:#30363d}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
header{display:flex;gap:16px;align-items:center;padding:12px 16px;border-bottom:1px solid var(--line);position:sticky;top:0;background:var(--bg);flex-wrap:wrap}
h1{font-size:16px;margin:0}#state{color:var(--acc)}
.meter{flex:1;min-width:180px}.bar{height:8px;background:var(--line);border-radius:4px;overflow:hidden}.bar i{display:block;height:100%;background:var(--acc);width:0}
#stop{background:var(--bad);color:#fff;border:0;border-radius:6px;padding:10px 22px;font:700 15px inherit;cursor:pointer}
#stop:disabled{opacity:.4;cursor:default}
main{padding:8px 16px}.ev{display:grid;grid-template-columns:70px 100px 1fr;gap:8px;padding:5px 0;border-bottom:1px solid var(--line);word-break:break-word}
.t{color:var(--mute)}.k{font-weight:700}.guard .k,.killed .k,.cancelled .k{color:var(--bad)}.decide .k{color:var(--warn)}.end .k{color:var(--ok)}.tool_call .k{color:var(--acc)}
</style></head><body>
<header><h1>ci-medic</h1><span id="state">connecting…</span>
<div class="meter"><div id="cost">$0.0000 / $0.50 · step 0</div><div class="bar"><i id="fill"></i></div></div>
<button id="stop">STOP</button></header><main id="log"></main>
<script>
const log=document.getElementById('log'),st=document.getElementById('state'),btn=document.getElementById('stop');
const es=new EventSource('/events');
es.onopen=()=>st.textContent='running';
es.onmessage=m=>{const e=JSON.parse(m.data);const d=document.createElement('div');d.className='ev '+e.kind;
 const rest=Object.assign({},e);['ts','t','run_id','kind'].forEach(k=>delete rest[k]);
 let txt=e.kind==='decide'?e.text:e.kind==='tool_call'?e.tool+' '+JSON.stringify(e.input):e.kind==='tool_result'?e.tool+(e.ok?' ok ':' ERR ')+(e.summary||''):JSON.stringify(rest);
 d.innerHTML='<span class=t></span><span class=k></span><span class=x></span>';d.children[0].textContent=e.t.toFixed(2)+'s';d.children[1].textContent=e.kind;d.children[2].textContent=txt;
 log.appendChild(d);window.scrollTo(0,document.body.scrollHeight);
 if(e.kind==='budget'){document.getElementById('cost').textContent='$'+e.cost_usd.toFixed(4)+' / $'+e.cost_cap_usd.toFixed(2)+' · step '+e.steps;document.getElementById('fill').style.width=Math.min(100,100*e.cost_usd/e.cost_cap_usd)+'%'}
 if(e.kind==='end'||e.kind==='killed'){st.textContent=e.kind==='killed'?'killed ('+e.stop_latency_s+' s)':'finished: '+e.outcome;btn.disabled=true;es.close()}};
btn.onclick=()=>{btn.disabled=true;fetch('/stop',{method:'POST'}).then(()=>st.textContent='stopping…')};
</script></body></html>"""


def serve(trace, kill, port: int = 8765) -> ThreadingHTTPServer | None:
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # quiet
            pass

        def do_GET(self):
            if self.path == "/":
                body = PAGE.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                q = trace.subscribe()
                try:
                    while True:
                        ev = q.get()
                        if ev is None:
                            break
                        self.wfile.write(f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode())
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
            else:
                self.send_error(404)

        def do_POST(self):
            if self.path == "/stop":
                kill.trigger("monitor STOP button")
                self.send_response(204)
                self.end_headers()
            else:
                self.send_error(404)

    try:
        srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    except OSError as e:
        print(f"[ci-medic] monitor not started on port {port}: {e}")
        return None
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
