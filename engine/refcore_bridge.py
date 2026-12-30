# -*- coding: utf-8 -*-
"""
参考引擎桥接层（refcore = 推演模型_独立版 的 engine.js + data.js）。

设计目标：
  - 浏览器端（Pyodide）：直接执行内置 refcore 的 JS 引擎，算法与参考实现 100% 等价；
  - 本地 CPython：通过 node 执行同一份 refcore，便于离线校验与回归测试；
  - 对外保持 server.py 原有的输入（teamA/teamB 槽位）与输出（prep/rows/events/summary）契约，
    使 index.html 前端、SQLite 战报落盘等功能无需改动。

原 Python 对战引擎已彻底移除，本模块为唯一战斗计算入口。
"""
import json
import os
import random
import re
import subprocess
import sys

try:  # 官方战报文本编译器（只改最终输出文本，失败不影响数值结果）
    from official_text import compiler as official_text_compiler
except Exception:  # pragma: no cover
    official_text_compiler = None

HERE = os.path.dirname(os.path.abspath(__file__))
REFCORE_DIR = os.path.join(HERE, "refcore")
REVISION = "reference-engine-20261226p"

POS_CN = {"前锋": "front", "中军": "mid", "大营": "rear"}
POS_BACK = {"front": "前锋", "mid": "中军", "rear": "大营"}
ALLOC_CN = {"atk": "attack", "def": "def", "int": "ruse", "spd": "speed", "siege": "siege"}
# 默认全开四大营设施（与前端原口径一致；显式传 [] 可关闭）
DEFAULT_FACILITIES = ["jijun", "jifeng", "shangwu", "tiebi"]

_JS_LOADED = False
_DATA_CACHE = None


def _pyodide_js():
    try:
        import js  # Pyodide 提供
        return js
    except ImportError:
        return None


def _ensure_js():
    global _JS_LOADED
    if _JS_LOADED:
        return
    js = _pyodide_js()
    if js is None:
        return
    js.eval("if(typeof globalThis.window==='undefined'){globalThis.window=globalThis;}")
    for fn in ("data.js", "engine.js"):
        with open(os.path.join(REFCORE_DIR, fn), encoding="utf-8") as f:
            js.eval(f.read())
    _JS_LOADED = True


def _run_in_pyodide(config):
    _ensure_js()
    js = _pyodide_js()
    runner = js.eval(
        "(function(cfg){return JSON.stringify(new window.STZB.Battle(JSON.parse(cfg)).run());})"
    )
    return json.loads(str(runner(json.dumps(config, ensure_ascii=False))))


def _rule_config_module():
    """后台可配置规则模块（缺失时按默认规则运行）。"""
    try:
        import rule_config
        return rule_config
    except Exception:
        return None


def _configured_rules():
    """返回 (rules_sparse, overrides)，供 node / 自身逻辑读取。"""
    mod = _rule_config_module()
    if mod is None:
        return {}, {}
    try:
        return mod.engine_payload()
    except Exception:
        return {}, {}


def _run_in_node(config):
    """本地 CPython 回归测试通道；不参与浏览器运行。"""
    rules, overrides = _configured_rules()
    code = (
        "const fs=require('fs'),vm=require('vm');"
        "const s={console:{log:function(){},warn:function(){}},Math,Date,JSON,Object,Array,Set,Map,Number,String,Boolean,RegExp,"
        "Error,TypeError,isNaN,parseFloat,parseInt,Uint32Array,Float64Array,Int32Array,"
        "ArrayBuffer,Promise,setTimeout,clearTimeout};"
        "s.window=s;s.globalThis=s;s.self=s;vm.createContext(s);"
        "s.STZB_RULES=%s;s.STZB_TACTIC_OVERRIDES=%s;"
        "vm.runInContext(fs.readFileSync(%s,'utf8'),s);"
        "vm.runInContext(fs.readFileSync(%s,'utf8'),s);"
        "const cfg=JSON.parse(process.argv[1]);"
        "process.stdout.write(JSON.stringify(new s.STZB.Battle(cfg).run()));"
    ) % (
        json.dumps(rules, ensure_ascii=False),
        json.dumps(overrides, ensure_ascii=False),
        json.dumps(os.path.join(REFCORE_DIR, "data.js")),
        json.dumps(os.path.join(REFCORE_DIR, "engine.js")),
    )
    p = subprocess.run(
        ["node", "-e", code, json.dumps(config, ensure_ascii=False)],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    if p.returncode != 0:
        raise RuntimeError("refcore 执行失败: " + (p.stderr or p.stdout)[-1200:])
    return json.loads(p.stdout)


def run_reference(config):
    """直接用参考引擎跑单局，返回原始引擎结果。"""
    js = _pyodide_js()
    if js is not None:
        return _run_in_pyodide(config)
    return _run_in_node(config)


def refcore_meta():
    global _DATA_CACHE
    if _DATA_CACHE is None:
        js = _pyodide_js()
        if js is not None:
            _ensure_js()
            txt = str(js.eval("JSON.stringify(window.STZB_DATA.meta)"))
            _DATA_CACHE = json.loads(txt)
        else:
            code = (
                "const fs=require('fs'),vm=require('vm');const s={console};"
                "s.window=s;s.globalThis=s;vm.createContext(s);"
                "vm.runInContext(fs.readFileSync(%s,'utf8'),s);"
                "process.stdout.write(JSON.stringify(s.STZB_DATA.meta));"
            ) % json.dumps(os.path.join(REFCORE_DIR, "data.js"))
            p = subprocess.run(["node", "-e", code], capture_output=True, text=True,
                               encoding="utf-8", check=True)
            _DATA_CACHE = json.loads(p.stdout)
    return _DATA_CACHE


def _ref_lookup(kind):
    """查询参考数据表中的兵种 / 特性 / 宝物 / 战法映射（只读一次并缓存）。"""
    global _LOOKUP
    if "_LOOKUP" not in globals():
        js = _pyodide_js()
        if js is not None:
            _ensure_js()
            txt = str(js.eval("JSON.stringify({troops:window.STZB_DATA.advancedTroops.map(x=>x.name),"
                              "traits:window.STZB_DATA.generalTraits.map(x=>x.name),"
                              "treasures:window.STZB_DATA.treasures.map(x=>x.id),"
                              "heroes:window.STZB_DATA.heroes.map(x=>x.id),"
                              "heroQuality:Object.fromEntries(window.STZB_DATA.heroes.map("
                              "x=>[String(x.id),x.quality])),"
                              "tacticMap:Object.fromEntries(window.STZB_DATA.tactics.map("
                              "x=>[String(x.id),{name:x.name,quality:x.quality,kind:x.kind}])),"
                              "baijia:Object.fromEntries(window.STZB_DATA.tactics.filter(t=>t.ownerHeroId).map("
                              "t=>[String(t.id),{ownerHeroId:t.ownerHeroId,name:t.name,"
                              "params:(t.preset&&t.preset.params)||[]}]))})"))
            _LOOKUP = json.loads(txt)
        else:
            code = (
                "const fs=require('fs'),vm=require('vm');const s={console};"
                "s.window=s;s.globalThis=s;vm.createContext(s);"
                "vm.runInContext(fs.readFileSync(%s,'utf8'),s);"
                "process.stdout.write(JSON.stringify({troops:s.STZB_DATA.advancedTroops.map(x=>x.name),"
                "traits:s.STZB_DATA.generalTraits.map(x=>x.name),"
                "treasures:s.STZB_DATA.treasures.map(x=>x.id),"
                "heroes:s.STZB_DATA.heroes.map(x=>x.id),"
                "heroQuality:Object.fromEntries(s.STZB_DATA.heroes.map("
                "x=>[String(x.id),x.quality])),"
                "tacticMap:Object.fromEntries(s.STZB_DATA.tactics.map("
                "x=>[String(x.id),{name:x.name,quality:x.quality,kind:x.kind}])),"
                "baijia:Object.fromEntries(s.STZB_DATA.tactics.filter(t=>t.ownerHeroId).map("
                "t=>[String(t.id),{ownerHeroId:t.ownerHeroId,name:t.name,"
                "params:(t.preset&&t.preset.params)||[]}]))}));"
            ) % json.dumps(os.path.join(REFCORE_DIR, "data.js"))
            p = subprocess.run(["node", "-e", code], capture_output=True, text=True,
                               encoding="utf-8", check=True)
            _LOOKUP = json.loads(p.stdout)
    return _LOOKUP.get(kind) or ({} if kind in ("tacticMap", "heroQuality", "baijia") else [])


def _tactic_info(key):
    """把参考引擎的战法 ID 映射为 {name, quality, kind}。"""
    return (_ref_lookup("tacticMap").get(str(key))
            or {"name": str(key), "quality": "", "kind": ""})


def baijia_info():
    """百家战法映射：{str(tacticId): {ownerHeroId, name, params:[...]}}。"""
    return _ref_lookup("baijia")


_BAIJIA_HERO_IDS = None


def is_baijia_hero(hid):
    """是否为百家将（6 名 140001~140006，不可进阶）。"""
    global _BAIJIA_HERO_IDS
    if _BAIJIA_HERO_IDS is None:
        _BAIJIA_HERO_IDS = {int(v.get("ownerHeroId")) for v in baijia_info().values()
                            if v.get("ownerHeroId")}
    try:
        return int(hid) in _BAIJIA_HERO_IDS
    except (TypeError, ValueError):
        return False


def sanitize_tactic_presets(skills, raw):
    """校验/裁剪百家战法预设覆盖：仅允许出现于该槽位战法列表的百家战法参数项。"""
    info = baijia_info()
    allowed = {str(sk) for sk in (skills or []) if sk and str(sk) in info}
    if not allowed or not isinstance(raw, dict):
        return {}
    out = {}
    for tid, vals in raw.items():
        key = str(tid)
        if key not in allowed or not isinstance(vals, dict):
            continue
        schema = {p.get("key"): p for p in (info[key].get("params") or []) if p.get("key")}
        clean = {}
        for k, v in vals.items():
            if k not in schema or isinstance(v, bool):
                continue
            try:
                num = float(v)
            except (TypeError, ValueError):
                continue
            if num != num or num in (float("inf"), float("-inf")):
                continue
            lo, hi = schema[k].get("min"), schema[k].get("max")
            if lo is not None and num < float(lo):
                num = float(lo)
            if hi is not None and num > float(hi):
                num = float(hi)
            clean[k] = int(num) if num.is_integer() else num
        if clean:
            out[key] = clean
    return out


QUALITY_STAR = {"4-SR": 5, "3-R": 4, "2-UC": 3}


def _hero_star(hero_id):
    """从参考数据表把稀有度映射为武将卡星级（5/4/3）。"""
    return QUALITY_STAR.get(_ref_lookup("heroQuality").get(str(hero_id)), 5)


def slot_to_hero(slot, skill_level=10):
    """把现有阵容槽位转换为参考引擎的 hero 配置。"""
    hid = int(slot.get("heroId") or 0)
    if hid not in _ref_lookup("heroes"):
        raise ValueError("无效武将ID %s：该武将不在参考引擎数据表中（可能是占位武将），无法推演" % hid)
    hero = {"heroId": hid,
            "level": int(slot.get("level") or 40),
            "advance": max(0, min(_hero_star(hid), int(slot.get("advance") or 0))),
            "position": POS_CN.get(slot.get("position") or "前锋", "front"),
            "troops": int(slot.get("troops") or 10000),
            "mainTacticLevel": int(skill_level or 10)}
    alloc = slot.get("alloc") or {}
    hero["alloc"] = {ALLOC_CN[k]: float(alloc.get(k) or 0) for k in ALLOC_CN}
    troop = str(slot.get("troop") or "").strip()
    if troop and troop in _ref_lookup("troops"):
        hero["troopType"] = troop
    traits = [str(x).strip() for x in (slot.get("troopTraits") or []) if str(x).strip()]
    valid_traits = set(_ref_lookup("traits"))
    traits = [t for t in traits if t in valid_traits]
    if traits:
        hero["traits"] = traits[:2]
    raw_skills = [int(x) if x else None for x in (list(slot.get("skills") or []) + [None, None])[:2]]
    bj = baijia_info()
    # 百家战法（副将）可装在任一备战法槽；同一武将最多 1 条百家战法，多余项忽略
    bj_pos = [i for i, sk in enumerate(raw_skills) if sk is not None and str(sk) in bj]
    for i in bj_pos[1:]:
        raw_skills[i] = None
    bj_pos = bj_pos[:1]
    skills = [sk for sk in raw_skills if sk is not None]
    if skills:
        hero["tacticIds"] = skills[:2]
        hero["tacticLevels"] = {str(s): int(skill_level or 10) for s in skills[:2]}
    if bj_pos:
        bj_skill = raw_skills[bj_pos[0]]
        owner = int(bj[str(bj_skill)].get("ownerHeroId") or 0)
        if owner and owner != hid:
            hero["deputyHeroId"] = owner
    presets = sanitize_tactic_presets(skills, slot.get("tacticPresets"))
    if presets:
        hero["tacticPresets"] = presets
    if is_baijia_hero(hid):
        hero["advance"] = 0
    tid = slot.get("treasureId")
    if tid:
        try:
            num = int(str(tid).split("-")[0])
            if num in _ref_lookup("treasures"):
                hero["treasureId"] = num
                hero["treasureLevel"] = 10
        except (ValueError, TypeError):
            pass
    return hero


def slots_to_config(team_a, team_b, seed=None, morale_a=100, morale_b=100,
                    skill_level=10, terrain="field", facilities=None):
    """把 server.py 的 teamA/teamB 转换为参考引擎顶层 config。"""
    if len(team_a or []) != 3 or len(team_b or []) != 3:
        raise ValueError("双方各需 3 名武将")
    fac = list(DEFAULT_FACILITIES if facilities is None else facilities)
    cfg = {
        "attacker": {"name": "攻方", "morale": morale_a, "facilities": fac,
                     "heroes": [slot_to_hero(s, skill_level) for s in team_a]},
        "defender": {"name": "守方", "morale": morale_b, "facilities": fac,
                     "heroes": [slot_to_hero(s, skill_level) for s in team_b]},
        "terrain": terrain or "field",
    }
    if seed is not None:
        cfg["seed"] = int(seed) & 0xFFFFFFFF
    return cfg


def _cls_of(kind):
    if kind in ("damage", "normal", "active", "dot", "crit", "counter", "split", "strat"):
        return "dmg"
    if kind in ("prep", "team", "unit", "tactic", "troop", "trait", "facility", "faction",
                "systemBonus", "speed", "final", "system", "treasure"):
        return "prep"
    if kind in ("buff", "control", "heal", "shield", "morale", "dodge", "dmgmod"):
        return "buff"
    if kind in ("attack", "chase", "action", "order", "trigger"):
        return "act"
    if kind in ("end", "summary", "death"):
        return "end"
    return ""


# 透传给前端「战况回放」穿透弹层的结构化明细字段
_EVENT_EXTRA = ("detail", "detailText", "probInfo", "moraleInfo", "healInfo", "dmgModInfo",
                "phase", "timing", "indent", "stage", "amount", "remaining", "troops", "crit", "fail")
# 官方战报文本字段（由 official_text.compiler 附加到 engine log 的每条 entry 上）
_OFFICIAL_EXTRA = ("officialAid", "officialSeg", "officialText", "officialFloat",
                   "officialAnim", "officialHidden", "officialFallback", "officialSrc",
                   "officialLines")


def _events_from_log(log, entry_limit=None):
    out = []
    for block in log or []:
        rnd = int(block.get("round") or 0)
        for e in block.get("entries") or []:
            ev = {"round": rnd, "cls": _cls_of(e.get("kind")),
                  "kind": e.get("kind"), "text": e.get("text", ""),
                  "uid": e.get("uid"), "side": e.get("side")}
            for key in _EVENT_EXTRA:
                if key in e:
                    ev[key] = e[key]
            for key in _OFFICIAL_EXTRA:
                if key in e:
                    ev[key] = e[key]
            out.append(ev)
            if entry_limit and len(out) >= entry_limit:
                return out
    return out


def _prep_view(ref_result, config=None):
    prep = {}
    cfg_teams = {"A": (config or {}).get("attacker") or {},
                 "B": (config or {}).get("defender") or {}}
    for side in ("A", "B"):
        t = (ref_result.get("teams") or {}).get(side) or {}
        cfg_heroes = cfg_teams[side].get("heroes") or []
        units = []
        for idx, u in enumerate(t.get("heroes") or []):
            ch = cfg_heroes[idx] if idx < len(cfg_heroes) else {}
            # uniqueName 格式为「武将名-阵营-兵种」，阵营在倒数第二段，最后一段是兵种
            uname = (u.get("uniqueName") or "").split("-")
            camp = uname[-2] if len(uname) >= 3 else ""
            units.append({
                "position": u.get("posName"), "name": u.get("name"), "level": u.get("level"),
                "heroId": ch.get("heroId") or u.get("uid"),
                "camp": camp,
                "advance": int(ch.get("advance") or 0), "star": _hero_star(ch.get("heroId")),
                "troop": u.get("troopName"),
                "exclusive": [], "traits": u.get("traitNames") or [],
                "treasureName": u.get("treasureName") or "",
                "tactics": [{"name": x.get("name"), "level": x.get("level")} for x in (u.get("tactics") or [])],
            })
        prep[side] = {
            "morale": t.get("morale", 100),
            "moraleTier": "高昂" if t.get("morale", 100) >= 100 else ("一般" if t.get("morale", 100) >= 80 else "低落"),
            "moraleFactor": None, "commandLevel": 10,
            "campActive": {}, "branchActive": {}, "units": units,
        }
    return prep


def _rows_from_ref(ref_result):
    rows = []
    for u in ref_result.get("units") or []:
        init = int(u.get("initialTroops") or 0)
        rem = int(u.get("troops") or 0)
        st = u.get("stats") or {}
        ts = u.get("tacticStats") or {}
        normal_dmg = round((ts.get("normal") or {}).get("damage") or 0)
        dmg_done = round(st.get("dealt") or 0)
        skill_stats = []
        # 先按携带顺序列出全部战法（含未生效/0 次的战法），再补入统计里额外的战法条目
        seen = set()
        for t in u.get("tactics") or []:
            k = str(t.get("id"))
            v = ts.get(k) or {}
            skill_stats.append({
                "id": k, "name": t.get("name"), "quality": t.get("quality") or "",
                "type": t.get("kind") or "",
                "casts": v.get("casts", 0), "dmg": round(v.get("damage") or 0),
                "heal": round(v.get("heal") or 0),
            })
            seen.add(k)
        for k, v in ts.items():
            if k == "normal" or k in seen:
                continue
            info = _tactic_info(k)
            skill_stats.append({
                "id": k, "name": info["name"], "quality": info["quality"], "type": info["kind"],
                "casts": v.get("casts", 0), "dmg": round(v.get("damage") or 0),
                "heal": round(v.get("heal") or 0),
            })
        rows.append({
            "side": u.get("side"), "position": u.get("posName"), "name": u.get("name"),
            "heroId": u.get("uid"), "level": u.get("level"), "troop": u.get("troopName"),
            "initial": init, "remaining": rem, "loss": max(0, init - rem),
            "dmgDone": dmg_done, "healDone": round(st.get("healed") or 0),
            "casts": st.get("tactics") or 0,
            "normalDmg": normal_dmg, "skillDmg": max(0, dmg_done - normal_dmg),
            "skillCasts": st.get("tactics") or 0,
            "rescue": round(st.get("healed") or 0),
            "wounded": int(u.get("wounded") or 0),
            "totalWounded": round((st.get("taken") or 0) * 0.95),
            "skillStats": skill_stats,
        })
    return rows


def result_to_single_report(ref_result, config=None):
    """映射为现有前端 /api/battle/single 所期望的结构。"""
    teams = ref_result.get("teams") or {}
    ia = int(teams.get("A", {}).get("initialTroops") or 0)
    ib = int(teams.get("B", {}).get("initialTroops") or 0)
    ta = int(teams.get("A", {}).get("troops") or 0)
    tb = int(teams.get("B", {}).get("troops") or 0)
    rows = _rows_from_ref(ref_result)
    dmg_a = sum(r["dmgDone"] for r in rows if r["side"] == "A")
    dmg_b = sum(r["dmgDone"] for r in rows if r["side"] == "B")
    casts_a = sum(r["casts"] for r in rows if r["side"] == "A")
    casts_b = sum(r["casts"] for r in rows if r["side"] == "B")
    loss_a, loss_b = max(0, ia - ta), max(0, ib - tb)
    # 只改最终输出文本：给每条引擎事件附加官方 aid/段码/模板文本（数值计算不变）
    official_stats = None
    if official_text_compiler is not None and ref_result.get("log"):
        try:
            st = official_text_compiler.annotate_log(
                ref_result.get("log"), ref_result.get("units") or [])
            official_stats = {"total": st["total"], "official": st["official"],
                              "fallback": st["fallback"], "hidden": st["hidden"],
                              "aids": st["aids"]}
        except Exception:
            official_stats = None
    return {
        "winner": ref_result.get("winner"),
        "endRound": int(ref_result.get("rounds") or 0),
        "seed": ref_result.get("seed"),
        "scene": {"terrain": ref_result.get("terrain")},
        "prep": _prep_view(ref_result, config),
        "rows": rows,
        "events": _events_from_log(ref_result.get("log")),
        "officialTextStats": official_stats,
        "summary": {
            "initialA": ia, "initialB": ib, "lossA": loss_a, "lossB": loss_b,
            "dmgA": dmg_a, "dmgB": dmg_b, "castsA": casts_a, "castsB": casts_b,
            "exchangeRatio": (loss_b / loss_a) if loss_a > 0 else 999,
        },
        "weaknesses": [],
        "ruleRevision": REVISION,
        "core": "reference",
    }


# 准备回合日志 kind → 结算流水页 section（与 index.html loadBrFlow 的 order 对齐）
_SECTION_OF = {
    "facility": "设施加成",
    "faction": "阵营加成",
    "systemBonus": "称号加成",
    "troop": "兵种加成",
    "trait": "兵种特性加成",
    "treasure": "宝物效果",
    "passive": "被动战法",
    "command": "指挥战法",
    "damage": "战斗效果",
    "heal": "战斗效果",
    "control": "战斗效果",
    "dodge": "战斗效果",
}
_DELTA_RE = re.compile(r"(攻击|防御|谋略|速度)\s*([+-]\d+(?:\.\d+)?)")
_ATTR_CN = {"攻击": "atk", "防御": "def", "谋略": "int", "速度": "spd"}


def record_from_ref(seed, team_a, team_b, ref_result, report):
    """把参考引擎结果映射为 db_sqlite.save_battle_record 所需的结构化快照。

    这样「结算流水」页通过 /api/battle/record/<matchId> 可读取到准备回合
    加成流水、事件与武将/战法统计，而不是只写 output_battle_report 后页面为空。
    """
    log = ref_result.get("log") or []
    prep_entries = [e for b in log if int(b.get("round") or 0) == 0
                    for e in (b.get("entries") or [])]
    modifiers = []
    for e in prep_entries:
        kind = e.get("kind") or ""
        section = _SECTION_OF.get(kind, "准备回合效果")
        text = e.get("text") or ""
        deltas = []
        for attr_cn, val in _DELTA_RE.findall(text):
            try:
                deltas.append({"unitName": "", "attr": _ATTR_CN[attr_cn],
                               "delta": float(val), "calcBasis": "reference-engine"})
            except ValueError:
                pass
        modifiers.append({
            "seq": len(modifiers) + 1, "round": 0, "section": section,
            "sourceKind": kind, "sourceId": e.get("uid") or "",
            "sourceName": "", "targetSide": e.get("side") or "",
            "targetUnit": e.get("uid") or "", "modType": kind,
            "payload": {"text": text}, "text": text,
            "provenance": "reference-engine", "deltas": deltas,
        })
    rows = report.get("rows") or []
    hero_stats = [{
        "side": r.get("side"), "unitName": r.get("name"),
        "initial": r.get("initial"), "remaining": r.get("remaining"),
        "loss": r.get("loss"), "dmgDone": r.get("dmgDone"),
        "normalDmg": r.get("normalDmg"), "skillDmg": r.get("skillDmg"),
        "healDone": r.get("healDone"), "casts": r.get("casts"),
        "rescue": r.get("rescue"), "wounded": r.get("wounded"),
        "ctrlRounds": 0, "noPrAttacks": 0,
    } for r in rows]
    skill_stats = [{
        "side": r.get("side"), "unitName": r.get("name"),
        "skillName": s.get("name"), "quality": s.get("quality") or "",
        "type": s.get("type") or "",
        "casts": s.get("casts"), "dmg": s.get("dmg"), "heal": s.get("heal"),
    } for r in rows for s in (r.get("skillStats") or [])]
    units = []
    for side in ("A", "B"):
        for u in ((report.get("prep") or {}).get(side, {}).get("units") or []):
            units.append({"side": side, "position": u.get("position"),
                          "name": u.get("name"), "camp": u.get("camp"),
                          "level": u.get("level"), "troop": u.get("troop"),
                          "skills": [x.get("name") for x in (u.get("tactics") or [])],
                          "treasureName": u.get("treasureName") or ""})
    # battle_event 各列为标量/TEXT；前端穿透用的嵌套明细（detail/probInfo/moraleInfo 等）
    # 落库前需 JSON 序列化，否则 sqlite3 无法绑定 dict/list。
    def _flat_event(ev):
        out_ev = {}
        for k, v in ev.items():
            if k == "payload":
                out_ev[k] = v
            elif isinstance(v, (dict, list)):
                out_ev[k] = json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            else:
                out_ev[k] = v
        return out_ev
    events = [_flat_event(x) for x in (report.get("events") or [])]
    return {
        "match": {
            "seed": seed, "ruleRevision": REVISION, "skillLevel": 10,
            "scene": report.get("scene") or {}, "teamA": team_a, "teamB": team_b,
            "winner": report.get("winner"), "endRound": report.get("endRound"),
            "summary": report.get("summary") or {},
        },
        "units": units, "modifiers": modifiers,
        "events": events,
        "heroStats": hero_stats, "skillStats": skill_stats,
    }


def simulate_reference(team_a, team_b, iterations=200, seed=None, morale_a=100,
                       morale_b=100, skill_level=10, terrain="field", facilities=None):
    """按参考引擎批量模拟，输出与前端 /api/simulate 一致的统计字段。"""
    iters = max(10, min(100000, int(iterations or 200)))
    base_seed = random.randint(1, 2 ** 31 - 1) if seed is None else (int(seed) & 0xFFFFFFFF)
    win_a = win_b = draw = 0
    rounds_sum = loss_a_sum = loss_b_sum = 0.0
    win3_a = win3_b = win4_a = win4_b = 0
    for i in range(iters):
        cfg = slots_to_config(team_a, team_b, seed=(base_seed + i) & 0xFFFFFFFF,
                              morale_a=morale_a, morale_b=morale_b,
                              skill_level=skill_level, terrain=terrain,
                              facilities=facilities)
        r = run_reference(cfg)
        w = r.get("winner")
        rd = int(r.get("rounds") or 0)
        teams = r.get("teams") or {}
        la = max(0, int(teams.get("A", {}).get("initialTroops") or 0) -
                 int(teams.get("A", {}).get("troops") or 0))
        lb = max(0, int(teams.get("B", {}).get("initialTroops") or 0) -
                 int(teams.get("B", {}).get("troops") or 0))
        if w == "A":
            win_a += 1
            if rd <= 3: win3_a += 1
            if rd <= 4: win4_a += 1
        elif w == "B":
            win_b += 1
            if rd <= 3: win3_b += 1
            if rd <= 4: win4_b += 1
        else:
            draw += 1
        rounds_sum += rd
        loss_a_sum += la
        loss_b_sum += lb
    return {
        "seed": base_seed, "iterations": iters,
        "winRateA": win_a / iters, "winRateB": win_b / iters, "drawRate": draw / iters,
        "avgRounds": rounds_sum / iters, "avgLossA": loss_a_sum / iters,
        "avgLossB": loss_b_sum / iters,
        "damageExchangeRatio": (loss_b_sum / loss_a_sum) if loss_a_sum > 0 else 999,
        "winRateByRound3A": win3_a / iters, "winRateByRound4A": win4_a / iters,
        "winRateByRound3B": win3_b / iters, "winRateByRound4B": win4_b / iters,
        "ruleRevision": REVISION, "core": "reference",
    }
