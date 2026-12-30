/* 率土之滨对战模拟器 · GitHub Pages 静态版引导（Pyodide 浏览器内运行 Python + SQLite） */
(function(){
  const BUNDLE_REV = "20261230b";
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

  // 后台可配置的战斗规则（L1 全局规则 + L2 战法覆盖）：优先读服务端接口，
  // 静态托管（GitHub Pages）回退到随包发布的 engine_rules.json 快照。
  async function loadEngineConfig(){
    let data = null;
    try{
      const r = await window.fetch("/local-api/rules", {cache: "no-store"});
      if(r && r.ok){
        const ct = (r.headers && r.headers.get("content-type")) || "";
        if(ct.indexOf("json") >= 0) data = await r.json();
      }
    }catch(_){}
    if(!data || data.ok === false || !data.rules){
      try{
        const r = await window.fetch("engine_rules.json?r=" + BUNDLE_REV, {cache: "no-store"});
        if(r && r.ok) data = await r.json();
      }catch(_){}
    }
    if(data && data.rules){
      window.STZB_RULES = data.rules || {};
      window.STZB_TACTIC_OVERRIDES = data.overrides || {};
      window.STZB_RULES_REV = data.rev || 0;
    }
  }

  const PY_EXTRACT = `
import io, os, sys, zipfile
os.makedirs("/drive", exist_ok=True)
with zipfile.ZipFile("/engine_bundle.dat") as z:
    z.extractall("/drive")
sys.path.insert(0, "/drive/engine")
os.chdir("/drive/engine")
`;

  const PY_BOOT = `
import server as _server

# 仅持久化用户自有实例表（阵容 / 宝物 / 兵种配置），与引擎版本解耦，
# 体积仅数十 KB，避免移动端整库二进制快照写入失败或版本更新时清空。
_USER_TABLES = ("instance_team", "instance_team_slot", "instance_treasure", "instance_troop_config")

def __stzb_export_user():
    import json as _json
    c = _server.db_sqlite.connect()
    out = {}
    for _t in _USER_TABLES:
        _cols = [r[1] for r in c.execute("PRAGMA table_info(%s)" % _t)]
        out[_t] = [dict(zip(_cols, _row)) for _row in c.execute("SELECT * FROM %s" % _t)]
    return _json.dumps(out, ensure_ascii=False, separators=(",", ":"))

def __stzb_import_user(js):
    import json as _json
    _data = _json.loads(js or "{}")
    c = _server.db_sqlite.connect()
    with _server.db_sqlite._LOCK:
        # 先删子表再删主表，导入时先主表后子表，满足外键约束
        for _t in ("instance_team_slot", "instance_treasure", "instance_troop_config", "instance_team"):
            c.execute("DELETE FROM %s" % _t)
        for _t in _USER_TABLES:
            _rows = _data.get(_t) or []
            if not _rows:
                continue
            _cols = list(_rows[0].keys())
            _sql = "INSERT INTO %s(%s) VALUES(%s)" % (
                _t, ",".join(_cols), ",".join(["?"] * len(_cols)))
            c.executemany(_sql, [tuple(_r.get(_k) for _k in _cols) for _r in _rows])
        c.commit()
        _server.db_sqlite._bump_version_locked()
    return True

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

  // 每个浏览器独享一份 IndexedDB 用户实例库（阵容 / 宝物 / 兵种配置）：
  // 与引擎版本解耦，刷新、重开、引擎升级后均自动恢复；跨浏览器/设备互不相通。
  const DB_NAME = "stzb_user_store_v2", STORE = "state", DATA_FORMAT = 1;
  function idbOpen(name){
    return new Promise(resolve=>{
      try{
        const req = indexedDB.open(name, 1);
        req.onupgradeneeded = ()=>{ if(!req.result.objectStoreNames.contains(STORE)) req.result.createObjectStore(STORE); };
        req.onerror = ()=>resolve(null);
        req.onsuccess = ()=>resolve(req.result);
      }catch(_){ resolve(null); }
    });
  }
  function idbGet(key, name){
    return new Promise(resolve=>{
      idbOpen(name || DB_NAME).then(db=>{
        if(!db) return resolve(null);
        try{
          const tx = db.transaction(STORE, "readonly");
          const g = tx.objectStore(STORE).get(key);
          g.onsuccess = ()=>{ db.close(); resolve(g.result || null); };
          g.onerror = ()=>{ db.close(); resolve(null); };
        }catch(_){ db.close(); resolve(null); }
      });
    });
  }
  function idbPut(key, val, name){
    return new Promise(resolve=>{
      idbOpen(name || DB_NAME).then(db=>{
        if(!db) return resolve(false);
        try{
          const tx = db.transaction(STORE, "readwrite");
          tx.objectStore(STORE).put(val, key);
          tx.oncomplete = ()=>{ db.close(); resolve(true); };
          tx.onerror = ()=>{ db.close(); resolve(false); };
        }catch(_){ db.close(); resolve(false); }
      });
    });
  }
  function saveNotice(ok){
    if(!ok){
      console.error("个人配置保存失败");
      const t = document.getElementById("toast");
      if(t){
        t.textContent = "个人配置保存失败：请勿使用无痕模式，并允许本站存储数据";
        t.classList.remove("hidden");
        clearTimeout(window.__stzbToastTimer);
        window.__stzbToastTimer = setTimeout(()=>t.classList.add("hidden"), 5000);
      }
    }
  }

  (async function(){
    try {
      await loadEngineConfig();
      const py = await loadPyodideRuntime();
      msg("正在下载战斗目录与 SQLite 数据库…");
      const buf = await window.fetch("engine_bundle.dat?r=" + BUNDLE_REV);
      if(!buf.ok) throw new Error("engine_bundle.dat HTTP " + buf.status);
      py.FS.writeFile("/engine_bundle.dat", new Uint8Array(await buf.arrayBuffer()));
      msg("正在加载 SQLite 扩展…");
      await py.loadPackage("sqlite3");
      msg("正在初始化战斗引擎…");
      await py.runPythonAsync(PY_EXTRACT);
      await py.runPythonAsync(PY_BOOT);
      const fn = py.globals.get("__stzb_dispatch");
      const exportFn = py.globals.get("__stzb_export_user");
      const importFn = py.globals.get("__stzb_import_user");
      let saved = await idbGet("db");
      if(saved && saved.format === DATA_FORMAT && typeof saved.data === "string"){
        importFn(saved.data);
        msg("正在恢复个人阵容与宝物数据…");
      } else if(!saved){
        // 从旧版整库快照一次性迁移个人实例数据，避免升级丢配置
        const legacy = await idbGet("db", "stzb_user_store_v1");
        if(legacy && legacy.bytes && legacy.bytes.length){
          try{
            py.FS.writeFile("/drive/engine/data/stzb.sqlite3", new Uint8Array(legacy.bytes));
            for(const suf of ["-wal","-shm"]){
              try{ py.FS.unlink("/drive/engine/data/stzb.sqlite3" + suf); }catch(_){}
            }
            saved = {format: DATA_FORMAT, data: exportFn()};
            await idbPut("db", saved);
            msg("正在迁移个人阵容与宝物数据…");
          }catch(err){ console.warn("旧版个人数据迁移失败:", err); }
        }
      }
      let saving = Promise.resolve();
      window.__stzbCall = (method, url, body) => {
        const r = fn(method, url, body || "");
        const status = Number(r[0]), text = String(r[1]);
        if(["POST","PUT","DELETE"].includes(method.toUpperCase()) && status >= 200 && status < 300){
          try{
            const data = exportFn();
            saving = saving.then(()=> idbPut("db", {format: DATA_FORMAT, data}))
              .then(saveNotice)
              .catch(err=>{ console.warn("个人数据本地持久化失败:", err); saveNotice(false); });
          }catch(err){ console.warn("个人数据导出失败:", err); saveNotice(false); }
        }
        return {status, text};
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
