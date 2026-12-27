# -*- coding: utf-8 -*-
"""P0：只读官方目录（Catalog）加载与结构校验。

目录实体由 build_catalog.py 从官方缓存与现有硬编码导出，作为全系统重构的
单一事实来源。本模块不参与战斗结算，也不改动现有 engine/battle 行为。
"""
import hashlib
import json
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CAT_DIR = os.path.join(BASE_DIR, "catalog")
DATA_DIR = os.path.join(BASE_DIR, "data")
SCHEMA_VERSION = "1.0.0"

_ENTITIES = ("heroes", "skills", "troops", "traits", "treasures", "rules", "schema", "manifest")
_CACHE = {"mtime": None, "data": None}


def _read(name):
    with open(os.path.join(CAT_DIR, name + ".json"), encoding="utf-8") as f:
        return json.load(f)


def _dir_mtime():
    return max(os.path.getmtime(os.path.join(CAT_DIR, n + ".json")) for n in _ENTITIES)


def _sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:16]


class Catalog(object):
    """不可变只读目录：按主键索引，启动加载一次，文件变更自动重载。"""

    def __init__(self):
        mt = _dir_mtime()
        if _CACHE["mtime"] == mt and _CACHE["data"] is not None:
            self.__dict__.update(_CACHE["data"])
            self.issues = _CACHE["issues"]
            return
        raw = {n: _read(n) for n in _ENTITIES}
        self.schema = raw["schema"]
        self.manifest = raw["manifest"]
        if self.schema.get("schemaVersion") != SCHEMA_VERSION:
            raise ValueError("Catalog schemaVersion 不匹配: %s" % self.schema.get("schemaVersion"))
        self.heroes = raw["heroes"]
        self.skills = raw["skills"]
        self.troops = raw["troops"]
        self.traits = raw["traits"]
        self.treasures = raw["treasures"]
        self.rules = raw["rules"]
        self.hero_map = {x["id"]: x for x in self.heroes}
        self.skill_map = {x["id"]: x for x in self.skills}
        self.troop_map = {x["name"]: x for x in self.troops}
        self.treasure_map = {x["id"]: x for x in self.treasures}
        self.idx = {}
        for k, v in self.__dict__.items():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                self.idx[k] = v
        self.issues = validate(self)
        _CACHE["mtime"] = mt
        _CACHE["issues"] = self.issues
        _CACHE["data"] = {k: v for k, v in self.__dict__.items() if k != "issues"}


def validate(cat):
    """校验目录实体与结构定义的一致性，返回问题列表（空表示通过）。"""
    issues = []
    schema = cat.schema
    ops = set(schema["effectSpec"]["ops"])
    triggers = set(schema["effectSpec"]["triggers"])
    targets = set(schema["effectSpec"]["targets"])
    cond_keys = set(schema["effectSpec"]["condKeys"])

    def check_dup(name, items, key):
        seen = set()
        for x in items:
            k = x.get(key)
            if k in seen:
                issues.append("%s 主键重复: %s" % (name, k))
            seen.add(k)

    check_dup("HeroDef", cat.heroes, "id")
    check_dup("SkillDef", cat.skills, "id")
    check_dup("TroopDef", cat.troops, "name")
    check_dup("TreasureDef", cat.treasures, "id")

    # 外键：武将自带主战法与可拆战法必须命中 SkillDef
    for h in cat.heroes:
        mid = h.get("mainSkillId")
        if mid and int(mid) not in cat.skill_map:
            issues.append("HeroDef %s 主战法外键断裂: %s" % (h["name"], mid))
        for sid in (h.get("dismantleSkillIds") or []):
            if sid and int(sid) not in cat.skill_map:
                issues.append("HeroDef %s 可拆战法外键断裂: %s" % (h["name"], sid))

    for s in cat.skills:
        for k in ("phase", "impact", "note"):
            if not s.get(k):
                issues.append("SkillDef %s 缺少 %s" % (s["name"], k))
        for eff in (s.get("baselineEffects") or {}).get("ctrl", []):
            if len(eff) != 3:
                issues.append("SkillDef %s ctrl 结构异常" % s["name"])
    for br, lst in cat.traits["common"].items():
        if len(lst) != 5:
            issues.append("TraitDef 兵系 %s 通用特性不是 5 项" % br)
        for t in lst:
            for k in (t.get("effect") or {}):
                if k not in ("dmg_in", "dmg_out", "attr", "cond", "extra_effect",
                             "priority_rounds", "attr_by_pos", "attr_per_nonactive",
                             "dist_decay", "first_normal_split", "name"):
                    issues.append("TraitDef %s 未建模字段 %s" % (t["name"], k))
            cond = (t.get("effect") or {}).get("cond") or {}
            for k in cond:
                if k not in cond_keys:
                    issues.append("TraitDef %s cond 含未知键 %s" % (t["name"], k))
    combos = sum(t["comboCount"] for t in cat.troops)
    if combos != 210:
        issues.append("TroopDef 搭配总数应为 210，实际 %d" % combos)
    if len(cat.troops) != 24:
        issues.append("TroopDef 应有 24 个兵种，实际 %d" % len(cat.troops))
    if cat.rules.get("cityAttrBonus") != 20:
        issues.append("RuleDef 城池加成应为 +20")
    # 校验原始官方缓存未被改动（保证目录基线仍与官方数据一致）
    if cat.manifest.get("schemaVersion") == SCHEMA_VERSION:
        for name, digest in cat.manifest.get("sourceHashes", {}).items():
            p = os.path.join(DATA_DIR, name)
            if os.path.exists(p) and _sha(p) != digest:
                issues.append("源数据已变更: %s（需重新运行 build_catalog.py）" % name)
    return issues


def catalog():
    return Catalog()


if __name__ == "__main__":
    c = catalog()
    print("Catalog schema", SCHEMA_VERSION, "issues", len(c.issues))
    print("heroes", len(c.heroes), "skills", len(c.skills), "troops", len(c.troops),
          "treasures", len(c.treasures), "combos", sum(t["comboCount"] for t in c.troops))
    print("effect ops", len(c.schema["effectSpec"]["ops"]))
    for x in c.issues[:20]:
        print(" ISSUE:", x)
