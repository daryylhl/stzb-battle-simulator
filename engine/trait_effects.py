# -*- coding: utf-8 -*-
"""兵种特性 EffectSpec 结构化（沿用战法 / 宝物标准）。

目录事实源：
- 15 条通用特性（步 / 骑 / 弓 各 5 项，5 选 2 = 每兵种 10 种搭配）
- 34 条专属词条（21 个高级兵种，弓骑兵按 2026-03-25 官网公告拆为【善弓】【骑射】）

EffectSpec 行写入 catalog_trait_effect，与 catalog_effect / catalog_treasure_effect 同结构、
同 21 种 op 词表；source_type = CommonTrait | ExclusiveTrait，
source_id = 通用特性名 / '兵种名:词条名'。
全部行 provenance='manual'（官网公告 + 用户人工确认口径），重导不覆盖。

compile_all() 由 SQLite 行编译为 engine / battle 运行期结构，消除 engine.py 中
COMMON_TRAITS / EXCLUSIVE_TRAITS / EXCLUSIVE_EFFECTS 三张硬编码表。
"""
import copy

MAX_ROUND = 8

# 官网数值 + 用户 2026-12-24 人工确认口径：
# - 轻骑冲阵 前4次 +18%（维持）
# - 禁卫护主 追击 -20% 无条件（维持）
# - 解烦兵禁疗 20%/2回合、西凉穿甲 10%、木牛粮援 60%（社区口径全部维持）
# - 弓骑兵拆【善弓】【骑射】两条；白衣死士克弓对弓系克制幅度 30%

COMMON_SPECS = [
    # ---------- 步兵系 5 项 ----------
    ("步", "守备", "受到的所有伤害降低6%，作为防守方时额外降低10%", [
        ("InDmgMod", {}, {"value": 6.0, "isRate": True,
                          "runtime": {"dmg_in": 0.06}}),
        ("InDmgMod", {"defender": True}, {"value": 10.0, "isRate": True,
                                          "runtime": {"dmg_in": 0.10, "cond": {"defender": True}}}),
    ]),
    ("步", "利刃", "每学习一个非主动类战法，攻击属性提高22", [
        ("AttrMod", {}, {"value": 22.0, "attr": "atk", "perNonActive": True,
                         "runtime": {"attr_per_nonactive": {"atk": 22.0}}}),
    ]),
    ("步", "列阵", "造成的主动战法伤害提高10%", [
        ("OutDmgMod", {"sources": ["主动"]}, {"value": 10.0, "isRate": True,
                                              "runtime": {"dmg_out": 0.10, "cond": {"sources": ["主动"]}}}),
    ]),
    ("步", "文韬", "第3回合起，每回合首次造成的策略伤害提升15%", [
        ("OutDmgMod", {"rounds": [3, MAX_ROUND], "kinds": ["策略"], "firstPerRound": True},
         {"value": 15.0, "isRate": True,
          "runtime": {"dmg_out": 0.15, "cond": {"rounds": [3, MAX_ROUND], "kinds": ["策略"],
                                                 "firstPerRound": True}}}),
    ]),
    ("步", "勇毅", "受到弓兵和步兵的策略伤害降低15%", [
        ("InDmgMod", {"vsBranch": ["弓", "步"], "kinds": ["策略"]},
         {"value": 15.0, "isRate": True,
          "runtime": {"dmg_in": 0.15, "cond": {"vsBranch": ["弓", "步"], "kinds": ["策略"]}}}),
    ]),
    # ---------- 骑兵系 5 项 ----------
    ("骑", "出奇", "第1回合受到所有伤害降低60%", [
        ("InDmgMod", {"rounds": [1, 1]}, {"value": 60.0, "isRate": True,
                                          "runtime": {"dmg_in": 0.60, "cond": {"rounds": [1, 1]}}}),
    ]),
    ("骑", "疾行", "前3回合优先行动", [
        ("State", {}, {"state": "先手", "duration": 3,
                       "runtime": {"priority_rounds": 3}}),
    ]),
    ("骑", "难测", "受到普通攻击和追击战法伤害降低25%", [
        ("InDmgMod", {"sources": ["普攻", "追击"]},
         {"value": 25.0, "isRate": True,
          "runtime": {"dmg_in": 0.25, "cond": {"sources": ["普攻", "追击"]}}}),
    ]),
    ("骑", "挫锐", "对兵力最高敌军造成的所有伤害提高18%", [
        ("OutDmgMod", {"maxHp": True}, {"value": 18.0, "isRate": True,
                                        "runtime": {"dmg_out": 0.18, "cond": {"maxHp": True}}}),
    ]),
    ("骑", "扰后", "对敌方中军及大营造成的所有伤害提升10%", [
        ("OutDmgMod", {"vsPos": ["中军", "大营"]},
         {"value": 10.0, "isRate": True,
          "runtime": {"dmg_out": 0.10, "cond": {"vsPos": ["中军", "大营"]}}}),
    ]),
    # ---------- 弓兵系 5 项 ----------
    ("弓", "地利", "前锋防御+24；中军防御、谋略+10；大营攻击、谋略、防御+6", [
        ("AttrMod", {}, {"value": 24.0, "attr": "def",
                         "runtime": {"attr_by_pos": {
                             "前锋": {"def": 24.0},
                             "中军": {"def": 10.0, "int": 10.0},
                             "大营": {"atk": 6.0, "def": 6.0, "int": 6.0}}}}),
    ]),
    ("弓", "迂回", "受到的所有伤害降低8%", [
        ("InDmgMod", {}, {"value": 8.0, "isRate": True, "runtime": {"dmg_in": 0.08}}),
    ]),
    ("弓", "齐射", "正式回合后，前3回合造成的所有伤害提高15%", [
        ("OutDmgMod", {"rounds": [1, 3]}, {"value": 15.0, "isRate": True,
                                           "runtime": {"dmg_out": 0.15, "cond": {"rounds": [1, 3]}}}),
    ]),
    ("弓", "直射", "正式回合后，造成的所有伤害提高10%，与目标距离每提高1则降低2%", [
        ("OutDmgMod", {"rounds": [1, MAX_ROUND]},
         {"value": 10.0, "isRate": True, "distDecay": 0.02,
          "runtime": {"dmg_out": 0.10, "dist_decay": 0.02, "cond": {"rounds": [1, MAX_ROUND]}}}),
    ]),
    ("弓", "散射", "首次普通攻击时同时对附近敌军造成伤害（伤害率40%）", [
        ("Split", {"sources": ["普攻"], "firstNormal": True},
         {"value": 40.0, "isRate": True, "runtime": {"first_normal_split": 0.40}}),
    ]),
]

# (兵种, 词条名, 官网描述, [(op, cond, params), ...])
EXCLUSIVE_SPECS = [
    # ---------- 步兵系 ----------
    ("重步兵", "披甲", "受到的主动战法伤害降低12%", [
        ("InDmgMod", {"sources": ["主动"]},
         {"value": 12.0, "isRate": True, "runtime": {"dmg_in": 0.12, "cond": {"sources": ["主动"]}}}),
    ]),
    ("重步兵", "负重", "战斗中速度属性降低15", [
        ("AttrMod", {}, {"value": -15.0, "attr": "spd", "runtime": {"attr": {"spd": -15.0}}}),
    ]),
    ("长枪兵", "长柄", "造成所有伤害提高8%", [
        ("OutDmgMod", {}, {"value": 8.0, "isRate": True, "runtime": {"dmg_out": 0.08}}),
    ]),
    ("长枪兵", "弃盾", "克制骑兵系，且被弓兵系克制", [
        ("Ignore", {}, {"counterNote": "rules.counterSpecial",
                        "runtime": {"counterNote": "rules.counterSpecial"}}),
    ]),
    ("禁卫", "铁意", "受到所有伤害降低6%", [
        ("InDmgMod", {}, {"value": 6.0, "isRate": True, "runtime": {"dmg_in": 0.06}}),
    ]),
    ("禁卫", "护主", "受到追击战法伤害降低20%", [
        ("InDmgMod", {"sources": ["追击"]},
         {"value": 20.0, "isRate": True, "runtime": {"dmg_in": 0.20, "cond": {"sources": ["追击"]}}}),
    ]),
    ("蛮兵", "野战", "非建筑领地战斗伤害提高18%，建筑领地降低8%", [
        ("OutDmgMod", {"terrain": "nonBuilding"},
         {"value": 18.0, "isRate": True,
          "runtime": {"dmg_out": 0.18, "cond": {"terrain": "nonBuilding"}}}),
        ("OutDmgMod", {"terrain": "building"},
         {"value": -8.0, "isRate": True,
          "runtime": {"dmg_out": -0.08, "cond": {"terrain": "building"}}}),
    ]),
    ("藤甲兵", "藤甲", "除火攻外受到的所有伤害降低30%", [
        ("InDmgMod", {"notFire": True},
         {"value": 30.0, "isRate": True,
          "runtime": {"dmg_in": 0.30, "cond": {"notFire": True}}}),
    ]),
    ("藤甲兵", "惧火", "受到火攻时自身陷入暴走状态2回合", [
        ("State", {"sources": ["火攻", "燃烧"]},
         {"state": "暴走", "duration": 2, "runtime": {"fire_berserk_turns": 2}}),
    ]),
    ("白毦兵", "巧变", "正式回合后，自身兵力高于初始兵力50%时造成的攻击与策略伤害提升10%，低于初始兵力50%时受到的攻击与策略伤害降低10%", [
        ("OutDmgMod", {"hpAbove": 0.5, "kinds": ["物理", "策略"]},
         {"value": 10.0, "isRate": True,
          "runtime": {"hp_above_out": 0.10, "kinds": ["物理", "策略"]}}),
        ("InDmgMod", {"hpBelow": 0.5, "kinds": ["物理", "策略"]},
         {"value": 10.0, "isRate": True,
          "runtime": {"hp_below_in": 0.10, "kinds": ["物理", "策略"]}}),
    ]),
    ("白衣死士", "克弓", "克制弓兵系兵种，受到弓兵系兵种的所有伤害降低30%", [
        ("InDmgMod", {"vsBranch": ["弓"]},
         {"value": 30.0, "isRate": True,
          "runtime": {"dmg_in": 0.30, "cond": {"vsBranch": ["弓"]},
                      "counterSpecial": {"attBranch": "弓", "dfnTroop": "白衣死士", "reduce": 0.30}}}),
    ]),
    ("白衣死士", "奇袭", "前2回合优先行动，且受到的所有伤害降低15%", [
        ("State", {}, {"state": "先手", "duration": 2,
                       "runtime": {"priority_rounds": 2}}),
        ("InDmgMod", {"rounds": [1, 2]},
         {"value": 15.0, "isRate": True,
          "runtime": {"dmg_in": 0.15, "cond": {"rounds": [1, 2]}}}),
    ]),
    ("白衣死士", "蛰伏", "战斗开始后受到的首次伤害大幅降低（90%）", [
        ("InDmgMod", {"firstHit": True},
         {"value": 90.0, "isRate": True, "runtime": {"first_hit_reduce": 0.90}}),
    ]),
    # ---------- 骑兵系 ----------
    ("轻骑兵", "冲阵", "前4次造成的所有伤害提升18%", [
        ("OutDmgMod", {"firstHits": 4},
         {"value": 18.0, "isRate": True,
          "runtime": {"dmg_out": 0.18, "cond": {"firstHits": 4}}}),
    ]),
    ("轻骑兵", "轻装", "速度属性提升15", [
        ("AttrMod", {}, {"value": 15.0, "attr": "spd", "runtime": {"attr": {"spd": 15.0}}}),
    ]),
    ("重骑兵", "迎击", "前2回合受到普通攻击时能进行反击（伤害率75%）", [
        ("Counter", {"rounds": [1, 2], "sources": ["普攻"]},
         {"value": 75.0, "isRate": True,
          "runtime": {"counter_on_normal": 0.75, "cond": {"rounds": [1, 2]}}}),
    ]),
    ("重骑兵", "披甲", "自身受到的所有伤害降低10%", [
        ("InDmgMod", {}, {"value": 10.0, "isRate": True, "runtime": {"dmg_in": 0.10}}),
    ]),
    ("重骑兵", "缓行", "对步兵的克制增强，受弓兵克制增强", [
        ("Ignore", {}, {"counterNote": "rules.counterSpecial",
                        "runtime": {"counterNote": "rules.counterSpecial"}}),
    ]),
    ("弓骑兵", "善弓", "可学习弓兵战法", [
        ("SkillInstanceMod", {}, {"allowBowSkills": 1, "displayOnly": True,
                                  "runtime": {"allow_bow_skills": 1}}),
    ]),
    ("弓骑兵", "骑射", "自身所有战法距离+1", [
        ("SkillInstanceMod", {}, {"skillDistMod": 1,
                                  "runtime": {"skill_dist_mod": 1}}),
    ]),
    ("铁骑兵", "不屈", "混乱、暴走、怯战、犹豫状态下受到所有伤害降低25%", [
        ("InDmgMod", {"control": ["混乱", "暴走", "怯战", "犹豫"]},
         {"value": 25.0, "isRate": True, "runtime": {"ctrl_in": 0.25}}),
    ]),
    ("象兵", "野性", "不受指挥战法影响，受到所有伤害降低10%", [
        ("NoActive", {"sources": ["指挥"]}, {"runtime": {"immuneCommand": 1}}),
        ("InDmgMod", {}, {"value": 10.0, "isRate": True, "runtime": {"dmg_in": 0.10}}),
    ]),
    ("西凉铁骑", "穿甲", "自身攻击时无视敌方10%防御属性（比例为社区实测口径）", [
        ("Ignore", {}, {"ignoreDef": 10.0, "isRate": True,
                        "runtime": {"ignore_def_ratio": 0.10}}),
    ]),
    ("西凉铁骑", "重甲", "前3回合受到普通攻击与追击伤害降低20%", [
        ("InDmgMod", {"rounds": [1, 3], "sources": ["普攻", "追击"]},
         {"value": 20.0, "isRate": True,
          "runtime": {"dmg_in": 0.20, "cond": {"rounds": [1, 3], "sources": ["普攻", "追击"]}}}),
    ]),
    ("木牛流马", "木械", "受妖术、恐慌、动摇伤害降低30%，受火攻、燃烧伤害提高15%", [
        ("InDmgMod", {"sources": ["妖术", "恐慌", "动摇"]},
         {"value": 30.0, "isRate": True, "runtime": {"dot_state_in": 0.30}}),
        ("InDmgMod", {"sources": ["火攻", "燃烧"]},
         {"value": -15.0, "isRate": True, "runtime": {"fire_in": 0.15}}),
    ]),
    ("木牛流马", "粮援", "第2、4、6、8回合行动前恢复自身一定兵力（恢复率60%）", [
        ("Heal", {"evenRounds": True},
         {"value": 60.0, "isRate": True, "runtime": {"even_round_heal": 0.60}}),
    ]),
    # ---------- 弓兵系 ----------
    ("长弓兵", "先发", "前2回合优先行动", [
        ("State", {}, {"state": "先手", "duration": 2,
                       "runtime": {"priority_rounds": 2}}),
    ]),
    ("长弓兵", "远离", "攻击距离+1", [
        ("Ignore", {}, {"attackDistMod": 1,
                        "runtime": {"attack_dist_mod": 1}}),
    ]),
    ("弩兵", "弩弓", "造成的所有伤害提高8%，对骑兵克制增强，受步兵克制增强", [
        ("OutDmgMod", {}, {"value": 8.0, "isRate": True, "runtime": {"dmg_out": 0.08}}),
        ("Ignore", {}, {"counterNote": "rules.counterSpecial",
                        "runtime": {"counterNote": "rules.counterSpecial"}}),
    ]),
    ("死士", "短兵", "攻击距离-1，攻击、防御、谋略属性提升18", [
        ("AttrMod", {}, {"value": 18.0, "attrs": ["atk", "def", "int"],
                         "runtime": {"attr": {"atk": 18.0, "def": 18.0, "int": 18.0}}}),
        ("Ignore", {}, {"attackDistMod": -1,
                        "runtime": {"attack_dist_mod": -1}}),
    ]),
    ("解烦兵", "禁疗", "普通攻击后有20%概率使攻击目标无法恢复兵力，持续2回合（概率为社区实测口径）", [
        ("State", {"sources": ["普攻"]},
         {"state": "禁疗", "duration": 2, "prob": 20.0,
          "runtime": {"no_heal_on_normal": 0.20, "no_heal_turns": 2}}),
    ]),
    ("连弩兵", "连射", "每回合有30%几率可以进行两次普通攻击，首回合必定生效", [
        ("ExtraAction", {}, {"value": 30.0, "isRate": True, "firstRoundGuarantee": 1,
                             "runtime": {"double_normal_rate": 0.30, "first_round_guarantee": 1}}),
    ]),
    ("火矢兵", "火矢", "火攻、燃烧造成的伤害提升20%", [
        ("OutDmgMod", {"sources": ["火攻", "燃烧"]},
         {"value": 20.0, "isRate": True,
          "runtime": {"fire_out": 0.20, "cond": {"sources": ["火攻", "燃烧"]}}}),
    ]),
    ("火矢兵", "点燃", "普通攻击后额外触发1次目标已存在的所有燃烧效果", [
        ("InvokeSkill", {"sources": ["普攻"]},
         {"runtime": {"ignite_on_normal": 1}}),
    ]),
    ("无当飞军", "毒矢", "普通攻击后使攻击目标随机陷入动摇、恐慌、妖术状态中的一种（伤害率80%），持续1回合", [
        ("Control", {"sources": ["普攻"]},
         {"value": 80.0, "isRate": True, "states": ["动摇", "恐慌", "妖术"], "duration": 1,
          "runtime": {"poison_on_normal": 0.80, "poison_rate": 0.80,
                      "poison_states": ["动摇", "恐慌", "妖术"], "poison_duration": 1}}),
    ]),
    ("无当飞军", "隐蔽", "处于非建筑领地上战斗时受到的所有伤害降低10%", [
        ("InDmgMod", {"terrain": "nonBuilding"},
         {"value": 10.0, "isRate": True,
          "runtime": {"dmg_in": 0.10, "cond": {"terrain": "nonBuilding"}}}),
    ]),
]


def _row(source_type, source_id, seq, op, cond, params, origin):
    return {
        "source_type": source_type, "source_id": source_id, "seq": int(seq),
        "op": op, "trigger": "passive", "cond": cond or {}, "target": "self",
        "duration": (params or {}).get("duration"), "stack": "replace",
        "params": params or {}, "origin_text": origin or "", "provenance": "manual",
    }


def generate_all_rows():
    """生成完整兵种特性 EffectSpec 行（15 条通用 + 34 条专属词条）。"""
    rows = []
    for branch, name, desc, effects in COMMON_SPECS:
        for seq, (op, cond, params) in enumerate(effects, 1):
            p = copy.deepcopy(params)
            p["branch"] = branch
            p["kind"] = "common"
            rows.append(_row("CommonTrait", name, seq, op, cond, p, desc))
    for troop, name, desc, effects in EXCLUSIVE_SPECS:
        for seq, (op, cond, params) in enumerate(effects, 1):
            p = copy.deepcopy(params)
            p["troop"] = troop
            p["word"] = name
            p["kind"] = "exclusive"
            rows.append(_row("ExclusiveTrait", "%s:%s" % (troop, name), seq, op, cond, p, desc))
    return rows


def compile_all(rows):
    """由 catalog_trait_effect 行编译为 engine / battle 运行期结构。"""
    common = {}
    by_common = {}
    exclusive_traits = {}
    exclusive_effects = {}
    for r in rows:
        p = r.get("params") or {}
        rt = p.get("runtime") or {}
        cond = r.get("cond") or {}
        if r.get("source_type") == "CommonTrait":
            br = p.get("branch")
            name = r.get("source_id")
            item = by_common.setdefault(name, {"name": name, "desc": r.get("origin_text") or "",
                                               "branch": br, "effect": {}, "extra_effect": None})
            eff = copy.deepcopy(rt)
            eff["name"] = name
            # 旧运行期结构把 cond 嵌在 effect 内部
            if cond and not eff.get("cond"):
                eff["cond"] = cond
            if int(r.get("seq") or 1) == 1:
                item["effect"] = eff
            else:
                item["extra_effect"] = eff
        elif r.get("source_type") == "ExclusiveTrait":
            troop = p.get("troop")
            word = p.get("word")
            exclusive_traits.setdefault(troop, [])
            if not any(x["name"] == word for x in exclusive_traits[troop]):
                exclusive_traits[troop].append({"name": word, "desc": r.get("origin_text") or ""})
            effects = exclusive_effects.setdefault((troop, word), [])
            eff = copy.deepcopy(rt)
            if cond and not eff.get("cond"):
                eff["cond"] = cond
            eff["name"] = word
            effects.append(eff)
    for name, item in by_common.items():
        # 与官网描述顺序保持：守备为主减伤 6%，防守方额外 10%
        common.setdefault(item["branch"], []).append(item)
    for br in common:
        # 通用特性按 COMMON_SPECS 官方顺序排列，避免数据库排序影响 5 选 2 组合展示
        order = {x[1]: i for i, x in enumerate(COMMON_SPECS) if x[0] == br}
        common[br].sort(key=lambda x: order.get(x["name"], 99))
    return {"common": common, "exclusive_traits": exclusive_traits,
            "exclusive_effects": exclusive_effects}


def coverage_report(rows=None):
    rows = rows if rows is not None else generate_all_rows()
    words = set()
    for br, name, desc, effects in COMMON_SPECS:
        words.add(name)
    for troop, name, desc, effects in EXCLUSIVE_SPECS:
        words.add("%s:%s" % (troop, name))
    covered = {r["source_id"] for r in rows if (r.get("params") or {}).get("runtime")}
    return {"rows": len(rows), "words": len(words), "coveredWords": len(covered & words),
            "commonRows": sum(1 for r in rows if r["source_type"] == "CommonTrait"),
            "exclusiveRows": sum(1 for r in rows if r["source_type"] == "ExclusiveTrait"),
            "unimplemented": sorted(words - covered)}
