/* 率土之滨对战模拟器 · GitHub Pages 静态版引导（Pyodide 浏览器内运行 Python + SQLite） */
(function(){
  const BUNDLE_REV = "20261226b";
  // iOS 26 WebKit 兼容：CPython 通过 /iPad|iPhone|iPod/.test(navigator.platform)
  // 判断是否跳过 iOS 上有缺陷的 wasm-gc trampoline；新版本 iOS 上该值可能变为
  // MacIntel 导致误判并卡死在 loadPyodide，强制回退为 iPhone 走 JS trampoline。
  try {
    const ua = navigator.userAgent || "";
    if (/iPad|iPhone|iPod/.test(ua) ||
        (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1)) {
      Object.defineProperty(navigator, "platform", {value: "iPhone", configurable: true});
    }
  } catch(_) {}

  const MIRRORS = [
    new URL("pyodide-0270/", location.href).href,
    "https://cdn.jsdelivr.net/pyodide/v0.27.0/full/",
    "https://fastly.jsdelivr.net/pyodide/v0.27.0/full/"
  ];
  const loader = document.createElement("div");
  loader.id = "stzb-loader";
  loader.style.cssText = "position:fixed;inset:0;z-index:99999;display:flex;align-items:center;" +
    "justify-content:center;background:#0a1310ee;color:#e7d39a;font:15px/1.7 system-ui,sans-serif;text-align:center;padding:24px";
  loader.innerHTML = '<div><div style="font-size:22px;font-weight:700;letter-spacing:2px">率土之滨对战模拟器</div>' +
    '<div id="stzb-loader-msg" style="margin-top:12px;color:#a9b8ae">正在启动浏览器战斗引擎…</div></div>';
  document.documentElement.appendChild(loader);
  const msg = id => { const e = document.getElementById("stzb-loader-msg"); if(e) e.textContent = id; };

  let readyResolve, readyReject;
  window.__stzbReady = new Promise((res, rej) => { readyResolve = res; readyReject = rej; });

  const PY_BOOT = `
import io, os, sys, zipfile
os.makedirs("/drive", exist_ok=True)
with zipfile.ZipFile("/engine_bundle.dat") as z:
    z.extractall("/drive")
sys.path.insert(0, "/drive/engine")
os.chdir("/drive/engine")
import server as _server

def __stzb_dispatch(method, path, body_text):
    h = _server.Handler.__new__(_server.Handler)
    body = (body_text or "").encode("utf-8")
    h.path = path
    h.command = method
    h.rfile = io.BytesIO(body)
    h.wfile = io.BytesIO()
    h.headers = {"Content-Length": str(len(body))}
    h._status = 200
    def _send(code, payload, ctype="application/json; charset=utf-8"):
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        h._status = code
        try:
            h.wfile.write(payload)
        except Exception:
            pass
    h._send = _send
    _handler = {
        "GET": h.do_GET, "POST": h.do_POST,
        "PUT": h.do_PUT, "DELETE": h.do_DELETE,
    }.get(method.upper())
    if _handler is None:
        h._send(405, '{"error":"method not allowed"}')
    else:
        _handler()
    return h._status, h.wfile.getvalue().decode("utf-8")
`;

  async function loadPyodideRuntime(){
    let last = null;
    const slow = setTimeout(()=>msg("正在加载 Python 运行环境（手机首次约需 20–40 秒）…"), 12000);
    const stuck = setTimeout(()=>msg("加载较慢：若超过 60 秒仍卡住，请截图本页反馈（platform=" + (navigator.platform||"?") + "）"), 35000);
    try {
      for(const base of MIRRORS){
        try {
          msg("正在加载 Python 运行环境…");
          await new Promise((res, rej)=>{
            const s = document.createElement("script");
            s.src = base + "pyodide.js";
            s.onload = res;
            s.onerror = () => rej(new Error("script load failed"));
            document.head.appendChild(s);
          });
          const py = await window.loadPyodide({indexURL: base});
          return py;
        } catch(e){
          last = e;
          console.warn("Pyodide mirror failed:", base, e);
        }
      }
      throw last;
    } finally {
      clearTimeout(slow);
      clearTimeout(stuck);
    }
  }

  (async function(){
    try {
      const py = await loadPyodideRuntime();
      msg("正在下载战斗目录与 SQLite 数据库…");
      const buf = await window.fetch("engine_bundle.dat?r=" + BUNDLE_REV);
      if(!buf.ok) throw new Error("engine_bundle.dat HTTP " + buf.status);
      py.FS.writeFile("/engine_bundle.dat", new Uint8Array(await buf.arrayBuffer()));
      msg("正在加载 SQLite 扩展…");
      await py.loadPackage("sqlite3");
      msg("正在初始化战斗引擎…");
      await py.runPythonAsync(PY_BOOT);
      const fn = py.globals.get("__stzb_dispatch");
      window.__stzbCall = (method, url, body) => {
        const r = fn(method, url, body || "");
        return {status: Number(r[0]), text: String(r[1])};
      };
      // 引擎就绪后再接管 /api/*，避免干扰 Pyodide 自身资源加载
      const nativeFetch = window.fetch.bind(window);
      window.fetch = async function(input, init){
        const url = typeof input === "string" ? input : (input && input.url) || "";
        if(!url.startsWith("/api/")) return nativeFetch(input, init);
        const method = ((init && init.method) || (input && input.method) || "GET").toUpperCase();
        const body = (init && typeof init.body === "string") ? init.body : "";
        try {
          const out = window.__stzbCall(method, url, body);
          return new Response(out.text, {status: out.status,
            headers: {"Content-Type": "application/json; charset=utf-8"}});
        } catch(err){
          return new Response(JSON.stringify({error: String(err)}), {status: 500,
            headers: {"Content-Type": "application/json; charset=utf-8"}});
        }
      };
      readyResolve();
      loader.style.opacity = "0";
      loader.style.transition = "opacity .35s";
      setTimeout(() => loader.remove(), 400);
    } catch(err){
      console.error(err);
      msg("引擎加载失败：" + err + "（请检查网络后刷新页面）");
      readyReject(err);
    }
  })();
})();
