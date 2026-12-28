# -*- coding: utf-8 -*-
"""
目录与实例存储层（纯数据访问，不含战斗规则）。
- 读取 SQLite 运行库中的官方武将/战法/宝物/兵种目录与用户实例表
- 提供前端所需的 hero_view / skill_view / treasure_view / troop_library / effect_summary
战斗计算全部由 refcore_bridge.py 调用参考引擎完成。
"""
import ast
import json
import os
import re
from itertools import combinations

import db_sqlite
import target_rules

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
RULES_FILE = os.path.join(BASE_DIR, "catalog", "rules.json")

# 启动即确保 SQLite 运行库就绪（幂等；目录哈希未变时无导入开销）
db_sqlite.bootstrap()

with open(RULES_FILE, encoding="utf-8") as _f:
    RULES = json.load(_f)

# 前端展示兼容常量（战斗规则由参考引擎决定，不再用于结算）
MAX_ROUND = int(RULES.get("maxRound", 8))
DEFAULT_TROOPS = int(RULES.get("defaultTroops", 10000))
CITY_ATTR_BONUS = float(RULES.get("cityAttrBonus", 20.0))
DMG_K = 0.85
TROOPS_POW = float(RULES.get("troopsPow", 0.8))
ATTR_SCALE = float(RULES.get("attrScale", 400.0))
ATTR_MIN, ATTR_MAX = float(RULES.get("attrMin", 0.40)), float(RULES.get("attrMax", 1.80))
DMG_FLOOR = float(RULES.get("dmgFloor", 0.10))
COUNTER = {tuple(k.split(">")): float(v) for k, v in RULES.get("counter", {}).items()}

# 官方兵种体系归属：高级兵种归入步 / 骑 / 弓三大体系参与相克
# 依据：stzb.163.com 官方新兵种系统公告、官网上线预告与武将配置 type_availible
TROOP_BRANCH = {
    "步": "步", "重步兵": "步", "长枪兵": "步", "禁卫": "步",
    "蛮兵": "步", "藤甲兵": "步", "白毦兵": "步", "白衣死士": "步",
    "弓": "弓", "长弓兵": "弓", "弩兵": "弓", "死士": "弓",
    "解烦兵": "弓", "连弩兵": "弓", "火矢兵": "弓", "无当飞军": "弓",
    "骑": "骑", "轻骑兵": "骑", "重骑兵": "骑", "弓骑兵": "骑",
    "铁骑兵": "骑", "象兵": "骑", "西凉铁骑": "骑", "木牛流马": "骑",
}


def troop_branch(troop):
    return TROOP_BRANCH.get((troop or "").strip(), "步")


def parse_available_troops(raw):
    """解析官方 type_availible（顿号分隔，可能含空格），返回可转高级兵种列表"""
    if not raw:
        return []
    return [s.strip() for s in re.split(r"[、,，;；]", raw) if s.strip()]


def attr_point_limit(level, advance, sex):
    """可自由分配属性点：每 10 级男 10 点 / 女 15 点，每星 10 点"""
    level = max(1, min(50, int(level or 50)))
    advance = max(0, min(5, int(advance or 0)))
    return (level // 10) * (15 if (sex or "男") == "女" else 10) + advance * 10


# ---------- 部队加成：阵营加成（点将台）与兵种加成 ----------
# 口径：网易《率土之滨》官方「部队配置·部队加成」与网易大神《科普篇五·速度属性详解》
# 阵营加成：点将台满级 10 级时，2 名同阵营全属性 +8%、3 名同阵营全属性 +10%；
#           点将台每升 1 级 +0.5%（1 级：2 人 +3.5%、3 人 +5.5%），即 2 人 3%+0.5%×等级、3 人 5%+0.5%×等级
# 兵种加成：按基础兵系（步 / 骑 / 弓）计，2 名同兵系 +5%、3 名同兵系 +10%，
#           仅加成该兵系对应的两项属性：步→攻击/防御，骑→攻击/速度，弓→防御/速度
# 叠加方式：阵营加成、兵种加成与宝物百分比词条各自以「基础面板（等级成长 + 自由属性点，不含宝物固定值）」为基准独立计算后相加（非复利），
#           再独立叠加宝物固定值、城池加成（四维各 +20）与兵种固有属性 / 兵种特性（如轻骑轻装速度 +15、重步负重速度 -15）
# 游戏实例校验（曹纯 Lv.42 轻骑，魏 3 同阵营 / 3 同骑兵，点将台 6 级，攻击分配 15，宝物攻击 +18）：
#   攻击 176.77+15=191.77，兵种 +19.17(10%)、阵营 +15.34(8%)、宝物 +18.00、城池 +20 → 264.28
CAMP_BONUS_ATTRS = ("atk", "def", "int", "spd")
TROOP_BRANCH_BONUS_ATTRS = {"步": ("atk", "def"), "骑": ("atk", "spd"), "弓": ("def", "spd")}


def trunc2(v):
    """游戏内加成数值显示口径：截断保留两位小数（如 19.177→19.17、15.3416→15.34）"""
    return int(float(v) * 100 + 1e-9) / 100.0


def camp_bonus_rate(count, command_level=10):
    """同阵营人数 (2/3) 在点将台等级下的四维加成比例"""
    n = max(0, min(3, int(count or 0)))
    lv = max(1, min(10, int(command_level or 10)))
    if n < 2:
        return 0.0
    return round((0.03 if n == 2 else 0.05) + 0.005 * lv, 4)


def troop_bonus_rate(count, branch):
    """同兵系人数 (2/3) 的兵种加成比例"""
    n = max(0, min(3, int(count or 0)))
    if n < 2 or branch not in TROOP_BRANCH_BONUS_ATTRS:
        return 0.0
    return 0.05 if n == 2 else 0.10


def team_bonus(slots, db, command_level=10):
    """计算一支部队的阵营 / 兵种加成明细，perSlot 与传入 slots 等长（空槽为 None）"""
    lv = max(1, min(10, int(command_level or 10)))
    info = []
    camp_counts, branch_counts = {}, {}
    for cfg in (slots or []):
        if not cfg or not cfg.get("heroId"):
            info.append(None)
            continue
        hero = db.hero_map.get(int(cfg["heroId"]))
        if not hero:
            info.append(None)
            continue
        camp = (hero.get("country") or "").strip()
        base_troop = (hero.get("type") or "").strip()
        allowed = [base_troop] + parse_available_troops(hero.get("type_availible"))
        chosen = (cfg.get("troop") or "").strip()
        branch = troop_branch(chosen if chosen in allowed else base_troop)
        info.append({"camp": camp, "branch": branch})
        if camp:
            camp_counts[camp] = camp_counts.get(camp, 0) + 1
        if branch in TROOP_BRANCH_BONUS_ATTRS:
            branch_counts[branch] = branch_counts.get(branch, 0) + 1
    camp_active = {c: camp_bonus_rate(n, lv) for c, n in camp_counts.items() if n >= 2}
    branch_active = {b: {"rate": troop_bonus_rate(n, b),
                         "attrs": list(TROOP_BRANCH_BONUS_ATTRS[b])}
                     for b, n in branch_counts.items() if n >= 2}
    per_slot = []
    for x in info:
        if not x:
            per_slot.append(None)
            continue
        c, b = x["camp"], x["branch"]
        per_slot.append({
            "camp": c, "branch": b,
            "campRate": camp_active.get(c, 0.0),
            "troopRate": branch_active.get(b, {}).get("rate", 0.0),
            "troopAttrs": list(TROOP_BRANCH_BONUS_ATTRS.get(b, ())),
        })
    return {"commandLevel": lv, "campCounts": camp_counts, "branchCounts": branch_counts,
            "campActive": camp_active, "branchActive": branch_active, "perSlot": per_slot}


# ---------- 称号加成（官网 army_extra.json，42 个武将组合） ----------
# 官网口径：部队中配置指定组合的武将可激活；同一组合按星级构成（5★/4★）给出固定数值。
# 称号加成是固定值加成，不参与阵营/兵种/宝物百分比放大，与城池 +20 同级独立相加。
ARMY_CONF_FILE = os.path.join(DATA_DIR, "army_extra.json")
_ARMY_CACHE = {"mtime": None, "data": None}
_ARMY_ATTR_RE = re.compile(r"(攻击|防御|谋略|速度|攻城)属性提高\+([\d.]+)")
_ARMY_DIST_RE = re.compile(r"攻击距离提高\+([\d.]+)")
_ARMY_RATE_RE = re.compile(r"【(.+?)】发动率提高\+([\d.]+)%")
_ARMY_FRONT_RE = re.compile(r"前锋受到(攻击|策略攻击)伤害降低\+([\d.]+)%")
_CN_ATTR_KEY = {"攻击": "atk", "防御": "def", "谋略": "int", "速度": "spd", "攻城": "siege"}


def load_army_extra():
    mt = db_sqlite.data_version()
    if _ARMY_CACHE["mtime"] == mt and _ARMY_CACHE["data"] is not None:
        return _ARMY_CACHE["data"]
    data = db_sqlite.catalog_army_groups()
    for a in data:
        a["memberIds"] = {int(x) for x in str(a.get("heroId") or "").split(",") if x.strip().isdigit()}
        rules = []
        try:
            for rule in ast.literal_eval(a.get("armyEffectData") or "[]"):
                eff = {}
                specials = []
                for txt in (rule.get("effect") or {}).values():
                    m = _ARMY_ATTR_RE.search(txt)
                    if m:
                        eff[_CN_ATTR_KEY[m.group(1)]] = eff.get(_CN_ATTR_KEY[m.group(1)], 0.0) + float(m.group(2))
                        continue
                    m = _ARMY_DIST_RE.search(txt)
                    if m:
                        eff["attackDist"] = eff.get("attackDist", 0) + int(float(m.group(1)))
                        continue
                    m = _ARMY_RATE_RE.search(txt)
                    if m:
                        eff.setdefault("skillRate", {})[m.group(1)] = float(m.group(2)) / 100.0
                        continue
                    m = _ARMY_FRONT_RE.search(txt)
                    if m:
                        key = "frontPhysReduce" if m.group(1) == "攻击" else "frontStratReduce"
                        eff[key] = max(eff.get(key, 0.0), float(m.group(2)) / 100.0)
                        continue
                    specials.append(txt)
                if specials:
                    eff["specials"] = specials
                rules.append({"rule": list(rule.get("rule") or []), "effect": eff})
        except (ValueError, SyntaxError, TypeError):
            rules = []
        a["parsedRules"] = rules
    _ARMY_CACHE.update({"mtime": mt, "data": data})
    return data


def army_bonus(slots, db):
    """计算部队称号组合加成；返回 active 明细与 perSlot 固定属性/特殊效果。"""
    picked = []
    for cfg in (slots or []):
        hid = int(cfg.get("heroId") or 0) if cfg and cfg.get("heroId") else 0
        h = db.hero_map.get(hid)
        if not h:
            continue
        picked.append({"id": hid, "name": h.get("name") or "", "stars": 5})
    if len(picked) < 3 or len({p["name"] for p in picked}) < 3:
        return {"active": [], "perSlot": [None] * len(slots or []), "total": {}}
    stars_key = sorted((p["stars"] for p in picked), reverse=True)
    ids = {p["id"] for p in picked}
    total = {"atk": 0.0, "def": 0.0, "int": 0.0, "spd": 0.0, "siege": 0.0,
             "attackDist": 0, "skillRate": {}, "frontPhysReduce": 0.0, "frontStratReduce": 0.0,
             "specials": []}
    active = []
    for a in load_army_extra():
        if not ids.issubset(a["memberIds"]):
            continue
        matched = next((r for r in a["parsedRules"] if sorted(r["rule"], reverse=True) == stars_key), None)
        if matched is None:
            matched = max(a["parsedRules"], key=lambda r: sum(r["rule"]), default=None) if a["parsedRules"] else None
        if matched is None:
            continue
        eff = matched["effect"]
        active.append({"name": a["armyName"], "rule": matched["rule"],
                       "desc": a.get("armyEffect") or "", "effect": eff})
        for k in ("atk", "def", "int", "spd", "siege"):
            total[k] += float(eff.get(k) or 0.0)
        total["attackDist"] += int(eff.get("attackDist") or 0)
        for sk, v in (eff.get("skillRate") or {}).items():
            total["skillRate"][sk] = max(total["skillRate"].get(sk, 0.0), float(v))
        for k in ("frontPhysReduce", "frontStratReduce"):
            total[k] = max(total[k], float(eff.get(k) or 0.0))
        for txt in (eff.get("specials") or []):
            if txt not in total["specials"]:
                total["specials"].append(txt)
    if not active:
        return {"active": [], "perSlot": [None] * len(slots or []), "total": {}}
    per = [dict(total) for _ in (slots or [])]
    return {"active": active, "perSlot": per, "total": total}


# ---------- 兵种库：全兵种、官方通用特性与专属特性 ----------
# 特性定义唯一出处：SQLite catalog_trait_effect（EffectSpec 行，源自 trait_effects.py）
# 口径来源：网易《率土之滨》官方新兵种公告、2025-06-25 例行更新（地利 24/10/6）、
# 2025-12-31 平衡性调整、2026-03-25 烽火无疆公告，以及用户人工确认口径
TROOP_ORDER = [k for k, v in TROOP_BRANCH.items()]

_TRAIT_CACHE = {"ver": None, "data": None}


def _load_traits():
    """按 dataVersion 缓存从 catalog_trait_effect 编译的运行期特性结构。"""
    import trait_effects
    ver = db_sqlite.data_version()
    if _TRAIT_CACHE["ver"] != ver or _TRAIT_CACHE["data"] is None:
        compiled = trait_effects.compile_all(db_sqlite.trait_effect_rows())
        compiled["COMMON_TRAIT_MAP"] = {
            t["name"]: dict(t, branch=br)
            for br, lst in compiled["common"].items() for t in lst}
        _TRAIT_CACHE["ver"] = ver
        _TRAIT_CACHE["data"] = compiled
    return _TRAIT_CACHE["data"]


def reload_traits():
    _TRAIT_CACHE["ver"] = None
    return _load_traits()


_traits = _load_traits()
COMMON_TRAITS = _traits["common"]
COMMON_TRAIT_MAP = _traits["COMMON_TRAIT_MAP"]
EXCLUSIVE_TRAITS = _traits["exclusive_traits"]
EXCLUSIVE_EFFECTS = _traits["exclusive_effects"]


def _exclusive_effects(troop_name):
    """返回所选高级兵种默认特征属性的结算效果（源自 catalog_trait_effect）"""
    global COMMON_TRAITS, COMMON_TRAIT_MAP, EXCLUSIVE_TRAITS, EXCLUSIVE_EFFECTS
    t = _load_traits()
    COMMON_TRAITS, COMMON_TRAIT_MAP = t["common"], t["COMMON_TRAIT_MAP"]
    EXCLUSIVE_TRAITS, EXCLUSIVE_EFFECTS = t["exclusive_traits"], t["exclusive_effects"]
    if not troop_name or troop_name in BASE_TROOPS:
        return []
    out = []
    for item in EXCLUSIVE_TRAITS.get(troop_name, []):
        out.extend(EXCLUSIVE_EFFECTS.get((troop_name, item["name"]), []))
    return out


TROOP_CONF_FILE = os.path.join(DATA_DIR, "troop_traits.json")


_TROOP_CONF_CACHE = {"mtime": None, "data": {}}


def load_troop_config():
    """从 SQLite 读取每个兵种独立设置的通用特性（按数据版本缓存）"""
    ver = db_sqlite.data_version()
    if _TROOP_CONF_CACHE["mtime"] == ver:
        return _TROOP_CONF_CACHE["data"]
    d = db_sqlite.troop_configs()
    _TROOP_CONF_CACHE["mtime"] = ver
    _TROOP_CONF_CACHE["data"] = d
    return d


def save_troop_config(data):
    db_sqlite.replace_troop_configs(data)
    _TROOP_CONF_CACHE["mtime"] = None


# ---------- 宝物库：稀世宝物固定基础属性强化 + 官方锻造属性区间调整 ----------
TREASURE_CONF_FILE = os.path.join(DATA_DIR, "treasure_config.json")
FORGE_CONF_FILE = os.path.join(DATA_DIR, "gear_feature_extra.json")  # 网易官方锻造词条配置
_TREASURE_CONF_CACHE = {"mtime": None, "data": {}}
_FORGE_GROUPS = None
ENHANCE_LIMITS = (10, 5)       # 官网：强化等级1~5必强第1条，6~10可选第1或第2条
ENHANCE_TOTAL = 10             # 稀世宝物强化等级上限 10；满 10 级激活第 3 词条与锻造效果
ENHANCE_VALUE_RE = re.compile(r"((?:提高|降低|无视)(?:目标)?)([\d.]+)(%?)")
_FORGE_TOKEN = re.compile(r"#([^#]+)#")


def forge_desc_text(raw):
    """官方锻造描述中的 #5%~15%# / #10~30# 区间转为可读文本"""
    d = raw or ""
    d = re.sub(r"#\s*([\d.]+)\s*%\s*~\s*([\d.]+)\s*%\s*#", r"\1%~\2%", d)
    d = re.sub(r"#\s*([\d.]+)\s*[-~]\s*([\d.]+)\s*#", r"\1~\2", d)
    return d.replace("#", "").replace("\\", "/")


def _forge_num_pair(tok):
    """从 #...# 中解析 (下限, 上限, 百分号)"""
    m = re.search(r"([\d.]+)\s*%\s*[-~]\s*([\d.]+)\s*%", tok)
    if m:
        return float(m.group(1)), float(m.group(2)), "%"
    m = re.search(r"([\d.]+)\s*[-~]\s*([\d.]+)", tok)
    if m:
        return float(m.group(1)), float(m.group(2)), ""
    m = re.search(r"([\d.]+)\s*(%?)", tok)
    if m:
        return float(m.group(1)), float(m.group(1)), m.group(2)
    return 0.0, 0.0, ""


def parse_forge_range(raw):
    """解析官方锻造词条的波动区间，返回可用数值范围与最终描述模板"""
    d = (raw or "").replace("\\", "/")
    toks = list(_FORGE_TOKEN.finditer(d))
    chosen = None
    for m in toks:
        lo, hi, unit = _forge_num_pair(m.group(1))
        if "%" in unit and hi > lo:
            chosen = m
            break
    if chosen is None:
        for m in toks:
            lo, hi, unit = _forge_num_pair(m.group(1))
            if hi > lo:
                chosen = m
                break
    if chosen is None and toks:
        chosen = toks[0]
    if chosen is None:
        return {"low": 0.0, "high": 0.0, "unit": "", "template": d,
                "hasRange": False, "desc": d}
    lo, hi, unit = _forge_num_pair(chosen.group(1))
    template = d[:chosen.start()] + "{v}" + unit + d[chosen.end():]
    return {"low": lo, "high": hi, "unit": unit, "template": template,
            "hasRange": hi > lo, "desc": forge_desc_text(raw)}


def fmt_forge_value(v):
    """数值展示：整数不带小数点，小数最多保留 1 位"""
    v = float(v)
    return ("%.1f" % v).rstrip("0").rstrip(".") if abs(v - round(v)) > 1e-9 else str(int(round(v)))


def forge_desc_at(rng, value):
    """按所选最终数值生成锻造属性描述"""
    return rng["template"].replace("{v}", fmt_forge_value(value))


def enhanced_base_desc(desc, times):
    """官网强化：所选词条「提高/降低/无视」后的主数值每次+基础值（最终 = 基础×(1+强化次数)）。

    回合数、距离与条件阈值（如「前4回合」「初始统率值低于3」）保持不变；
    同句多段效果数值（如泰阿·明镜的谋略2.0与额外防御1.5）按同一倍率同步放大。
    """
    d = desc or ""
    times = max(0, int(times or 0))
    if times == 0 or not d:
        return d
    factor = 1 + times
    return ENHANCE_VALUE_RE.sub(
        lambda m: "%s%.1f%s" % (m.group(1), float(m.group(2)) * factor, m.group(3)), d)


def load_forge_groups():
    """按 featureGroup 返回各宝物的官方锻造词条列表（含波动区间），源自 SQLite 目录"""
    return db_sqlite.catalog_forge_groups()


def treasure_rules():
    """宝物展示规则（catalog/rules.json）"""
    return RULES.get("treasureRules") or {}


def _normalize_treasure_conf(d):
    """统一为 {"items": [{"uid","id","forge","forgeValue","enhance"}, ...]}；兼容旧的单宝物单配置字典"""
    if not isinstance(d, dict):
        return {"items": []}
    if isinstance(d.get("items"), list):
        items = []
        for x in d["items"]:
            if isinstance(x, dict) and x.get("id"):
                item = dict(x)
                item["uid"] = str(item.get("uid") or ("%s-1" % item["id"]))
                item["id"] = int(item["id"])
                items.append(item)
        return {"items": items}
    items = []
    for k, v in d.items():
        try:
            tid = int(k)
        except (TypeError, ValueError):
            continue
        if not isinstance(v, dict):
            v = {"forge": str(v)}
        item = dict(v)
        item["id"] = tid
        item["uid"] = str(item.get("uid") or ("%d-1" % tid))
        items.append(item)
    return {"items": items}


def load_treasure_config():
    """从 SQLite 读取宝物实例配置（按数据版本缓存）"""
    ver = db_sqlite.data_version()
    if _TREASURE_CONF_CACHE["mtime"] == ver:
        return _TREASURE_CONF_CACHE["data"]
    d = {"items": db_sqlite.treasure_instances()}
    _TREASURE_CONF_CACHE["mtime"] = ver
    _TREASURE_CONF_CACHE["data"] = d
    return d


def save_treasure_config(data):
    d = _normalize_treasure_conf(data)
    db_sqlite.replace_treasure_instances(d["items"])
    _TREASURE_CONF_CACHE["mtime"] = None


def treasure_instances():
    return load_treasure_config().get("items") or []


def treasure_instance_map():
    return {str(x["uid"]): x for x in treasure_instances()}


def next_treasure_uid(tid, items=None):
    """为同一官方宝物分配下一个可用实例编号（tid-1、tid-2 ...）"""
    used = {str(x.get("uid")) for x in (items if items is not None else treasure_instances())}
    n = 1
    while ("%s-%d" % (tid, n)) in used:
        n += 1
    return "%s-%d" % (tid, n)


def resolve_treasure_uid(val, items=None):
    """兼容旧阵容中的数字宝物 ID：映射到该宝物的第一个已配置实例"""
    if val is None or val == "":
        return None
    s = str(val)
    items = items if items is not None else treasure_instances()
    if any(str(x.get("uid")) == s for x in items):
        return s
    try:
        tid = int(s)
    except (TypeError, ValueError):
        return None
    first = next((str(x["uid"]) for x in items if int(x.get("id") or 0) == tid), None)
    return first


def normalize_treasure_config(tid, data, db):
    """校验锻造属性（官方词条 + 区间内最终数值）与前两条基础属性的强化次数"""
    t = db.treasure_map.get(int(tid))
    if not t:
        return None
    forge = str(data.get("forge") or "").strip()
    raw_enh = data.get("enhance") or [0, 0]
    if not isinstance(raw_enh, (list, tuple)) or len(raw_enh) != 2:
        raise ValueError("强化次数需为两条属性的次数列表")
    try:
        enhance = [int(x or 0) for x in raw_enh]
    except (TypeError, ValueError):
        raise ValueError("强化次数格式不正确")
    TR = treasure_rules()
    max_lv = int(TR.get("enhanceMax", ENHANCE_TOTAL))
    first_min = int(TR.get("firstWordMinEnhance", 5))
    second_max = int(TR.get("secondWordMaxEnhance", ENHANCE_LIMITS[1]))
    limits = (max_lv, second_max)
    for i, lim in enumerate(limits):
        if enhance[i] < 0 or enhance[i] > lim:
            raise ValueError("第%d条属性最多强化 %d 次" % (i + 1, lim))
    total = sum(enhance)
    if total > max_lv:
        raise ValueError("强化等级最多 %d 级" % max_lv)
    # 官网 2020-06-15：强化1~5级只能强化第1条，6~10级才可选第1或第2条
    if enhance[0] < min(total, first_min):
        raise ValueError("前%d级强化只能选择第1条基础属性" % first_min)
    val = None
    if forge:
        if total < int(TR.get("forgeUnlockLevel", max_lv)):
            raise ValueError("稀世宝物需强化至%d级才可激活锻造效果" % int(TR.get("forgeUnlockLevel", max_lv)))
        options = load_forge_groups().get(int(t.get("featureGroup") or 0), [])
        opt = next((x for x in options if x["name"] == forge), None)
        if opt is None:
            raise ValueError("「%s」不属于该宝物的官方锻造属性" % forge)
        try:
            val = float(data.get("forgeValue"))
        except (TypeError, ValueError):
            val = opt["high"]
        if val < opt["low"] - 1e-6 or val > opt["high"] + 1e-6:
            raise ValueError("锻造数值需在 %s~%s%s 之间" % (
                fmt_forge_value(opt["low"]), fmt_forge_value(opt["high"]), opt["unit"]))
        val = max(opt["low"], min(opt["high"], val))
    if not forge and not any(enhance):
        return None
    items = treasure_instances()
    uid = str(data.get("uid") or "").strip()
    if not uid:
        uid = next_treasure_uid(int(tid), items)
    elif not any(str(x.get("uid")) == uid and int(x.get("id") or 0) == int(tid) for x in items):
        raise ValueError("宝物实例不存在，请重新选择")
    return {"uid": uid, "id": int(tid), "forge": forge, "forgeValue": val, "enhance": enhance}


BASE_TROOPS = ("步", "骑", "弓")


_DIST_MOD_CACHE = {"ver": None, "data": {}}


def troop_distance_mod(troop_name):
    """从 catalog_troop.attack_distance_mod 读取兵种攻距修正（长弓 +1 / 死士 -1）。"""
    ver = db_sqlite.data_version()
    if _DIST_MOD_CACHE["ver"] != ver:
        _DIST_MOD_CACHE["data"] = {
            x["name"]: int(x.get("attackDistanceMod") or 0)
            for x in db_sqlite.catalog_troops()}
        _DIST_MOD_CACHE["ver"] = ver
    return _DIST_MOD_CACHE["data"].get((troop_name or "").strip(), 0)


def effective_troop_traits(troop_name, explicit=None):
    """返回 (生效通用特性名列表, 来源)。显式阵容配置优先，否则用兵种库默认。"""
    if explicit and len(explicit) == 2:
        return list(explicit), "custom"
    conf = (load_troop_config().get(troop_name) or {}).get("traits") or []
    if len(conf) == 2:
        return list(conf), "default"
    return troop_combos(troop_branch(troop_name))[0], "fallback"


def troop_combos(branch):
    """返回指定兵系从现行 5 项基础属性中选 2 项的全部穷举组合（共 10 种）"""
    names = [t["name"] for t in COMMON_TRAITS.get(branch, [])]
    return [list(p) for p in combinations(names, 2)]


_SELECTABLE_CACHE = {"ver": None, "data": None}


def selectable_troops():
    """170 名可选武将 type_availible 覆盖的高级兵种集合（18 个）。"""
    ver = db_sqlite.data_version()
    if _SELECTABLE_CACHE["ver"] != ver:
        db = store()
        s = set()
        for h in db.heroes:
            s.update(parse_available_troops(h.get("type_availible")))
        _SELECTABLE_CACHE["data"] = sorted(s)
        _SELECTABLE_CACHE["ver"] = ver
    return set(_SELECTABLE_CACHE["data"])


def troop_library():
    """返回完整兵种库：21 个高级兵种 × 每兵种 10 种基础属性搭配 = 210 条"""
    conf = load_troop_config()
    selectable = selectable_troops()
    all_troops = []
    combos = []
    for name in TROOP_ORDER:
        if name in BASE_TROOPS:
            continue
        br = troop_branch(name)
        exclusive = EXCLUSIVE_TRAITS.get(name, [])
        pairs = troop_combos(br)
        c = conf.get(name) or {}
        custom = str(c.get("custom") or "")[:200]
        valid = {t["name"] for t in COMMON_TRAITS.get(br, [])}
        prep = [x for x in (c.get("traits") or []) if x in valid][:2]
        default_traits = prep if len(prep) == 2 else pairs[0]
        can_pick = name in selectable
        reason = "" if can_pick else "赛季军备兵种，当前可选武将均不可转，阵容选择列表已过滤"
        all_troops.append({
            "name": name, "branch": br, "advanced": True,
            "exclusive": exclusive, "traits": default_traits,
            "combos": pairs, "custom": custom,
            "selectable": can_pick, "unselectableReason": reason,
        })
        for idx, tr in enumerate(pairs, 1):
            combos.append({
                "key": f"{name}|{'、'.join(tr)}",
                "name": name, "branch": br, "advanced": True,
                "exclusive": exclusive, "traits": tr,
                "comboIndex": idx, "comboTotal": len(pairs),
                "custom": custom, "selectable": can_pick,
                "unselectableReason": reason,
            })
    return {"troops": combos, "allTroops": all_troops,
            "commonTraits": COMMON_TRAITS, "comboCount": len(combos),
            "selectableTroops": sorted(selectable)}


def _cond_ok(cond, ctx, side):
    if not cond:
        return True
    if "rounds" in cond and not (cond["rounds"][0] <= ctx["rnd"] <= cond["rounds"][1]):
        return False
    if "vs_branch" in cond:
        key = "def_branch" if side == "out" else "atk_branch"
        if ctx.get(key) not in cond["vs_branch"]:
            return False
    if "sources" in cond and ctx.get("source") not in cond["sources"]:
        return False
    if "kinds" in cond and ctx.get("kind") not in cond["kinds"]:
        return False
    if "vs_pos" in cond:
        key = "target_pos" if side == "out" else "self_pos"
        if ctx.get(key) not in cond["vs_pos"]:
            return False
    if cond.get("max_hp") and not ctx.get("max_hp"):
        return False
    if cond.get("defender") and side != "in":
        return False
    return True


def _troop_traits(troop_name, branch, explicit=None):
    """取指定兵种的通用特性效果列表；优先使用阵容中直接选中的特性"""
    global COMMON_TRAITS, COMMON_TRAIT_MAP
    t = _load_traits()
    COMMON_TRAITS, COMMON_TRAIT_MAP = t["common"], t["COMMON_TRAIT_MAP"]
    names, _src = effective_troop_traits(troop_name, explicit)
    out = []
    for t in (names or [])[:2]:
        item = COMMON_TRAIT_MAP.get(t)
        if not item or item["branch"] != branch:
            continue
        out.append(item["effect"])
        if item.get("extra_effect"):
            out.append(item["extra_effect"])
    return out


EFFECT_CLASSES = [
    "无视防御/谋略", "受到伤害降低", "属性提高", "兵力恢复/治疗",
    "造成伤害提高", "攻击距离", "特殊机制", "其他/触发类",
]


def classify_effect(desc):
    """按语义归类到 8 大类，判定顺序与口径文档一致"""
    d = desc or ""
    if "无视" in d:
        return "无视防御/谋略"
    if "受到" in d and "降低" in d:
        return "受到伤害降低"
    if "降低" in d and "属性" in d:
        return "属性降低"
    if "属性提高" in d:
        return "属性提高"
    if "恢复" in d:
        return "兵力恢复/治疗"
    if ("伤害提高" in d) or ("伤害提升" in d) or ("伤害增加" in d):
        return "造成伤害提高"
    if "攻击距离" in d:
        return "攻击距离"
    if any(k in d for k in ("控制", "规避", "连击", "发动率", "准备回合", "叠加", "免疫")):
        return "特殊机制"
    return "其他/触发类"


def _load(name):
    with open(os.path.join(DATA_DIR, name), encoding="utf-8") as f:
        return json.load(f)


def _split_pair(names, descs):
    ns = [s.strip() for s in (names or "").split("；") if s.strip()]
    ds = [s.strip() for s in (descs or "").split("；") if s.strip()]
    return [(n, ds[i] if i < len(ds) else "") for i, n in enumerate(ns)]


def _num(text):
    m = re.findall(r"[\d.]+", text or "")
    return float(m[0]) if m else 0.0


def parse_damage_rate(desc):
    """从描述中取第一个伤害率（返回小数，如 1.40）"""
    m = re.findall(r"伤害率\s*([\d.]+)\s*%", desc or "")
    return float(m[0]) / 100.0 if m else 0.0


ATTR_NAME_MAP = (("攻击", "atk"), ("防御", "def"), ("谋略", "int"), ("速度", "spd"))
ATTR_BONUS_RE = re.compile(r"((?:[攻击防御谋略速度]{2})(?:、[攻击防御谋略速度]{2}){0,2})属性提高([\d.]+)(%?)")
COND_ATTR_RE = re.compile(r"[，,]\s*初始统率值低于([\d.]+)的武将([攻击防御谋略速度]{2})属性额外提高([\d.]+)(%?)")


def treasure_attr_for_hero(tv, hero_cost):
    """按武将条件结算宝物属性加成（泰阿·明镜：默认防御+2.0，COST<3 再+1.5）"""
    fixed = dict((tv or {}).get("attrBonus") or {})
    rate = dict((tv or {}).get("attrRate") or {})
    cost = float(hero_cost or 0.0)
    for ex in (tv or {}).get("extraAttr") or []:
        if ex.get("cond") == "heroCostLt" and cost < float(ex.get("value") or 0):
            for k, v in (ex.get("fixed") or {}).items():
                fixed[k] = fixed.get(k, 0.0) + float(v)
            for k, v in (ex.get("rate") or {}).items():
                rate[k] = rate.get(k, 0.0) + float(v)
    return fixed, rate


def parse_attr_bonus_parts(desc):
    """提取「X属性提高N / N%」类加成，分别返回 (固定值, 百分比小数)"""
    fixed, rate = {}, {}
    for m in ATTR_BONUS_RE.finditer(desc or ""):
        val = float(m.group(2))
        is_pct = m.group(3) == "%"
        target = rate if is_pct else fixed
        for key in m.group(1).split("、"):
            for cname, name in ATTR_NAME_MAP:
                if key.startswith(cname):
                    target[name] = target.get(name, 0.0) + (val / 100.0 if is_pct else val)
                    break
    return fixed, rate


def parse_attr_bonus(desc):
    """提取「X属性提高N」类加成，返回 {属性: 百分比小数或固定值}"""
    fixed, rate = parse_attr_bonus_parts(desc)
    out = dict(fixed)
    for k, v in rate.items():
        out[k] = out.get(k, 0.0) + v
    return out


# ---------- 战法战斗备注（按官方描述与战斗阶段自动生成，只读） ----------
_NOTE_TYPE_PHASE = {
    "被动": "战前准备阶段 · 被动（必然生效）",
    "指挥": "战前准备回合 · 指挥（按速度降序，通常必然生效）",
    "主动": "正式回合 1~8 · 自身行动（主动阶段）",
    "追击": "正式回合 1~8 · 普通攻击后（追击阶段）",
}
_NOTE_CTRL = ("混乱", "犹豫", "怯战", "暴走", "动摇", "恐慌", "妖术")
_NOTE_ATTRS = ("攻击", "防御", "谋略", "速度", "攻城")
_NOTE_TAG_MAP = [
    (("攻击伤害",), "造成物理攻击伤害"),
    (("策略攻击伤害", "火攻"), "造成策略攻击伤害"),
    (("急救", "持续型急救", "休整", "受到恢复效果提高", "造成恢复效果提高"), "恢复兵力 / 急救"),
    (("不可回复兵力",), "禁止恢复兵力"),
    (("发动率提高", "生效几率提高"), "提高战法发动率/效果生效几率"),
    (("发动率降低",), "降低战法发动率"),
    (("先手(预备)", "先手"), "获得先手"),
    (("攻击距离提高", "战法有效距离提高", "远攻"), "提升攻击/战法有效距离"),
    (("攻击距离降低", "战法有效距离降低"), "降低攻击/战法有效距离"),
    (("反击",), "获得反击"),
    (("分兵",), "普攻触发分兵"),
    (("连击", "连击(预备)"), "获得连击（两次普攻）"),
    (("规避", "规避(预备)"), "获得规避"),
    (("援护",), "援护友军，代其承受普通攻击"),
    (("洞察", "洞察(预备)", "免疫怯战"), "获得洞察 / 免疫控制"),
    (("挑衅",), "挑衅敌军，吸引普通攻击"),
    (("无视规避",), "无视规避"),
    (("无视兵种相克", "无视兵种相克(预备)"), "无视兵种相克"),
    (("无视敌方属性",), "无视敌方属性"),
    (("士气降低", "士气提升"), "影响士气"),
    (("伤害分摊",), "分摊所受伤害"),
    (("（立即型镇静）镇静", "镇静", "镇静(预备)", "（立即型看破）看破", "看破", "看破(预备)"), "解除 / 免疫控制或负面状态"),
    (("无法成为普通攻击目标", "无法成为主动战法目标", "无法成为追击战法目标"), "免疫指定类型选敌"),
    (("再次发动武将主动战法（跳过所有准备回合）",), "立即再次发动主动战法（跳过准备）"),
    (("减少主战法准备回合",), "缩短主战法准备回合"),
    (("处于怯战状态受伤害降低",), "怯战状态下受伤降低"),
    (("增加1个控制目标",), "增加控制目标数量"),
    (("不受指挥战法影响",), "不受指挥战法影响"),
]
_NOTE_CACHE = {}


def _note_attr_impact(tags):
    out = []
    for kind, word in (("提高", "提升"), ("降低", "降低")):
        got = [a for a in _NOTE_ATTRS if (a + "属性" + kind) in tags]
        if got:
            out.append("%s%s属性" % (word, "、".join(got)))
    return out


def _note_dmg_mod_impact(tags):
    out = []
    for side, word in (("造成的", "造成"), ("受到的", "受到")):
        for kind in ("提高", "降低"):
            got = []
            for t in tags:
                if t.startswith(side) and t.endswith("伤害" + kind):
                    label = t[len(side):-len("伤害" + kind)].strip() or "伤害"
                    if label not in got:
                        got.append(label)
            if got:
                out.append("%s%s伤害%s" % (word, "、".join(got), kind))
    return out


def skill_battle_note(s):
    """按官方战法类型/描述/效果标签生成「生效阶段 + 影响」只读备注"""
    sid = s.get("id") or s.get("name")
    if sid in _NOTE_CACHE:
        return _NOTE_CACHE[sid]
    desc = (s.get("desc") or s.get("methodDesc") or "").replace("\r", " ").replace("\n", " ").strip()
    typ = s.get("type") or ""
    prob = (s.get("probability") or "").strip()
    tags = [x for x in (s.get("effect") or "").split(";") if x]
    phase = [_NOTE_TYPE_PHASE.get(typ, "战斗中（自带主战法）")]
    m = re.search(r"(\d+)\s*回合准备", desc)
    if m:
        phase.append("需%d回合准备" % int(m.group(1)))
    m = re.search(r"战斗开始后前(\d+)回合", desc)
    if m:
        phase.append("仅战斗开始后前%d回合" % int(m.group(1)))
    else:
        m = re.search(r"前(\d+)回合(?:内)?[，,]", desc)
        if m:
            phase.append("仅前%d回合" % int(m.group(1)))
    m = re.search(r"第(\d+)回合起", desc)
    if m:
        phase.append("第%d回合起" % int(m.group(1)))
    if re.search(r"每回合(?:都会|开始时|对|使|额外|叠加)", desc):
        phase.append("每回合重复触发")
    if typ == "被动":
        trig = []
        if re.search(r"受到[^，。；]{0,12}(?:普通攻击|攻击|伤害)[^，。；]{0,8}(?:后|时)", desc):
            trig.append("受击/受伤时触发")
        if re.search(r"(?:普通攻击后|攻击后|进行普通攻击后)", desc):
            trig.append("普攻后触发")
        if "阵亡" in desc:
            trig.append("阵亡时触发")
        if "回合开始" in desc:
            trig.append("回合开始时触发")
        phase.extend(trig)
        phase = list(dict.fromkeys(phase))
    if prob and prob != "--" and "%" in prob and typ in ("主动", "追击", "指挥"):
        phase.append("发动率%s" % prob)

    parts, matched = [], set()
    parts.extend(_note_attr_impact(tags))
    parts.extend(_note_dmg_mod_impact(tags))
    for keys, label in _NOTE_TAG_MAP:
        if any(k in tags for k in keys):
            parts.append(label)
            matched.update(keys)
    for w in _NOTE_CTRL:
        rel = [t for t in tags if t.startswith(w)]
        if rel:
            if any("(自身)" in t or "（自身）" in t for t in rel):
                parts.append("自身陷入%s状态" % w)
            else:
                parts.append("使目标陷入%s状态" % w)
    rest = [t for t in tags if t not in matched
            and not any(t.startswith(a + "属性") for a in _NOTE_ATTRS)
            and not (t.startswith("造成的") or t.startswith("受到的"))
            and not any(t.startswith(w) for w in _NOTE_CTRL)]
    if rest:
        parts.append("、".join(rest))
    nums = []
    num_pat = r"([\d.]+%(?:\s*[-~～]\s*[\d.]+%?)?)"
    for m in re.finditer(r"伤害率\s*" + num_pat, desc):
        nums.append("伤害率" + m.group(1))
    for m in re.finditer(r"恢复率\s*" + num_pat, desc):
        nums.append("恢复率" + m.group(1))
    for m in re.finditer(r"(攻击|防御|谋略|速度|攻城)属性(提高|降低)([\d.]+%?)", desc):
        nums.append("%s%s%s" % (m.group(1), m.group(2), m.group(3)))
    for m in re.finditer(r"造成的?(?:攻击|策略|普通攻击|主动战法|追击战法)?伤害(提高|降低)([\d.]+%)", desc):
        nums.append("造成伤害%s%s" % (m.group(1), m.group(2)))
    for m in re.finditer(r"受到的?(?:攻击|策略|普通攻击|所有)?伤害(提高|降低)([\d.]+%)", desc):
        nums.append("受到伤害%s%s" % (m.group(1), m.group(2)))
    m = re.search(r"攻击距离\s*([+-]\s*\d+)", desc)
    if m:
        nums.append("攻击距离" + m.group(1).replace(" ", ""))
    m = re.search(r"持续\s*(\d+)\s*回合", desc)
    if m:
        nums.append("持续%d回合" % int(m.group(1)))
    tgt = (s.get("targetType") or "").strip()
    impact = "；".join(dict.fromkeys(parts)) or "产生战斗效果"
    if nums:
        impact += "（" + "、".join(dict.fromkeys(nums)) + "）"
    phase_text = "；".join(dict.fromkeys(phase))
    impact_text = ("目标：" + tgt + " · " if tgt else "") + impact
    if not desc and not tags:
        impact_text = "官方配置未提供战法详情，暂无法判定具体影响"
    res = {"phase": phase_text, "impact": impact_text,
           "note": "【生效阶段】" + phase_text + "\n【影响】" + impact_text}
    _NOTE_CACHE[sid] = res
    return res


SKILL_ICON_BY_TYPE = {
    "指挥": "images/skill_icon_command.png",
    "主动": "images/skill_icon_active.png",
    "被动": "images/skill_icon_passive.png",
    "追击": "images/skill_icon_chase.png",
}


class Store(object):
    """官方数据仓库（本地缓存）"""

    def __init__(self):
        excluded = db_sqlite.placeholder_hero_ids()
        self.excludedHeroIds = excluded
        self.heroes = [h for h, _ in db_sqlite.catalog_heroes() if h["id"] not in excluded]
        raw_skills = [s for s, _ in db_sqlite.catalog_skills()]
        # 战法库口径由 db_sqlite.skill_library 唯一决定：S/A/B 可学/可拆 + 全部 5★关联战法
        self.skills = [s for s, _ in db_sqlite.catalog_skills(in_library_only=True)]
        dedup = {s["name"]: s for s in self.skills}

        self.treasures = db_sqlite.catalog_treasures()

        self.raw_skill_map = {s["id"]: s for s in raw_skills}
        self.skill_name_map = dedup
        self.hero_map = {h["id"]: h for h in self.heroes}
        self.skill_map = {s["id"]: s for s in self.skills}
        self.treasure_map = {t["id"]: t for t in self.treasures}

        # 武将自带主战法（仅图鉴展示，不可配置到阵容战法槽）
        hero_skill_owners = {}
        for h in self.heroes:
            sid = h.get("methodId")
            if sid:
                try:
                    hero_skill_owners.setdefault(int(sid), []).append(h["name"])
                except (TypeError, ValueError):
                    pass
        self.hero_skill_owners = hero_skill_owners

        # 效果总览：稀世宝物全部词条，按「词条名+效果」去重
        pairs = []
        seen = set()
        for t in self.treasures:
            for n, d in _split_pair(t.get("skillName"), t.get("skillDesc")):
                key = (n, d)
                if key in seen:
                    continue
                seen.add(key)
                pairs.append({"name": n, "desc": d, "cls": classify_effect(d),
                              "treasures": [], "posSet": set(), "pos": 0})
        for t in self.treasures:
            for idx, (n, d) in enumerate(_split_pair(t.get("skillName"), t.get("skillDesc")), 1):
                for p in pairs:
                    if p["name"] == n and p["desc"] == d:
                        if t["name"] not in p["treasures"]:
                            p["treasures"].append(t["name"])
                        p["posSet"].add(idx)
                        if not p["pos"]:
                            p["pos"] = idx
        self.effects = pairs
        self.effect_classes = {}
        for p in pairs:
            self.effect_classes.setdefault(p["cls"], []).append(p)

    # ---------- 对外视图 ----------
    def hero_skill_view(self, sid, fallback_name="", fallback_desc=""):
        s = self.raw_skill_map.get(int(sid)) if sid else None
        if s is None:
            s = {"id": sid, "name": fallback_name or "", "desc": fallback_desc or ""}
        note = skill_battle_note(s)
        return {
            "id": s.get("id"), "name": s.get("name") or fallback_name or "",
            "type": s.get("type") or "", "quality": s.get("zfQuality") or "",
            "probability": (s.get("probability") or "").strip() or "--",
            "distance": s.get("distance"), "targetType": (s.get("targetType") or "").strip(),
            "descLevel10": s.get("desc") or fallback_desc or "",
            "inSkillLib": int(s.get("id") or 0) in self.skill_map,
            "isBaijia": bool(s.get("isBaijia")), "ownerHeroId": s.get("ownerHeroId"),
            "phase": note["phase"], "impact": note["impact"], "note": note["note"],
        }

    def hero_view(self, h):
        base = (h.get("type") or "").strip()
        avail = parse_available_troops(h.get("type_availible"))
        options = []
        for t in [base] + avail:
            if t and t not in options:
                options.append(t)
        return {
            "id": h["id"], "name": h["name"], "camp": h.get("country"),
            "sex": h.get("sex") or "男",
            "troop": base, "troopBranch": troop_branch(base),
            "troopAvailable": h.get("type_availible"),
            "troopAvailableList": avail,
            "troopOptions": [{"name": t, "branch": troop_branch(t),
                              "advanced": t != base} for t in options],
            "position": h.get("positionAdvise") or "",
            "cost": float(h.get("cost") or 0),
            "distance": h.get("distance"),
            "atk": float(h.get("attack") or 0), "def": float(h.get("def") or 0),
            "int": float(h.get("ruse") or 0), "spd": float(h.get("speed") or 0),
            "siege": float(h.get("siege") or 0),
            "atkGrow": float(h.get("attGrow") or 0), "defGrow": float(h.get("defGrow") or 0),
            "intGrow": float(h.get("ruseGrow") or 0), "spdGrow": float(h.get("speedGrow") or 0),
            "siegeGrow": float(h.get("siegeGrow") or 0),
            "mainSkill": h.get("methodName"), "policyName": h.get("policyName"),
            "policyDesc": h.get("policyDesc") or "",
            "mainSkillInfo": self.hero_skill_view(h.get("methodId"), h.get("methodName") or "", h.get("methodDesc") or ""),
            "dismantleSkills": [self.hero_skill_view(h.get("methodId%d" % i),
                                                     h.get("methodName%d" % i) or "",
                                                     h.get("methodDesc%d" % i) or "")
                                for i in (1, 2) if h.get("methodId%d" % i)],
            "groupName": h.get("groupName"),
            "star": {"4-SR": 5, "3-R": 4, "2-UC": 3}.get(h.get("quality"), 5),
            "isBaijia": bool(h.get("isBaijiaHero")) or str(h.get("seasonTag") or "") == "BAIJIA",
            "img": "images/card_tall_%s.jpg" % h["id"],
            "imgSmall": "images/card_medium_%s.jpg" % h["id"],
        }

    def skill_view(self, s):
        l1 = s.get("desc(level1)") or ""
        l10 = s.get("desc") or ""
        r1 = parse_damage_rate(l1)
        r10 = parse_damage_rate(l10)
        prob = (s.get("probability") or "").strip()
        rates = re.findall(r"([\d.]+)\s*%", prob)
        # 「25%-35%」表示战法 1~10 级区间，系统默认满级（10 级）取上限
        rate = float(max(rates)) / 100.0 if rates else (1.0 if s.get("type") in ("被动", "指挥") else 0.35)
        tgt_text = s.get("targetType") or ""
        tinfo = target_rules.parse(tgt_text)
        tnum = tinfo["targetCount"]
        dismantle = [s.get("disassembleHero%d" % i) for i in (1, 2, 3) if s.get("disassembleHero%d" % i)]
        is_hero = s["id"] in self.hero_skill_owners or s.get("skillCategory") == "HERO_METHOD"
        is_baijia = bool(s.get("isBaijia"))
        equippable = is_baijia or ((not is_hero) and (bool(dismantle) or s.get("skillCategory") in ("DIANJI", "DIANCANG")))
        return {
            "id": s["id"], "name": s["name"], "type": s.get("type"),
            "quality": s.get("zfQuality"), "category": s.get("skillCategory"),
            "kind": "dismantle" if equippable else "hero", "equippable": equippable,
            "icon": SKILL_ICON_BY_TYPE.get(s.get("type"), "images/skill_icon_active.png"),
            "probability": prob or "100%", "rate": rate,
            "targetType": tgt_text, "targetCount": tnum,
            "distance": s.get("distance"), "soldierType": s.get("soldierType"),
            "descLevel1": l1, "descLevel10": l10,
            "damageRate1": r1, "damageRate10": r10,
            "hasDamage": r10 > 0,
            "damageKind": "策略" if "策略" in l10 else "物理",
            "dismantle": dismantle,
            "tags": [x for x in (s.get("effect") or "").split(";") if x],
            "isBaijia": is_baijia,
            "ownerHeroId": s.get("ownerHeroId"),
            "allowedSlots": ([1, 2] if is_baijia else None),
            "dataQuality": s.get("dataQuality") or ("preset" if is_baijia else None),
            "preset": (s.get("preset") if is_baijia else None),
            **skill_battle_note(s),
        }

    def hero_skill_views(self):
        """武将自带主战法图鉴：仅展示，不可配置到阵容战法槽。"""
        fallback = {}
        for h in self.heroes:
            sid = h.get("methodId")
            if sid:
                try:
                    fallback.setdefault(int(sid), (h.get("methodName") or "", h.get("methodDesc") or ""))
                except (TypeError, ValueError):
                    pass
        out = []
        for sid, owners in sorted(self.hero_skill_owners.items()):
            s = self.raw_skill_map.get(sid) or {}
            fb_name, fb_desc = fallback.get(sid, ("", ""))
            name = s.get("name") or fb_name
            if not name:
                continue
            l1 = s.get("desc(level1)") or ""
            l10 = s.get("desc") or fb_desc
            typ = s.get("type") or ""
            out.append({
                "id": sid, "name": name, "type": typ,
                "quality": s.get("zfQuality") or "", "category": "HERO_METHOD",
                "kind": "hero", "equippable": False,
                "icon": SKILL_ICON_BY_TYPE.get(typ, "images/skill_icon_active.png"),
                "probability": (s.get("probability") or "").strip() or "--",
                "distance": s.get("distance"),
                "targetType": (s.get("targetType") or "").strip(),
                "soldierType": s.get("soldierType"),
                "descLevel1": l1, "descLevel10": l10,
                "damageRate1": parse_damage_rate(l1), "damageRate10": parse_damage_rate(l10),
                "heroes": owners, "dismantle": [],
                "tags": [x for x in (s.get("effect") or "").split(";") if x],
                "isBaijia": bool(s.get("isBaijia")), "ownerHeroId": s.get("ownerHeroId"),
                **skill_battle_note(s),
            })
        return out

    def treasure_view(self, t, cfg=None):
        TR = treasure_rules()
        max_lv = int(TR.get("enhanceMax", ENHANCE_TOTAL))
        first_min = int(TR.get("firstWordMinEnhance", 5))
        second_max = int(TR.get("secondWordMaxEnhance", ENHANCE_LIMITS[1]))
        third_lv = int(TR.get("thirdWordUnlockLevel", max_lv))
        forge_lv = int(TR.get("forgeUnlockLevel", max_lv))
        pairs = _split_pair(t.get("skillName"), t.get("skillDesc"))
        forge_options = load_forge_groups().get(int(t.get("featureGroup") or 0), [])
        if cfg is None:
            cfg = next((x for x in treasure_instances() if int(x.get("id") or 0) == int(t["id"])), {})
        cfg = cfg if isinstance(cfg, dict) else {"forge": str(cfg)}
        uid = str(cfg.get("uid") or "")
        seq = uid.rsplit("-", 1)[-1] if "-" in uid else ""
        alias = str(cfg.get("alias") or "").strip()
        raw_enh = cfg.get("enhance") or [0, 0]
        if not isinstance(raw_enh, (list, tuple)) or len(raw_enh) != 2:
            raw_enh = [0, 0]
        try:
            enhance = [max(0, min(max_lv if i == 0 else second_max, int(raw_enh[i] or 0)))
                       for i in range(2)]
        except (TypeError, ValueError):
            enhance = [0, 0]
        total = min(max_lv, sum(enhance))
        enhance[1] = min(enhance[1], max_lv - enhance[0])
        if enhance[0] < min(total, first_min):
            enhance[0] = min(total, first_min)
            enhance[1] = total - enhance[0]
        total = sum(enhance)
        third_active = total >= third_lv
        forge_active = total >= forge_lv
        base = []
        for i, (n, d) in enumerate(pairs[:3]):
            times = enhance[i] if i < 2 else 0
            active = (i < 2) or third_active
            base.append({"name": n, "desc": d, "finalDesc": enhanced_base_desc(d, times),
                         "enhance": times, "maxEnhance": (max_lv if i == 0 else second_max) if i < 2 else 0,
                         "active": active})
        forge_name = cfg.get("forge") or ""
        opt = next((x for x in forge_options if x["name"] == forge_name), None)
        forge = None
        if opt:
            try:
                val = float(cfg.get("forgeValue"))
                val = max(opt["low"], min(opt["high"], val))
            except (TypeError, ValueError):
                val = opt["high"]
            forge = {"name": opt["name"], "desc": forge_desc_at(opt, val),
                     "rangeDesc": opt["desc"], "value": val,
                     "low": opt["low"], "high": opt["high"], "unit": opt["unit"],
                     "hasRange": opt["hasRange"], "active": forge_active}
        descs = [w["finalDesc"] for w in base if w["active"]] + ([forge["desc"]] if forge and forge_active else [])
        attr_bonus, attr_rate, extra_attr = {}, {}, []
        for d in descs:
            # 条件额外加成单独摘出（如泰阿·明镜），由 treasure_attr_for_hero 按武将条件结算
            d_clean = COND_ATTR_RE.sub("", d)
            f, r = parse_attr_bonus_parts(d_clean)
            for k, v in f.items():
                attr_bonus[k] = attr_bonus.get(k, 0.0) + v
            for k, v in r.items():
                attr_rate[k] = attr_rate.get(k, 0.0) + v
        # 官网口径校准（统一出处 catalog/rules.json → treasureRules.specialAttrs）
        for sp in TR.get("specialAttrs") or []:
            if int(sp.get("treasureId") or 0) != int(t["id"]):
                continue
            times = enhance[int(sp.get("wordIndex") or 1)]
            factor = 1 + times
            for k, v in (sp.get("baseFixed") or {}).items():
                attr_bonus[k] = attr_bonus.get(k, 0.0) + float(v) * factor
            for k, v in (sp.get("baseRate") or {}).items():
                attr_rate[k] = attr_rate.get(k, 0.0) + float(v) * factor
            if sp.get("cond") == "heroCostLt":
                extra_attr.append({"cond": "heroCostLt", "value": float(sp.get("value") or 3),
                                   "fixed": {k: float(v) * factor for k, v in (sp.get("extraFixed") or {}).items()},
                                   "rate": {k: float(v) * factor for k, v in (sp.get("extraRate") or {}).items()}})
        m_lv = re.search(r"(\d+)", t.get("condition") or "")
        return {
            "uid": uid, "id": t["id"], "tid": t["id"],
            "img": "images/treasure_%s.jpg" % t["id"],
            "alias": alias, "name": alias or t["name"],
            "label": ("%s #%s" % (alias or t["name"], seq)) if seq else (alias or t["name"]),
            "type": t.get("type"), "quality": t.get("quality"),
            "featureGroup": int(t.get("featureGroup") or t.get("feature_group") or 0),
            "condition": t.get("condition"),
            "conditionLevel": int(m_lv.group(1)) if m_lv else int(TR.get("grantLevel", 20)),
            "desc": t.get("desc"),
            "policy": t.get("policyDesc"),
            "words": [{"name": n, "desc": d, "cls": classify_effect(d)} for n, d in pairs],
            "base": base, "enhance": enhance, "enhanceTotal": total,
            "level": total, "thirdActive": third_active, "forgeActive": forge_active,
            "forgeOptions": [{"name": x["name"], "desc": x["desc"], "low": x["low"],
                              "high": x["high"], "unit": x["unit"], "hasRange": x["hasRange"],
                              "template": x["template"]}
                             for x in forge_options],
            "forge": forge,
            "configured": bool(forge) or total > 0,
            "attrBonus": attr_bonus,
            "attrRate": attr_rate,
            "extraAttr": extra_attr,
        }

    def effect_summary(self):
        by_cls = []
        for cls in EFFECT_CLASSES:
            items = sorted(self.effect_classes.get(cls, []), key=lambda x: x["name"])
            if not items:
                continue
            by_cls.append({
                "cls": cls, "count": len(items),
                "items": [{"name": i["name"], "desc": i["desc"],
                           "treasures": i["treasures"]} for i in items],
            })
        by_pos = {}
        for p in self.effects:
            for idx in p.get("posSet") or []:
                by_pos[idx] = by_pos.get(idx, 0) + 1
        return {
            "total": len(self.effects),
            "byPosition": [{"pos": k, "count": v} for k, v in sorted(by_pos.items())],
            "byClass": by_cls,
        }


_STORE = None


def store():
    global _STORE
    if _STORE is None:
        _STORE = Store()
    return _STORE

