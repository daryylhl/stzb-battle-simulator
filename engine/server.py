# -*- coding: utf-8 -*-
"""
率土之滨对战模拟器 · 本地服务（仅参考引擎，零第三方依赖）

战斗计算全部由 refcore_bridge.py 调用内置参考引擎（refcore/engine.js + data.js）完成；
原 Python 对战引擎已移除，仅保留 SQLite 目录/实例存储层 store.py + db_sqlite.py。
启动：python server.py --open
"""
import json
import os
import socket
import sys
import time
import webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

import db_sqlite
import refcore_bridge
import store
import treasure_effects

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(BASE_DIR, "web")
DATA_DIR = os.path.join(BASE_DIR, "data")
PORT = int(os.environ.get("PORT", "8848"))
# 默认仅本机监听；如需局域网访问请显式设置 HOST=0.0.0.0 并配置 API_TOKEN
HOST = os.environ.get("HOST", "127.0.0.1")
API_TOKEN = os.environ.get("API_TOKEN", "")
MORALE_BASE = 110

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png", ".jpg": "image/jpeg", ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}
POSITIONS = ["前锋", "中军", "大营"]
OFFICIAL_LINEUP_BASE = "https://sm-g10-15fzm7ns-prod-ws.nie.netease.com:12104"


def fetch_official_lineup(ids, timeout=12):
    """服务端直连官方只读阵容接口（绕过本机浏览器/系统代理），供导入回退使用。"""
    from urllib.request import ProxyHandler, Request as UrlRequest, build_opener
    opener = build_opener(ProxyHandler({}))
    login_url = OFFICIAL_LINEUP_BASE + "/plugin/guest/login?gameid=g10&channel=&weixin_code="
    with opener.open(login_url, timeout=timeout) as resp:
        login = json.loads(resp.read().decode("utf-8"))
    if login.get("error_code") != 0 or not (login.get("data") or {}).get("token"):
        raise RuntimeError("获取游客态失败")
    token = login["data"]["token"]
    req = UrlRequest(
        OFFICIAL_LINEUP_BASE + "/ngsocial/Reader/GetBattleInfos",
        data=json.dumps({"battle_info_ids": ids}, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": token, "Content-Type": "application/json"},
        method="POST")
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def load_teams():
    return db_sqlite.list_teams()


def save_teams(items):
    """按 id 逐条 upsert，写操作全部落 SQLite。"""
    existing = {int(t["id"]) for t in db_sqlite.list_teams()}
    keep = set()
    for item in items:
        tid = int(item.get("id") or 0)
        if tid and tid in existing:
            db_sqlite.update_team(tid, item)
            keep.add(tid)
        else:
            keep.add(db_sqlite.create_team(item))
    for tid in existing - keep:
        db_sqlite.delete_team(tid)


def normalize_slots(slots):
    """标准化阵容三槽位：前锋 / 中军 / 大营；重复武将或总 COST>10 直接拒绝"""
    out = []
    warnings = []
    seen = set()
    seen_baijia = set()
    preset_info = refcore_bridge.baijia_info()
    db = store.store()

    def _is_baijia_skill(x):
        return x is not None and str(x) in preset_info

    for i, pos in enumerate(POSITIONS):
        s = (slots or [])[i] if i < len(slots or []) else None
        s = s or {}
        hid = s.get("heroId")
        hid = int(hid) if hid else None
        h = None
        if hid:
            h = db.hero_map.get(hid)
            if not h:
                row = db_sqlite.fetchone("SELECT name FROM catalog_hero WHERE id=?", (hid,))
                label = (row or {}).get("name") or str(hid)
                raise ValueError("「%s」为主战法数据缺失的占位武将，暂不可配置阵容" % label)
            key = h.get("name")
            if key in seen:
                raise ValueError("阵容内武将不能重复")
            seen.add(key)
        sk = s.get("skills") or []
        sk = [int(x) if x else None for x in (list(sk) + [None, None])[:2]]
        if sk[0] and sk[0] == sk[1]:
            warnings.append("同一武将战法格重复")
        # 百家战法（副将）：任一备战法槽均可装配；同一武将最多 1 条；同队同名仅 1 个；
        # 本人不可装自己的主战法（副将不能是自己）
        kept_bj = False
        for j in (0, 1):
            bj_id = sk[j]
            if not _is_baijia_skill(bj_id):
                continue
            bj_owner = int(preset_info[str(bj_id)].get("ownerHeroId") or 0)
            if kept_bj:
                warnings.append("同一武将只能配置 1 条百家战法（副将），已移除多余项")
                sk[j] = None
            elif hid and bj_owner == int(hid):
                warnings.append("百家将不能装配自己的主战法（副将），已移除")
                sk[j] = None
            elif bj_id in seen_baijia:
                warnings.append("同一阵容不能重复装配同一条百家战法（副将），已移除")
                sk[j] = None
            else:
                seen_baijia.add(bj_id)
                kept_bj = True
        presets = refcore_bridge.sanitize_tactic_presets(sk, s.get("tacticPresets"))
        troop = str(s.get("troop") or "").strip()
        if troop and h:
            allowed = [str(h.get("type") or "").strip()] + store.parse_available_troops(h.get("type_availible"))
            if troop not in allowed:
                raise ValueError("「%s」不可转「%s」兵种（可转：%s）"
                                 % (h.get("name"), troop, "、".join(allowed[1:]) or "无"))
        raw_traits = s.get("troopTraits") or []
        if not isinstance(raw_traits, list) or len(raw_traits) > 2:
            raise ValueError("对应兵种基础属性最多选择 2 种（兵种特征属性默认自带）")
        traits = [str(x or "").strip() for x in raw_traits if str(x or "").strip()]
        if len(set(traits)) != len(traits):
            raise ValueError("高级兵种通用属性不可重复")
        if traits:
            if not troop or troop in store.BASE_TROOPS:
                raise ValueError("基础兵种不可选择通用属性，请先选择高级兵种")
            branch = store.troop_branch(troop)
            for t in traits:
                if t not in store.COMMON_TRAIT_MAP or store.COMMON_TRAIT_MAP[t]["branch"] != branch:
                    raise ValueError("「%s」不属于「%s」的可选通用属性" % (t, troop))
        lv = max(1, min(50, int(s.get("level") or 50)))
        tid = store.resolve_treasure_uid(s.get("treasureId"))
        if tid:
            inst = store.treasure_instance_map().get(tid)
            if not inst or not (inst.get("forge") or any(inst.get("enhance") or [0, 0])):
                raise ValueError("宝物只能选择宝物库中已新增/配置的宝物")
            trow = db.treasure_map.get(int(inst.get("id") or 0))
            tview = db.treasure_view(trow, inst) if trow else {}
            need_lv = int(tview.get("conditionLevel") or
                          store.treasure_rules().get("grantLevel", 20))
            if lv < need_lv:
                warnings.append("【%s】等级 %d 未达「%s」授予门槛 %d 级，已过滤该宝物" % (
                    (db.hero_map.get(hid) or {}).get("name") or "武将", lv,
                    trow.get("name") if trow else "宝物", need_lv))
                tid = None
        star_cap = refcore_bridge.QUALITY_STAR.get((h or {}).get("quality"), 5)
        h_is_bj = bool(hid and refcore_bridge.is_baijia_hero(hid))
        adv = max(0, min(star_cap, int(s.get("advance") or 0)))
        if h_is_bj:
            if adv > 0:
                warnings.append("百家将不可进阶，已按 0 星处理")
            adv = 0
        sex = (h or {}).get("sex") or "男"
        free = store.attr_point_limit(lv, adv, sex)
        raw_alloc = s.get("alloc") or {}
        if not isinstance(raw_alloc, dict):
            raise ValueError("属性点分配格式错误")
        alloc = {}
        for k in ("atk", "def", "int", "spd"):
            try:
                v = float(raw_alloc.get(k, 0) or 0)
            except (TypeError, ValueError):
                raise ValueError("属性点分配数值错误")
            if v < 0:
                raise ValueError("属性点分配不可为负")
            alloc[k] = int(v) if v.is_integer() else v
        alloc_sum = sum(alloc.values())
        if alloc_sum > free + 1e-6:
            if h_is_bj:
                ratio = (free / alloc_sum) if alloc_sum else 0
                for k in alloc:
                    alloc[k] = int(alloc[k] * ratio)
                warnings.append("百家将按 0 星处理，已自动收回超出的属性点（上限 %d）" % free)
            else:
                raise ValueError("已分配属性点超过上限 %d（%s，%d级 %d★）" % (free, sex, lv, adv))
        row = {
            "position": pos, "heroId": hid, "level": lv, "advance": adv,
            "alloc": alloc, "troop": troop, "troopTraits": traits, "skills": sk,
            "treasureId": tid, "troops": max(1000, int(s.get("troops") or 10000)),
        }
        if presets:
            row["tacticPresets"] = presets
        out.append(row)
    if not any(s["heroId"] for s in out):
        warnings.append("阵容尚未配置武将")
    total_cost = sum(float((db.hero_map.get(s["heroId"]) or {}).get("cost") or 0) for s in out)
    cost_cap = float(store.RULES.get("costCap", 10.0))
    if total_cost > cost_cap + 1e-9:
        raise ValueError("阵容总 COST 不能超过 %.1f（当前 %.1f）" % (cost_cap, total_cost))
    return out, warnings, total_cost


def _treasure_coverage():
    rep = treasure_effects.coverage_report(db_sqlite.treasure_effect_rows())
    return {"total": rep["total"], "mapped": rep["mapped"],
            "unimplemented": rep["unimplemented"],
            "policyIgnoredGroup": int((store.RULES.get("treasureRules") or {}).get("policyForgeGroup", 12)),
            "byOp": rep["byOp"]}


def _engine_overrides_count():
    try:
        import rule_config
        return len(rule_config.public_payload().get("overrides") or {})
    except Exception:
        return 0


def _engine_rules():
    """后台可配置的引擎规则（缺失时返回空，使用引擎默认值）。"""
    try:
        import rule_config
        return rule_config.effective_rules()
    except Exception:
        return {}


def _refcore_rules():
    """参考引擎规则说明（供 /api/battle/rules 与 /api/rules 兼容读取）。"""
    er = _engine_rules()
    max_round = int(er.get("battle.maxRounds", 8))
    return {
        "revision": refcore_bridge.REVISION,
        "core": "reference",
        "overrides": _engine_overrides_count(),
        "rules": {"maxRound": max_round, "moraleBase": MORALE_BASE,
                  "facilities": refcore_bridge.DEFAULT_FACILITIES},
        "engineConfig": er,
        "timeline": "准备回合（系数/状态/设施）→ 正式回合 1~%d → 结果判定" % max_round,
        "result": "以大营兵力为 0 判胜负；%d 回合双方大营均未破判平" % max_round,
        "stats": "战损交换比 = 敌方总损失兵力 / 我方总损失兵力；前3/前4回合胜概率 = 对应回合内结束且我方胜的占比",
        "skillModel": "数据驱动 phase/effect 解释器（19 种效果类型、32 种触发事件）",
        "effectEngine": {"mode": "refcore", "data": refcore_bridge.refcore_meta()},
        "treasureEffectEngine": {"rows": len(db_sqlite.treasure_effect_rows()),
                                 "coverage": _treasure_coverage()},
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "StzbSim/2.0"

    def log_message(self, fmt, *args):
        pass

    # ---------- 工具 ----------
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _read_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            return json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return {}

    def _authorized(self, path):
        """配置 API_TOKEN 后，所有 /api/ 请求须携带 X-API-Token 或 Bearer token。"""
        if not API_TOKEN or not path.startswith("/api/"):
            return True
        got = self.headers.get("X-API-Token") or ""
        if not got:
            auth = self.headers.get("Authorization") or ""
            if auth.lower().startswith("bearer "):
                got = auth[7:].strip()
        return got == API_TOKEN

    # ---------- 路由 ----------
    def do_GET(self):
        if not self._authorized(self.path):
            return self._json({"error": "未授权：请提供有效的 API_TOKEN"}, 401)
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        db = store.store()

        if path == "/api/refcore/meta":
            return self._json({
                "core": "reference", "revision": refcore_bridge.REVISION,
                "meta": refcore_bridge.refcore_meta(),
                "facilities": refcore_bridge.DEFAULT_FACILITIES,
            })

        if path == "/api/meta":
            return self._json({
                "heroes": len(db.heroes), "skills": len(db.skills),
                "treasures": len(db.treasures), "effects": len(db.effects),
                "armyGroups": len(store.load_army_extra()),
                "ruleRevision": refcore_bridge.REVISION,
                "source": "目录读取本地 SQLite；战斗计算由内置参考引擎执行",
                "database": {"file": os.path.basename(db_sqlite.DB_FILE),
                             "schemaVersion": db_sqlite.get_meta("schema_version", db_sqlite.SCHEMA_VERSION),
                             "dataVersion": db_sqlite.data_version(),
                             "catalogHash": db_sqlite.get_meta("catalog_hash")},
                "constants": {"maxRound": int(_engine_rules().get("battle.maxRounds", 8)), "moraleBase": MORALE_BASE,
                              "costCap": float(store.RULES.get("costCap", 10.0))},
                "excludedHeroIds": sorted(db.excludedHeroIds),
                "effectEngine": {"mode": "refcore", "data": refcore_bridge.refcore_meta()},
                "treasureEffectEngine": {"rows": len(db_sqlite.treasure_effect_rows()),
                                         "coverage": _treasure_coverage()},
                "battleRecordEngine": {
                    "tables": [t for t in db_sqlite.TABLES if t.startswith("battle_")],
                    "matchCount": db_sqlite.fetchone("SELECT COUNT(*) AS n FROM battle_match")["n"],
                    "modifierCount": db_sqlite.fetchone("SELECT COUNT(*) AS n FROM battle_modifier")["n"],
                    "deltaCount": db_sqlite.fetchone("SELECT COUNT(*) AS n FROM battle_attr_delta")["n"],
                },
            })

        if path == "/api/heroes":
            return self._json([db.hero_view(h) for h in db.heroes])
        if path == "/api/hero":
            hid = int((qs.get("id") or ["0"])[0])
            h = db.hero_map.get(hid)
            return self._json(db.hero_view(h) if h else {"error": "not found"}, 200 if h else 404)
        if path == "/api/skills":
            return self._json([db.skill_view(s) for s in db.skills])
        if path == "/api/hero-skills":
            return self._json(db.hero_skill_views())
        if path == "/api/skill":
            sid = int((qs.get("id") or ["0"])[0])
            s = db.skill_map.get(sid)
            return self._json(db.skill_view(s) if s else {"error": "not found"}, 200 if s else 404)
        if path == "/api/treasures":
            views = []
            for inst in store.treasure_instances():
                t = db.treasure_map.get(int(inst.get("id") or 0))
                if t:
                    views.append(db.treasure_view(t, inst))
            return self._json(views)
        if path == "/api/treasure-catalog":
            return self._json([db.treasure_view(t, {}) for t in db.treasures])
        if path == "/api/treasure-config":
            groups = {str(k): [{"name": x["name"], "desc": x["desc"]} for x in v]
                      for k, v in store.load_forge_groups().items()}
            return self._json({"groups": groups, "instances": store.treasure_instances(),
                               "configured": store.load_treasure_config()})
        if path == "/api/effects":
            return self._json(db.effect_summary())
        if path == "/api/teams":
            return self._json(load_teams())
        if path == "/api/troops":
            return self._json(store.troop_library())
        if path == "/api/templates":
            return self._json(self._templates(db))
        if path in ("/api/battle/rules", "/api/rules"):
            return self._json(_refcore_rules())

        if path == "/api/db/stats":
            return self._json(db_sqlite.stats())
        if path == "/api/db/effects":
            st = (qs.get("sourceType") or [None])[0]
            sid = (qs.get("sourceId") or [None])[0]
            return self._json({"count": len(db_sqlite.effect_rows(st, sid)),
                               "rows": db_sqlite.effect_rows(st, sid)[:500]})
        if path == "/api/db/export":
            return self._json(db_sqlite.export_json())
        if path == "/api/db/reports":
            return self._json(db_sqlite.list_reports(int((qs.get("limit") or ["20"])[0])))
        if path == "/api/db/simulations":
            return self._json(db_sqlite.list_stats(int((qs.get("limit") or ["20"])[0])))
        if path.startswith("/api/db/reports/"):
            rid = int(path.rsplit("/", 1)[1])
            row = db_sqlite.get_report(rid)
            return self._json(row if row else {"error": "战报不存在"}, 200 if row else 404)
        if path.startswith("/api/battle/record/"):
            mid = int(path.rsplit("/", 1)[1])
            row = db_sqlite.get_battle_record(mid)
            return self._json(row if row else {"error": "对战记录不存在"}, 200 if row else 404)

        if path in ("/", "/index.html", "/heroes", "/skills", "/treasures", "/battle", "/teams", "/troops"):
            return self._static("index.html")
        if path.startswith("/api/"):
            return self._json({"error": "unknown api"}, 404)
        return self._static(path.lstrip("/"))

    def do_POST(self):
        if not self._authorized(self.path):
            return self._json({"error": "未授权：请提供有效的 API_TOKEN"}, 401)
        parsed = urlparse(self.path)
        path = parsed.path
        body = self._read_body()

        if path == "/api/rules/override":
            return self._json({"error": "原对战引擎已移除，规则热补丁不再适用"}, 410)

        if path == "/api/simulate":
            team_a = body.get("teamA") or []
            team_b = body.get("teamB") or []
            iters = int(body.get("iterations") or 1000)
            seed = body.get("seed")
            skill_level = int(body.get("skillLevel") or 10)
            morale_a = int(body.get("moraleA") or MORALE_BASE)
            morale_b = int(body.get("moraleB") or MORALE_BASE)
            terrain = body.get("terrain") or "field"
            if len(team_a) != 3 or len(team_b) != 3:
                return self._json({"error": "双方各需 3 名武将"}, 400)
            iters = max(10, min(100000, iters))
            try:
                result = refcore_bridge.simulate_reference(
                    team_a, team_b, iterations=iters, seed=seed,
                    morale_a=morale_a, morale_b=morale_b,
                    skill_level=skill_level, terrain=terrain,
                    facilities=body.get("facilities"))
                result["statId"] = db_sqlite.save_stat(
                    result.get("seed"), iters, refcore_bridge.REVISION, team_a, team_b, result)
                return self._json(result)
            except Exception as e:
                return self._json({"error": str(e)}, 500)

        if path == "/api/battle/single":
            team_a = body.get("teamA") or []
            team_b = body.get("teamB") or []
            if len(team_a) != 3 or len(team_b) != 3:
                return self._json({"error": "双方各需 3 名武将"}, 400)
            try:
                morale_a = int(body.get("moraleA") or MORALE_BASE)
                morale_b = int(body.get("moraleB") or MORALE_BASE)
                cfg = refcore_bridge.slots_to_config(
                    team_a, team_b, seed=body.get("seed"),
                    morale_a=morale_a, morale_b=morale_b,
                    skill_level=int(body.get("skillLevel") or 10),
                    terrain=(body.get("terrain") or "field"),
                    facilities=body.get("facilities"))
                cfg["attacker"]["name"] = body.get("teamAName") or "攻方"
                cfg["defender"]["name"] = body.get("teamBName") or "守方"
                ref = refcore_bridge.run_reference(cfg)
                result = refcore_bridge.result_to_single_report(ref, cfg)
                rec = refcore_bridge.record_from_ref(body.get("seed"), team_a, team_b, ref, result)
                result["matchId"] = db_sqlite.save_battle_record(rec)
                result["reportId"] = db_sqlite.save_report(
                    body.get("seed"), refcore_bridge.REVISION, team_a, team_b, result,
                    match_id=result["matchId"])
                if not body.get("recordDetail"):
                    result.pop("record", None)
                return self._json(result)
            except Exception as e:
                return self._json({"error": str(e)}, 500)

        if path == "/api/lineup/import":
            raw_ids = body.get("ids")
            if not isinstance(raw_ids, list):
                raw_ids = [body.get("id")] if body.get("id") else []
            ids = [str(x).strip() for x in raw_ids if str(x or "").strip()][:10]
            if not ids:
                return self._json({"error": "缺少阵容 ID"}, 400)
            try:
                return self._json(fetch_official_lineup(ids))
            except Exception as e:
                return self._json({"error": "服务端获取游戏阵容失败：" + str(e)}, 502)

        if path == "/api/teams":
            items = load_teams()
            name = (body.get("name") or "").strip() or "未命名阵容"
            try:
                slots, warnings, cost = normalize_slots(body.get("slots") or body.get("team"))
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            now = time.strftime("%Y-%m-%d %H:%M:%S")
            new_id = max([int(i.get("id", 0)) for i in items] + [0]) + 1
            cmd_lv = max(1, min(10, int(body.get("commandLevel") or 10)))
            items.append({"id": new_id, "name": name, "note": body.get("note") or "",
                          "commandLevel": cmd_lv,
                          "slots": slots, "totalCost": cost, "warnings": warnings,
                          "createdAt": now, "updatedAt": now})
            save_teams(items)
            return self._json({"ok": True, "id": new_id, "warnings": warnings, "totalCost": cost})

        if path == "/api/teams/delete":
            db_sqlite.delete_team(int(body.get("id") or 0))
            return self._json({"ok": True})

        return self._json({"error": "unknown api"}, 404)

    def do_PUT(self):
        if not self._authorized(self.path):
            return self._json({"error": "未授权：请提供有效的 API_TOKEN"}, 401)
        path = urlparse(self.path).path
        body = self._read_body()
        if path == "/api/teams":
            tid = int(body.get("id") or 0)
            items = load_teams()
            for item in items:
                if int(item.get("id", 0)) == tid:
                    try:
                        slots, warnings, cost = normalize_slots(body.get("slots"))
                    except ValueError as e:
                        return self._json({"error": str(e)}, 400)
                    item.update({
                        "name": (body.get("name") or item.get("name") or "未命名阵容").strip(),
                        "note": body.get("note") or "",
                        "commandLevel": max(1, min(10, int(body.get("commandLevel") or item.get("commandLevel") or 10))),
                        "slots": slots, "totalCost": cost, "warnings": warnings,
                        "updatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
                    })
                    save_teams(items)
                    return self._json({"ok": True, "warnings": warnings, "totalCost": cost})
            return self._json({"error": "阵容不存在"}, 404)

        if path == "/api/troops":
            name = (body.get("name") or "").strip()
            branch = store.troop_branch(name)
            if name not in store.TROOP_BRANCH:
                return self._json({"error": "未知兵种：" + name}, 400)
            if name in store.BASE_TROOPS:
                return self._json({"error": "兵种库仅支持高级兵种"}, 400)
            traits = body.get("traits") or []
            if not isinstance(traits, list) or len(traits) > 2 or len(set(traits)) != len(traits):
                return self._json({"error": "每个兵种最多设置 2 个不重复的通用特性"}, 400)
            allowed = {t["name"] for t in store.COMMON_TRAITS.get(branch, [])}
            for t in traits:
                if t not in allowed:
                    return self._json({"error": "「%s」不属于%s兵系通用特性" % (t, branch)}, 400)
            custom = str(body.get("custom") or "").strip()[:200]
            db_sqlite.set_troop_config(name, traits, custom)
            return self._json({"ok": True, "name": name, "traits": traits, "custom": custom})

        if path == "/api/treasure-config/rename":
            uid = str(body.get("uid") or "")
            name = str(body.get("name") or "").strip()
            if not uid or uid not in store.treasure_instance_map():
                return self._json({"error": "宝物实例不存在"}, 404)
            db_sqlite.rename_treasure_inst(uid, name[:60])
            return self._json({"ok": True, "uid": uid, "name": name[:60]})

        if path == "/api/treasure-config":
            try:
                tid = int(body.get("id") or 0)
            except (TypeError, ValueError):
                return self._json({"error": "宝物 ID 无效"}, 400)
            db = store.store()
            if tid not in db.treasure_map:
                return self._json({"error": "未知宝物"}, 400)
            try:
                cfg = store.normalize_treasure_config(tid, body, db)
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            if cfg is not None:
                db_sqlite.upsert_treasure_inst(cfg)
            else:
                uid = str(body.get("uid") or "")
                if uid:
                    db_sqlite.delete_treasure_inst(uid)
            return self._json({"ok": True, "uid": (cfg or {}).get("uid"), "id": tid,
                               "configured": cfg is not None,
                               "forge": (cfg or {}).get("forge"),
                               "forgeValue": (cfg or {}).get("forgeValue"),
                               "enhance": (cfg or {}).get("enhance")})

        return self._json({"error": "unknown api"}, 404)

    def do_DELETE(self):
        if not self._authorized(self.path):
            return self._json({"error": "未授权：请提供有效的 API_TOKEN"}, 401)
        path = urlparse(self.path).path
        if path.startswith("/api/teams/"):
            tid = int(path.rsplit("/", 1)[1])
            db_sqlite.delete_team(tid)
            return self._json({"ok": True})
        if path.startswith("/api/treasure-config/"):
            uid = path.rsplit("/", 1)[1]
            db_sqlite.delete_treasure_inst(uid)
            return self._json({"ok": True, "uid": uid})
        return self._json({"error": "unknown api"}, 404)

    # ---------- 静态 ----------
    def _static(self, rel):
        target = os.path.normpath(os.path.join(WEB_DIR, rel))
        if not target.startswith(WEB_DIR) or not os.path.exists(target):
            return self._send(404, "Not Found", "text/plain; charset=utf-8")
        ext = os.path.splitext(target)[1].lower()
        with open(target, "rb") as f:
            data = f.read()
        self._send(200, data, MIME.get(ext, "application/octet-stream"))

    # ---------- 内置模板 ----------
    @staticmethod
    def _templates(db):
        def pick(names):
            out = []
            for n in names:
                for h in db.heroes:
                    if h["name"] == n:
                        out.append(h["id"])
                        break
            return out

        def skills_for(hero_id, prefer=()):
            h = db.hero_map.get(hero_id)
            if not h:
                return []
            ids = []
            for name in prefer:
                for s in db.skills:
                    if s["name"] == name:
                        ids.append(s["id"])
                        break
            if len(ids) < 2:
                cands = [s for s in db.skills if s["id"] not in ids]
                cands.sort(key=lambda s: -store.parse_damage_rate(s.get("desc")))
                for s in cands:
                    ids.append(s["id"])
                    if len(ids) >= 2:
                        break
            return ids[:2]

        def slot(hero_id, pos, advance, prefer):
            return {"position": pos, "heroId": hero_id, "level": 50, "advance": advance,
                    "troop": "", "treasureId": None, "troops": 10000,
                    "skills": skills_for(hero_id, prefer)}

        tpl = []
        cav = pick(["张辽", "赵云", "马超", "吕布"])
        if len(cav) >= 3:
            tpl.append({
                "name": "示例·骑兵队", "note": "内置模板",
                "slots": [slot(cav[0], "前锋", 2, ["始计"]),
                          slot(cav[1], "中军", 2, ["避实击虚"]),
                          slot(cav[2], "大营", 2, ["疾风骤雨"])],
            })
        inf = pick(["张飞", "刘备", "关羽"])
        if len(inf) == 3:
            tpl.append({
                "name": "示例·步兵队", "note": "内置模板",
                "slots": [slot(inf[0], "前锋", 1, ["据水断桥"]),
                          slot(inf[1], "中军", 1, ["长兵方阵"]),
                          slot(inf[2], "大营", 1, ["威震华夏"])],
            })
        return tpl


def main():
    if not os.path.isdir(WEB_DIR):
        os.makedirs(WEB_DIR, exist_ok=True)
    print("=" * 56)
    print("  率土之滨对战模拟器 · 参考引擎版")
    print("  数据目录:", DATA_DIR)
    print("  战斗核心:", refcore_bridge.REVISION)
    print("  本机访问: http://127.0.0.1:%d" % PORT)
    if HOST in ("0.0.0.0", ""):
        ip = lan_ip()
        if ip != "127.0.0.1":
            print("  手机访问(同一 WiFi): http://%s:%d%s"
                  % (ip, PORT, "（需 API_TOKEN）" if API_TOKEN else ""))
        if not API_TOKEN:
            print("  警告：HOST=0.0.0.0 且未设置 API_TOKEN，局域网内可直接读写数据")
    print("  停止服务: Ctrl + C")
    print("=" * 56)
    db = store.store()
    print("  已载入目录 武将 %d / 战法 %d / 宝物 %d / 效果 %d 种"
          % (len(db.heroes), len(db.skills), len(db.treasures), len(db.effects)))
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    if "--open" in sys.argv:
        try:
            webbrowser.open("http://127.0.0.1:%d" % PORT)
        except Exception:
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")


if __name__ == "__main__":
    main()
