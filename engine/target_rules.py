# -*- coding: utf-8 -*-
"""目标类型口径唯一解析入口。

规则本体见 catalog/rules.json.targetRules（用户确认口径）：
- 我军单体/群体/全体包含施放者自身；友军单体/群体/全体不包含施放者自身；
- 敌我群体从敌我双方选若干目标；敌我全体作用于战场所有武将；
- 敌友单体只有一个目标，可能是敌人也可能是友军；
- 敌军全体为敌方全队 3 人；显式「有效距离内N个目标」优先于群体默认 2 人。

engine.skill_view / battle.parse_effects / effects._target 共用本模块，
避免展示口径、投影口径与 EffectSpec 目标枚举各自推导。
"""
import json
import os
import re


_DIST_ZH = re.compile(r"（有效距离内[^）]*）")
_EXPLICIT = re.compile(r"有效距离内(\d+)(?:\s*[-~－—]\s*(\d+))?\s*(?:个)?目标")
_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "catalog", "rules.json")


def table():
    """优先取 SQLite + 热补丁后的规则，冷启动建库前回退同一规则文件。"""
    try:
        with open(_FILE, encoding="utf-8") as f:
            return json.load(f).get("targetRules") or {}
    except Exception:
        return {}


def normalize(target_type):
    return _DIST_ZH.sub("", (target_type or "").strip()).strip()


def explicit_count(target_type):
    """解析「有效距离内N个目标」或「有效距离内N-M个目标」，区间取上限。"""
    m = _EXPLICIT.search(target_type or "")
    return int(m.group(2) or m.group(1)) if m else None


def parse(target_type, fallback_count=1):
    """返回 {category, scope, targetCount, includeSelf, effectTarget, explicitCount}。"""
    key = normalize(target_type)
    cats = table().get("categories") or {}
    cat = cats.get(key)
    matched = key
    if cat is None:
        for k, v in cats.items():
            if key.startswith(k):
                cat, matched = v, k
                break
    if cat is None:
        return {
            "category": key, "scope": "enemy" if "敌军" in (target_type or "") else "self",
            "targetCount": int(fallback_count or 1), "includeSelf": False,
            "effectTarget": "enemy" if "敌军" in (target_type or "") else "self",
            "explicitCount": None,
        }
    ec = explicit_count(target_type)
    c = cat.get("count")
    if isinstance(c, str) and c.startswith("explicitOr"):
        cnt = ec if ec is not None else int(c.split("Or", 1)[1])
    else:
        cnt = int(c)
    return {
        "category": matched,
        "scope": cat["scope"],
        "targetCount": cnt,
        "includeSelf": bool(cat.get("includeSelf")),
        "effectTarget": cat["effectTarget"],
        "explicitCount": ec,
    }


def effect_target(eff, target_type):
    """由 targetType 直接给出 EffectSpec target 枚举；targetType 缺失时按 scope 兜底。"""
    if target_type:
        return parse(target_type)["effectTarget"]
    scope = eff.get("scope") or "self"
    prefix = table().get("scopeEffectTargetPrefix", {}).get(scope, "ally")
    n = int(eff.get("targetCount") or 1)
    if scope == "self":
        return "self"
    if scope == "attackTarget":
        return "attackTarget"
    if scope == "any":
        return "anySingle"
    if scope == "mixedAll":
        return "mixedAll"
    if scope == "mixed":
        return "mixedGroup"
    if n >= 3:
        return prefix + "All"
    if n >= 2:
        return prefix + "Group"
    return prefix + "Single"
