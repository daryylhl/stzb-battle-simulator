# -*- coding: utf-8 -*-
"""战斗规则后台配置（L1 全局规则常量 + L2 战法数据覆盖）。

存储：<root>/_admin_data/rules.sqlite3（与访问统计库、推荐库分离，部署覆盖不会冲掉）
  cfg_state(id=1, rev, json, updated_at, updated_by)   —— 当前生效配置（仅保存覆盖项）
  cfg_history(id, at, by, action, target, rev, json)    —— 最近 50 次变更快照，可回滚
json 结构：{"rules": {"dotted.key": value, ...}, "overrides": {"tacticId": {"path": value, ...}}}

- L1 全局规则：引擎 DEFAULT_RULES 的数值常量，按点分路径覆盖（如 dmg.physTroopK）。
- L2 战法数据：针对单个战法的 phases/effects 数值覆盖，按路径 patch，原始 data.js 不改。
"""
import json
import os
import re
import sqlite3
import threading
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE) if os.path.basename(HERE) == "engine" else HERE
DATA_DIR = os.path.join(ROOT, "_admin_data")
DB_FILE = os.path.join(DATA_DIR, "rules.sqlite3")
DATA_JS = os.path.join(HERE, "refcore", "data.js")

_LOCK = threading.RLock()

# ---------------------------------------------------------------------------
# L1 规则 schema（与 engine/refcore/engine.js 的 DEFAULT_RULES 一一对应）
# ---------------------------------------------------------------------------
SCHEMA = [
    {
        "id": "battle", "title": "基础战斗",
        "items": [
            {"key": "battle.maxRounds", "label": "最大回合数", "type": "int",
             "default": 8, "min": 1, "max": 30, "step": 1,
             "desc": "战斗最多进行的正式回合数；到回合上限双方大营均存活则判平局。"},
            {"key": "battle.moraleBase", "label": "士气基准", "type": "number",
             "default": 100, "min": 0, "max": 200, "step": 1,
             "desc": "双方未指定士气时的默认士气值，也是士气修正的基准点（士气等于此值时无修正）。"},
            {"key": "battle.moraleK", "label": "士气系数", "type": "number",
             "default": 0.006, "min": -0.01, "max": 0.01, "step": 0.0005,
             "desc": "每 1 点士气对发动率 / 效果生效几率的修正系数；0.006 表示士气每 ±10 点，几率 ±6%。"},
        ],
    },
    {
        "id": "dmg", "title": "伤害公式",
        "items": [
            {"key": "dmg.physTroopK", "label": "物理·兵力基础系数", "type": "number",
             "default": 373, "min": 0, "max": 100000, "step": 1,
             "desc": "物理伤害的兵力基础 = 该值 × 兵力 ÷ (兵力项分母 + 兵力)。"},
            {"key": "dmg.physTroopBase", "label": "物理·兵力基础分母", "type": "number",
             "default": 7700, "min": 1, "max": 1000000, "step": 1, "desc": "物理兵力基础公式的分母常数。"},
            {"key": "dmg.stratTroopK", "label": "策略·兵力基础系数", "type": "number",
             "default": 178, "min": 0, "max": 100000, "step": 1,
             "desc": "策略伤害的兵力基础系数（燃烧/恐慌/妖术等持续伤害另除以 DoT 除数）。"},
            {"key": "dmg.stratTroopBase", "label": "策略·兵力基础分母", "type": "number",
             "default": 6459, "min": 1, "max": 1000000, "step": 1, "desc": "策略兵力基础公式的分母常数。"},
            {"key": "dmg.mainK", "label": "主要伤害系数", "type": "number",
             "default": 300, "min": 0, "max": 100000, "step": 1,
             "desc": "主要伤害 = 该值 × 兵力 ÷ (主要伤害分母 + 兵力) × 伤害率 × 增减伤 × 属性影响。"},
            {"key": "dmg.mainBase", "label": "主要伤害分母", "type": "number",
             "default": 3500, "min": 1, "max": 1000000, "step": 1, "desc": "主要伤害公式的分母常数。"},
            {"key": "dmg.physRandomMin", "label": "物理随机下限", "type": "number",
             "default": 0.30, "min": 0, "max": 1, "step": 0.01,
             "desc": "攻击基础伤害的随机倍率下限，随机档位 = 下限 + 步长 × [0, 步数]。"},
            {"key": "dmg.physRandomSteps", "label": "物理随机档数", "type": "int",
             "default": 10, "min": 0, "max": 100, "step": 1, "desc": "攻击基础伤害随机倍率的档位数量。"},
            {"key": "dmg.physRandomStep", "label": "物理随机步长", "type": "number",
             "default": 0.01, "min": 0, "max": 1, "step": 0.005, "desc": "每档随机倍率的增量。"},
            {"key": "dmg.shakeAttrCoef", "label": "动摇·属性系数", "type": "number",
             "default": 0.4, "min": 0, "max": 5, "step": 0.05, "desc": "动摇类伤害用攻击属性替代随机倍率的系数。"},
            {"key": "dmg.stratAttrCoef", "label": "策略·谋略系数", "type": "number",
             "default": 0.5, "min": 0, "max": 5, "step": 0.05, "desc": "策略伤害的谋略基础系数。"},
            {"key": "dmg.stratDotAttrCoef", "label": "持续伤害·谋略系数", "type": "number",
             "default": 0.25, "min": 0, "max": 5, "step": 0.05, "desc": "燃烧/恐慌/妖术等持续策略伤害的谋略基础系数。"},
            {"key": "dmg.dotTroopDiv", "label": "持续伤害·兵力除数", "type": "number",
             "default": 3, "min": 1, "max": 100, "step": 0.5, "desc": "持续伤害的兵力基础除以该值。"},
            {"key": "dmg.intelThreshold", "label": "谋略影响阈值", "type": "number",
             "default": 50, "min": 0, "max": 1000, "step": 1,
             "desc": "目标谋略低于该值时策略伤害影响系数为 1，高于该值按 75−9375/(75+谋略) 衰减。"},
            {"key": "dmg.rateRoundBias", "label": "伤害率取整偏置", "type": "number",
             "default": 0.1, "min": 0, "max": 1, "step": 0.05,
             "desc": "伤害率按 1% 取整：floor(伤害率×100 + 偏置)/100；0.1 即「八舍九入」。"},
        ],
    },
    {
        "id": "tacticLevel", "title": "战法等级",
        "items": [
            {"key": "tacticLevel.max", "label": "战法最高等级", "type": "int",
             "default": 10, "min": 1, "max": 20, "step": 1, "desc": "战法等级上限，满级取 100% 数值。"},
            {"key": "tacticLevel.minRatio", "label": "1级效果比例", "type": "number",
             "default": 0.5, "min": 0, "max": 1, "step": 0.01,
             "desc": "1 级战法效果相对满级的比例（当前 1 级 50%，线性升至满级 100%）。"},
        ],
    },
    {
        "id": "trigger", "title": "触发与阈值",
        "items": [
            {"key": "trigger.hpThresholds", "label": "兵力阈值档位", "type": "numberList",
             "default": [0.9, 0.8, 0.7, 0.6], "min": 0.01, "max": 0.99,
             "desc": "未指定 threshold 的 hpThreshold 类效果，按这些兵力比例档位触发（每档每场一次）；用英文逗号分隔。"},
            {"key": "trigger.togetherShareRatio", "label": "同心分摊比例", "type": "number",
             "default": 0.15, "min": 0, "max": 1, "step": 0.01,
             "desc": "「同心」状态下每名同心友军为受击者分摊伤害的比例。"},
        ],
    },
]

DEFAULTS = {}
for _g in SCHEMA:
    for _it in _g["items"]:
        DEFAULTS[_it["key"]] = _it["default"]

ON_VALUES = [
    "prep", "roundStart", "actionStart", "activate", "afterTactic", "afterNormal",
    "roundEnd", "attemptTactic", "beforeDamaged", "dealtDamage", "damaged",
    "enemyDamaged", "appliedDot", "hpThreshold", "attrUp", "attrDown",
    "beforeNegative", "actionEnd", "healReceived",
]

_OVERRIDE_RE = re.compile(
    r"^(probability\.(min|max)|prepare|"
    r"phases\.(\d+)\.(on|chance|duration|threshold|window\.(minRound|maxRound))|"
    r"phases\.(\d+)\.effects\.(\d+)\.([A-Za-z_][A-Za-z0-9_]*))$"
)


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# 存储
# ---------------------------------------------------------------------------
def _conn():
    os.makedirs(DATA_DIR, exist_ok=True)
    c = sqlite3.connect(DB_FILE, timeout=20.0)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=20000")
    c.executescript("""
    CREATE TABLE IF NOT EXISTS cfg_state (
      id INTEGER PRIMARY KEY CHECK(id=1),
      rev INTEGER NOT NULL DEFAULT 0,
      json TEXT NOT NULL DEFAULT '{}',
      updated_at TEXT NOT NULL DEFAULT '',
      updated_by TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS cfg_history (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      at TEXT NOT NULL, by TEXT NOT NULL, action TEXT NOT NULL,
      target TEXT NOT NULL DEFAULT '', rev INTEGER NOT NULL, json TEXT NOT NULL
    );
    """)
    return c


def _empty_state():
    return {"rev": 0, "rules": {}, "overrides": {}, "updated_at": "", "updated_by": ""}


def _load_state():
    try:
        if not os.path.isfile(DB_FILE):
            return _empty_state()
        c = _conn()
        try:
            row = c.execute("SELECT rev, json, updated_at, updated_by FROM cfg_state WHERE id=1").fetchone()
        finally:
            c.close()
        if not row:
            return _empty_state()
        try:
            data = json.loads(row["json"] or "{}")
        except Exception:
            data = {}
        rules = data.get("rules") if isinstance(data.get("rules"), dict) else {}
        ovs = data.get("overrides") if isinstance(data.get("overrides"), dict) else {}
        return {"rev": int(row["rev"] or 0), "rules": rules, "overrides": ovs,
                "updated_at": row["updated_at"] or "", "updated_by": row["updated_by"] or ""}
    except Exception:
        return _empty_state()


def _commit(rules, overrides, by, action, target):
    snap = {"rules": rules, "overrides": overrides}
    js = json.dumps(snap, ensure_ascii=False, separators=(",", ":"))
    now = _now()
    c = _conn()
    try:
        with _LOCK:
            row = c.execute("SELECT rev FROM cfg_state WHERE id=1").fetchone()
            rev = int(row["rev"] if row else 0) + 1
            c.execute(
                "INSERT INTO cfg_state(id,rev,json,updated_at,updated_by) VALUES(1,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET rev=excluded.rev, json=excluded.json, "
                "updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                (rev, js, now, by or "管理员"))
            c.execute(
                "INSERT INTO cfg_history(at,by,action,target,rev,json) VALUES(?,?,?,?,?,?)",
                (now, by or "管理员", action, str(target or ""), rev, js))
            c.execute("DELETE FROM cfg_history WHERE id NOT IN "
                      "(SELECT id FROM cfg_history ORDER BY id DESC LIMIT 50)")
            c.commit()
            return rev
    finally:
        c.close()


def effective_rules(state=None):
    st = state or _load_state()
    out = {}
    for k, d in DEFAULTS.items():
        out[k] = st["rules"].get(k, d)
    return out


def public_payload():
    st = _load_state()
    return {"ok": True, "rev": st["rev"], "rules": st["rules"], "overrides": st["overrides"],
            "updatedAt": st["updated_at"], "updatedBy": st["updated_by"]}


def admin_payload():
    st = _load_state()
    return {"ok": True, "rev": st["rev"], "updatedAt": st["updated_at"], "updatedBy": st["updated_by"],
            "groups": SCHEMA, "values": effective_rules(st), "defaults": DEFAULTS,
            "overridesCount": len(st["overrides"])}


# ---------------------------------------------------------------------------
# L1 校验与保存
# ---------------------------------------------------------------------------
def _coerce_value(item, raw):
    typ = item["type"]
    key = item["key"]
    if typ == "numberList":
        if isinstance(raw, str):
            parts = [x.strip() for x in raw.replace("，", ",").split(",") if x.strip()]
            try:
                vals = [float(x) for x in parts]
            except ValueError:
                raise ValueError("%s 需要数字列表（英文逗号分隔）" % key)
        elif isinstance(raw, (list, tuple)):
            try:
                vals = [float(x) for x in raw]
            except (TypeError, ValueError):
                raise ValueError("%s 需要数字列表" % key)
        else:
            raise ValueError("%s 需要数字列表" % key)
        if not vals or len(vals) > 20:
            raise ValueError("%s 需要 1~20 个档位" % key)
        lo, hi = float(item.get("min", 0)), float(item.get("max", 1))
        for v in vals:
            if v != v or v < lo or v > hi:
                raise ValueError("%s 的每个档位必须在 %s~%s 之间" % (key, lo, hi))
        out = []
        for v in vals:
            if v not in out:
                out.append(v)
        return out
    if isinstance(raw, bool) or raw is None or raw == "":
        raise ValueError("%s 需要数字" % key)
    try:
        v = float(raw)
    except (TypeError, ValueError):
        raise ValueError("%s 需要数字" % key)
    if v != v or v in (float("inf"), float("-inf")):
        raise ValueError("%s 不是有效数字" % key)
    if typ == "int":
        if abs(v - round(v)) > 1e-9:
            raise ValueError("%s 需要整数" % key)
        v = int(round(v))
    lo, hi = item.get("min"), item.get("max")
    if lo is not None and v < lo:
        raise ValueError("%s 不能小于 %s" % (key, lo))
    if hi is not None and v > hi:
        raise ValueError("%s 不能大于 %s" % (key, hi))
    return v


def _schema_items():
    return {it["key"]: it for g in SCHEMA for it in g["items"]}


def save_rules(values, by="管理员"):
    if not isinstance(values, dict):
        raise ValueError("参数格式错误")
    items = _schema_items()
    st = _load_state()
    rules = dict(st["rules"])
    for key, raw in values.items():
        if key not in items:
            raise ValueError("未知规则项：%s" % key)
        val = _coerce_value(items[key], raw)
        if val == items[key]["default"]:
            rules.pop(key, None)
        else:
            rules[key] = val
    _commit(rules, st["overrides"], by, "rules.save", ",".join(sorted(values.keys()))[:300])
    return admin_payload()


def reset_rules(keys=None, reset_all=False, by="管理员"):
    st = _load_state()
    rules = dict(st["rules"])
    if reset_all:
        keys = list(rules.keys())
    keys = keys or []
    items = _schema_items()
    for k in keys:
        if k not in items:
            raise ValueError("未知规则项：%s" % k)
        rules.pop(k, None)
    _commit(rules, st["overrides"], by, "rules.reset", "all" if reset_all else ",".join(keys)[:300])
    return admin_payload()


# ---------------------------------------------------------------------------
# L2 战法目录与覆盖
# ---------------------------------------------------------------------------
_TAC_CACHE = {"mtime": None, "map": None}


def tactic_catalog():
    try:
        mt = os.path.getmtime(DATA_JS)
    except OSError:
        return {}
    if _TAC_CACHE["map"] is not None and _TAC_CACHE["mtime"] == mt:
        return _TAC_CACHE["map"]
    with open(DATA_JS, encoding="utf-8") as f:
        s = f.read()
    i = s.find("{")
    j = s.rfind("}")
    data = json.loads(s[i:j + 1])
    mp = {}
    for t in data.get("tactics") or []:
        mp[str(t.get("id"))] = t
    _TAC_CACHE["mtime"] = mt
    _TAC_CACHE["map"] = mp
    return mp


def _get_path(obj, path):
    cur = obj
    for part in str(path).split("."):
        if isinstance(cur, list):
            if not part.isdigit() or int(part) >= len(cur):
                return None
            cur = cur[int(part)]
        elif isinstance(cur, dict):
            if part not in cur:
                return None
            cur = cur[part]
        else:
            return None
    return cur


def _check_patch_value(tactic, path, value, m):
    """校验并返回规范化后的值；不合法抛 ValueError。"""
    # 目标是否存在
    if path.startswith("probability."):
        if not isinstance(tactic.get("probability"), dict):
            raise ValueError("该战法没有发动率字段")
        sub = path.split(".")[1]
        if sub not in ("min", "max"):
            raise ValueError("不支持的发动率字段")
        if isinstance(value, bool) or value is None:
            raise ValueError("发动率需要数字")
        v = float(value)
        if not (0 <= v <= 1):
            raise ValueError("发动率必须在 0~1 之间（即 0%~100%）")
        return v
    if path == "prepare":
        if isinstance(value, bool) or value is None:
            raise ValueError("准备回合需要整数")
        v = float(value)
        if v != int(v) or not (0 <= v <= 8):
            raise ValueError("准备回合需要 0~8 的整数")
        return int(v)
    if path.startswith("phases."):
        phases = tactic.get("phases") or []
        if ".effects." in path:
            i = int(m.group(6))
            j = int(m.group(7))
            field = m.group(8)
            if i >= len(phases):
                raise ValueError("阶段序号超出范围")
            effects = phases[i].get("effects") or []
            if j >= len(effects):
                raise ValueError("效果序号超出范围")
            eff = effects[j]
            if field not in eff:
                raise ValueError("该效果没有字段 %s" % field)
            base = eff.get(field)
            if isinstance(base, str) or isinstance(base, bool):
                raise ValueError("字段 %s 不是数值，不能在此修改" % field)
            if value is None or value == "":
                if base is None:
                    return None
                raise ValueError("字段 %s 需要数字" % field)
            if isinstance(value, bool):
                raise ValueError("字段 %s 需要数字" % field)
            try:
                v = float(value)
            except (TypeError, ValueError):
                raise ValueError("字段 %s 需要数字" % field)
            if v != v or v in (float("inf"), float("-inf")):
                raise ValueError("字段 %s 不是有效数字" % field)
            if field in ("chance", "procChance", "extraTargetChance"):
                if not (0 <= v <= 1):
                    raise ValueError("%s 必须在 0~1 之间" % field)
            elif field in ("count", "hits", "stacks", "charges", "extraTargetCount", "maxTimes"):
                if not (0 <= v <= 100):
                    raise ValueError("%s 必须在 0~100 之间" % field)
            elif field in ("duration", "rounds"):
                if not (0 <= v <= 50):
                    raise ValueError("%s 必须在 0~50 之间" % field)
            elif not (-1000000 <= v <= 1000000):
                raise ValueError("%s 超出允许范围" % field)
            return v
        i = int(m.group(3))
        if i >= len(phases):
            raise ValueError("阶段序号超出范围")
        ph = phases[i]
        if m.group(4) == "on":
            if value not in ON_VALUES:
                raise ValueError("不支持的触发时点：%s" % value)
            return value
        if m.group(4) == "chance":
            if value is None or value == "":
                return None
            if isinstance(value, bool):
                raise ValueError("几率需要数字")
            v = float(value)
            if not (0 <= v <= 1):
                raise ValueError("阶段几率必须在 0~1 之间")
            return v
        if m.group(4) == "duration":
            v = float(value)
            if v != int(v) or not (0 <= v <= 50):
                raise ValueError("持续回合需要 0~50 的整数")
            return int(v)
        if m.group(4) == "threshold":
            v = float(value)
            if not (0 < v <= 1):
                raise ValueError("兵力阈值必须在 0~1 之间")
            return v
        if m.group(4).startswith("window."):
            if not isinstance(ph.get("window"), dict):
                raise ValueError("该阶段没有回合窗，不能设置回合窗")
            if value is None or value == "":
                return None
            v = float(value)
            if v != int(v) or not (0 <= v <= 30):
                raise ValueError("回合窗需要 0~30 的整数")
            return int(v)
        raise ValueError("不支持的阶段字段")


def clean_tactic_patch(tactic, patch):
    if not isinstance(patch, dict):
        raise ValueError("覆盖内容格式错误")
    cleaned = {}
    for path, value in patch.items():
        m = _OVERRIDE_RE.match(str(path))
        if not m:
            raise ValueError("不支持的字段路径：%s" % path)
        val = _check_patch_value(tactic, str(path), value, m)
        base = _get_path(tactic, str(path))
        if isinstance(val, (int, float)) and isinstance(base, (int, float)) and not isinstance(base, bool):
            if abs(float(val) - float(base)) < 1e-12:
                continue
        elif val == base:
            continue
        cleaned[str(path)] = val
    return cleaned


def tactic_list(q=""):
    q = str(q or "").strip().lower()
    cat = tactic_catalog()
    st = _load_state()
    ovs = st["overrides"]
    rows = []
    for tid, t in cat.items():
        name = str(t.get("name") or "")
        if q and q not in name.lower() and q != tid and q not in tid:
            continue
        prob = t.get("probability")
        rows.append({
            "id": t.get("id"), "name": name, "kind": t.get("kind"), "quality": t.get("quality"),
            "prepare": t.get("prepare"), "probability": prob,
            "phaseCount": len(t.get("phases") or []),
            "overridden": tid in ovs, "overrideCount": len(ovs.get(tid) or {}),
        })
    rows.sort(key=lambda r: (0 if r["overridden"] else 1, r["kind"] or "", r["name"]))
    return {"ok": True, "total": len(rows), "items": rows[:120]}


def tactic_detail(tid):
    tid = str(tid or "").strip()
    cat = tactic_catalog()
    t = cat.get(tid)
    if not t:
        raise ValueError("战法不存在")
    st = _load_state()
    patch = st["overrides"].get(tid) or {}
    return {"ok": True, "id": t.get("id"), "tactic": t, "patch": patch, "overridden": bool(patch)}


def save_tactic_override(tid, patch, by="管理员"):
    tid = str(tid or "").strip()
    cat = tactic_catalog()
    t = cat.get(tid)
    if not t:
        raise ValueError("战法不存在")
    cleaned = clean_tactic_patch(t, patch or {})
    st = _load_state()
    ovs = dict(st["overrides"])
    if cleaned:
        ovs[tid] = cleaned
        action = "tactic.override"
    else:
        ovs.pop(tid, None)
        action = "tactic.reset"
    _commit(st["rules"], ovs, by, action, "%s:%s" % (tid, t.get("name") or ""))
    return {"ok": True, "detail": tactic_detail(tid), "rev": _load_state()["rev"]}


def reset_tactic_override(tid, by="管理员"):
    return save_tactic_override(tid, {}, by=by)


# ---------------------------------------------------------------------------
# 历史与回滚
# ---------------------------------------------------------------------------
def history(limit=30):
    try:
        if not os.path.isfile(DB_FILE):
            return {"ok": True, "items": []}
        c = _conn()
        try:
            rows = c.execute(
                "SELECT id, at, by, action, target, rev FROM cfg_history ORDER BY id DESC LIMIT ?",
                (int(limit),)).fetchall()
        finally:
            c.close()
        return {"ok": True, "items": [dict(r) for r in rows]}
    except Exception:
        return {"ok": True, "items": []}


def rollback(hid, by="管理员"):
    try:
        hid = int(hid)
    except (TypeError, ValueError):
        raise ValueError("历史记录 ID 无效")
    c = _conn()
    try:
        row = c.execute("SELECT json FROM cfg_history WHERE id=?", (hid,)).fetchone()
    finally:
        c.close()
    if not row:
        raise ValueError("历史记录不存在")
    try:
        snap = json.loads(row["json"] or "{}")
    except Exception:
        raise ValueError("历史快照损坏")
    rules = snap.get("rules") if isinstance(snap.get("rules"), dict) else {}
    ovs = snap.get("overrides") if isinstance(snap.get("overrides"), dict) else {}
    _commit(rules, ovs, by, "rollback", str(hid))
    return admin_payload()


# ---------------------------------------------------------------------------
# 供 refcore_bridge / 测试读取
# ---------------------------------------------------------------------------
_ENGINE_CACHE = {"sig": None, "payload": ({}, {})}


def _stat_sig():
    parts = []
    for p in (DB_FILE, DB_FILE + "-wal"):
        try:
            st = os.stat(p)
            parts.append((st.st_mtime_ns, st.st_size))
        except OSError:
            parts.append(None)
    return tuple(parts)


def engine_payload():
    """返回 (rules_sparse, overrides)。按 DB 文件 mtime 缓存，避免每次对局都读库。"""
    sig = _stat_sig()
    if _ENGINE_CACHE["sig"] == sig:
        return _ENGINE_CACHE["payload"]
    st = _load_state()
    payload = (dict(st["rules"]), dict(st["overrides"]))
    _ENGINE_CACHE["sig"] = sig
    _ENGINE_CACHE["payload"] = payload
    return payload


if __name__ == "__main__":
    # 简易命令行：python rule_config.py defaults  → 打印引擎默认规则 JSON（用于一致性校验）
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "defaults":
        print(json.dumps(effective_rules(), ensure_ascii=False, sort_keys=True))
    elif len(sys.argv) > 1 and sys.argv[1] == "public":
        print(json.dumps(public_payload(), ensure_ascii=False))
    else:
        print(json.dumps(admin_payload()["values"], ensure_ascii=False, indent=1))
