"""Disposable local pagination target for the signed app. No browser control."""

import json
import secrets
from http.server import BaseHTTPRequestHandler, HTTPServer

PAGE = """<!DOCTYPE html><meta charset=utf-8><title>Library search</title>
<style>
body{margin:0 auto;max-width:840px;font:20px/1.4 system-ui;color:#24314d}
article{padding:22px 12px;border-top:1px solid #ccd}
button{font:inherit;padding:9px 18px;margin:8px;color:#174daa}
nav{display:flex;align-items:center;justify-content:center;margin:30px auto}
footer{height:100px}h1{font-size:30px}a{color:#184e91}
</style>
<h1>Library · Search results</h1>
<main></main><nav><button id=prev>Previous page</button>
<b></b><button id=next>Next page</button></nav><footer>Library catalog</footer>
<script>
let page=1, before=0, timer;
const log = kind => fetch(location.pathname, {method:'POST',body:JSON.stringify(
  [kind,page,Math.round(scrollY),Number(document.querySelector("article").dataset.record)])});
function show(direction) {
  page+=direction;
  document.querySelector("main").innerHTML=Array.from({length:32},(_,i)=>{
    const id=(page-1)*32+i+1;
    return '<article data-record="'+id+'"><a href="#item'+id+'">Volume '+id+'</a> · City guide and travel notes</article>';
  }).join('');
  document.querySelector("b").textContent='Page '+page+' of 8';
  document.querySelector("#prev").disabled=page===1;
  document.querySelector("#next").disabled=page===8;
  scrollTo(0,0);
  requestAnimationFrame(()=>log(direction?'click':'load'));
}
document.querySelector("#prev").onclick=()=>show(-1);
document.querySelector("#next").onclick=()=>show(1);
document.addEventListener('keydown',e=>{
  if(['PageDown','PageUp','End','Home'].includes(e.key))log(e.key);
});
document.addEventListener('scroll',()=>{
  clearTimeout(timer);timer=setTimeout(()=>log('view'),180);
});
show(0);
</script>"""


class Target(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path != self.server.path:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(PAGE.encode())

    def do_POST(self):
        if self.path != self.server.path or self.headers.get("Origin") != self.server.origin:
            self.send_error(403)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size < 96:
                raise ValueError
            kind, page, y, record = json.loads(self.rfile.read(size))
            if kind not in ["PageDown", "PageUp", "End", "Home", "view", "load", "click"]:
                raise ValueError
            if not all(type(n) is int for n in (page, y, record)):
                raise ValueError
            if not 1 <= page <= 8 or not 0 <= y < 10000 or record != 1 + 32 * (page - 1):
                raise ValueError
        except (ValueError, TypeError):
            self.send_error(400)
            return
        print(kind, page, y, record, flush=True)
        self.send_response(204)
        self.end_headers()


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 0), Target) as server:
        server.path = "/" + secrets.token_hex(12)
        server.origin = f"http://127.0.0.1:{server.server_port}"
        print(server.origin + server.path, flush=True)
        server.serve_forever()
