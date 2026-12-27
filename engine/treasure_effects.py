# -*- coding: utf-8 -*-
"""宝物词条 EffectSpec 结构化（沿用战法标准）。

目录事实源：
- 基础词条：catalog_treasure.skillName / skillDesc（42 件 × 2~3 条 = 120 条）
- 锻造词条：catalog_treasure_forge（16 组 × 100 条）

EffectSpec 行存放于 catalog_treasure_effect，与战法 catalog_effect 同结构、同 21 种 op，
用于宝物效果目录展示；实例强化次数与锻造最终值在编译阶段注入 params.value。

数值来源标记 params['valueFrom']：
- 'base'          ：基础词条固定值（第 3 条，满 10 级激活）
- 'enhance0'/'enhance1'：前两条基础词条，按 基础值 × (1+强化次数)
- 'forge'         ：锻造词条，取实例 forgeValue
属性类词条仍写 AttrMod 行以满足定义完整性，但战斗侧由 engine.Unit 按非复利公式结算，
编译实例行时跳过，避免重复计入。
"""
import json
import re

CN_ATTR = {"攻击": "atk", "防御": "def", "谋略": "int", "速度": "spd"}

# 常见数值抽取
NUM = r"([\d.]+)"
RANGE = r"#([^#]+)#"
# VAL 恰好引入 1 个捕获组（数值 token），保证各规则 group 编号稳定
VAL = r"([\d.]+|#[^#]+#)"
ATTR_LIST_RE = re.compile(r"^((?:攻击|防御|谋略|速度)(?:、(?:攻击|防御|谋略|速度)){0,2})属性(?:提高|提升)(%s)(%%?)$" % VAL)


def _num(tok):
    """从 '2.5' / '5%~15%' / '3~7' 中取上限数值（锻造默认取上限，实例化时由 forgeValue 覆盖）"""
    tok = str(tok or "").replace("%", "")
    parts = re.findall(r"[\d.]+", tok)
    return float(parts[-1]) if parts else 0.0


def _is_pct(tok):
    return "%" in str(tok or "")


def _row(op, origin="", params=None, cond=None,
         trigger="passive", target="self", duration=None, stack="replace",
         provenance="auto"):
    return {
        "source_type": "", "source_id": "", "seq": 0,
        "op": op, "trigger": trigger, "cond": cond or {}, "target": target,
        "duration": duration, "stack": stack, "params": params or {},
        "origin_text": origin or "", "provenance": provenance,
    }


def _src(kind=None, sources=None, exact_sources=None, **kw):
    cond = {}
    if sources:
        clean = [x for x in sources if x]
        if clean:
            cond["sources"] = clean
    if exact_sources:
        cond["exactSources"] = exact_sources
    if kind:
        cond["kinds"] = [kind]
    cond.update(kw)
    return cond


def _mod(op, tok, cond=None, value_from="base", sign=1, **kw):
    """百分比效果行：value 为百分数（如 3.0 表示 3%），isRate=True。"""
    v = sign * _num(tok)
    p = {"value": v, "isRate": True, "valueFrom": value_from}
    p.update(kw)
    return _row(op, params=p, cond=cond or {})


def _parse_base(desc, seq, value_from, origin):
    """解析一条基础词条为 EffectSpec 行（无法精确映射者标记 unimplemented）。"""
    d = (desc or "").strip()
    if not d:
        return None
    # ================= 复杂触发（官网第3词条与锻造词条，EffectSpec 同标准） =================
    # 1) 普攻后移除主动/追击增益
    if "普通攻击后，移除攻击目标由主动或追击战法带来的" in d:
        n = re.search(r"带来的(\d+)种", d)
        return _row("Dispel", trigger="onNormalAttack", cond=_src(sources=["普通攻击"]),
                    params={"count": int(n.group(1)) if n else 1, "valueFrom": value_from},
                    origin=origin, provenance="manual")
    # 2) 首次追击主战法额外选取目标
    if "首次发动追击主战法时，额外选取攻击距离内" in d:
        n = re.search(r"内(\d+)个目标", d)
        return _row("SkillInstanceMod", trigger="passive",
                    params={"extraChaseTargets": int(n.group(1)) if n else 1,
                            "firstOnly": True, "mainSkillOnly": True, "valueFrom": value_from},
                    origin=origin, provenance="manual")
    # 3) 首回合禁普攻 + 第2回合起首次普攻全体横扫
    if "首回合无法普通攻击" in d and "对攻击距离内敌军全体发动" in d:
        return _row("Counter", trigger="passive",
                    params={"noNormalRound": 1, "sweepFirstNormal": 1.0, "valueFrom": value_from},
                    origin=origin, provenance="manual")
    # 4) 每次受到伤害后本回合增伤叠加（上限10次）
    if "自身每受到1次伤害，本回合造成所有伤害提升" in d:
        mm = re.search(r"提升([\d.]+)%", d)
        cap = re.search(r"最多可叠加(\d+)次", d)
        step = float(mm.group(1)) if mm else 10.0
        cnt = int(cap.group(1)) if cap else 10
        return _row("OutDmgMod", trigger="onDamageTaken", cond=_src(onDamageTaken=True),
                    stack="add", params={"value": step, "isRate": True,
                                         "maxStack": step * cnt, "roundDuration": 1,
                                         "onDamageTaken": True, "valueFrom": value_from},
                    origin=origin, provenance="manual")
    # 5) 我军全体每发动2次主动战法，自身恢复兵力
    if "我军全体每发动" in d and "次主动战法，自身恢复" in d:
        mm = re.search(r"每发动(\d+)次主动战法.*?恢复率([\d.]+)%", d)
        return _row("Heal", trigger="onActiveCast", cond=_src(),
                    params={"rate": float(mm.group(2)) if mm else 150.0,
                            "everyActiveCasts": int(mm.group(1)) if mm else 2,
                            "valueFrom": value_from},
                    origin=origin, provenance="manual")
    # 6) 自身施加的燃烧每回合首次伤害后自身恢复
    if "自身施加的燃烧效果每回合首次造成伤害后" in d:
        mm = re.search(r"恢复率([\d.]+)%", d)
        return _row("Heal", trigger="onEvent", cond=_src(sources=["燃烧"], startRound=2),
                    params={"rate": float(mm.group(1)) if mm else 120.0,
                            "firstPerRound": True, "toSource": True, "valueFrom": value_from},
                    origin=origin, provenance="manual")
    # 7) 主动主战法发动后自身攻击伤害可叠加
    if "主动武将主战法发动后，自身造成的攻击伤害提高" in d:
        mm = re.search(r"提高([\d.]+)%", d)
        return _row("OutDmgMod", trigger="afterActiveCast", cond=_src(sources=["主动战法"], kind="物理"),
                    stack="add", params={"value": float(mm.group(1)) if mm else 6.0,
                                         "isRate": True, "valueFrom": value_from},
                    origin=origin, provenance="manual")
    # 8) 主战法每提供30%攻击伤害提升，本回合追击发动率+1%
    if "每为自身提供30%的攻击伤害提升效果" in d:
        mm = re.search(r"发动率提升([\d.]+)%", d)
        return _row("CastRateMod", trigger="turnAction", cond=_src(),
                    params={"value": float(mm.group(1)) if mm else 1.0, "isRate": True,
                            "rateTarget": "chase", "perAtkMod30": True, "valueFrom": value_from},
                    origin=origin, provenance="manual")
    # 9) 首次主战法犹豫额外持续1回合
    if "首次发动主战法施加的犹豫效果" in d:
        mm = re.search(r"有([\d.]+)%几率额外持续(\d+)回合", d)
        return _row("SkillInstanceMod", trigger="passive",
                    params={"controlDurationAdd": int(mm.group(2)) if mm else 1,
                            "control": "犹豫", "prob": (float(mm.group(1)) / 100.0) if mm else 0.4,
                            "firstOnly": True, "mainSkillOnly": True, "valueFrom": value_from},
                    origin=origin, provenance="manual")
    # 10) 每造成4次攻击伤害，对3距离内单体发动攻击
    if "每对敌军造成" in d and "次攻击伤害" in d:
        mm = re.search(r"造成(\d+)次攻击伤害.*?伤害率([\d.]+)%", d)
        dist = re.search(r"对(\d+)距离内", d)
        return _row("Damage", trigger="onEvent", cond=_src(kind="物理"),
                    params={"everyAttacks": int(mm.group(1)) if mm else 4,
                            "dist": int(dist.group(1)) if dist else 3,
                            "rate": float(mm.group(2)) if mm else 20.0, "valueFrom": value_from},
                    origin=origin, provenance="manual")
    # 11) 普攻伤害提升>250%时无视规避
    if "普通攻击伤害提升效果大于" in d and "无视规避" in d:
        mm = re.search(r"大于([\d.]+)%", d)
        return _row("Ignore", trigger="passive", cond=_src(sources=["普通攻击"]),
                    params={"ignoreDodge": True, "selfOutModGt": float(mm.group(1)) if mm else 250.0,
                            "valueFrom": value_from},
                    origin=origin, provenance="manual")
    # ---- 锻造复杂触发 ----
    # 12) 自身无法普通攻击，谋略属性提高（属性由 engine 结算，此行只承载禁普攻）
    if "自身无法普通攻击" in d:
        return _row("State", trigger="passive", params={"noNormalAttack": True, "valueFrom": value_from},
                    origin=origin, provenance="manual")
    # 13) 主战法每次恢复，目标下一次受到伤害减少（可叠加）
    if "主战法每造成一次恢复效果" in d:
        mm = re.search(r"#([\d.]+)%\s*~\s*([\d.]+)%#", d)
        return _row("InDmgMod", trigger="afterHeal", cond=_src(mainSkillOnly=True),
                    target="toHealTarget", stack="add",
                    params={"value": -(float(mm.group(2)) if mm else 15.0), "isRate": True,
                            "nextDamageOnly": True, "onHealTargetNextHit": True,
                            "valueFrom": value_from},
                    origin=origin, provenance="manual")
    # 14) 普通攻击后，自身下一次造成策略伤害提高
    if "普通攻击后，自身下一次造成策略伤害提高" in d:
        mm = re.search(r"#([\d.]+)%\s*~\s*([\d.]+)%#", d)
        return _row("OutDmgMod", trigger="onNormalAttack", cond=_src(kind="策略"),
                    stack="max", params={"value": float(mm.group(2)) if mm else 30.0,
                                         "isRate": True, "nextDamageOnly": True,
                                         "valueFrom": value_from},
                    origin=origin, provenance="manual")
    # 15) 每2次普通攻击后，自身造成追击战法伤害增加（可叠加）
    if "每2次普通攻击后，自身造成追击战法伤害增加" in d:
        mm = re.search(r"#([\d.]+)%\s*~\s*([\d.]+)%#", d)
        return _row("OutDmgMod", trigger="afterNormalAttackDone", cond=_src(sources=["追击战法"]),
                    stack="add", params={"value": float(mm.group(2)) if mm else 15.0,
                                         "isRate": True, "everyNormalAttacks": 2,
                                         "valueFrom": value_from},
                    origin=origin, provenance="manual")
    # 16) 自身每低于初始兵力15%，受到恢复效果提升
    if "自身每低于初始兵力15%" in d:
        mm = re.search(r"#([\d.]+)%\s*~\s*([\d.]+)%#", d)
        return _row("Heal", trigger="passive",
                    params={"healBonus": float(mm.group(2)) if mm else 9.0, "isRate": True,
                            "targetSelf": True, "perLowHp15": True, "valueFrom": value_from},
                    origin=origin, provenance="manual")
    # 17) 每造成一次攻击或策略伤害，自身伤害提高（可叠加 N 次）
    if "每造成一次攻击或策略伤害，自身攻击或策略伤害提高" in d:
        mm = re.search(r"提高#([\d.]+)%#，可叠加#([\d.]+)~\s*([\d.]+)#次", d)
        step = float(mm.group(1)) if mm else 2.0
        cap = int(float(mm.group(3))) if mm else 7
        return _row("OutDmgMod", trigger="onEvent", cond=_src(kinds=["物理", "策略"]),
                    stack="add", params={"value": step, "isRate": True,
                                         "maxStack": step * cap, "valueFrom": value_from},
                    origin=origin, provenance="manual")
    # 18) 上回合未普攻，下回合首次普攻无视目标防御
    if "若本回合未进行普通攻击" in d and "无视目标" in d:
        mm = re.search(r"#([\d.]+)%\s*~\s*([\d.]+)%#", d)
        return _row("Ignore", trigger="roundStart", cond=_src(sources=["普通攻击"]),
                    params={"ignoreDefIfNoNormalRound": True,
                            "ignoreDef": float(mm.group(2)) if mm else 30.0,
                            "valueFrom": value_from},
                    origin=origin, provenance="manual")
    # ================= 常规词条 =================
    if "初始统率值低于" in d and "防御属性额外提高" in d:
        # 泰阿·明镜：默认防御 +2.0，COST<3 额外 +1.5；由 rules.json treasureRules.specialAttrs 唯一出处结算
        mm = re.search(r"低于([\d.]+)", d)
        return _row("AttrMod", params={"valueFrom": value_from, "specialAttrs": True},
                    cond={"heroCostLt": float(mm.group(1)) if mm else 3.0},
                    provenance="manual", origin=origin)
    m = ATTR_LIST_RE.match(d)
    if m:
        attrs = [CN_ATTR[x] for x in m.group(1).split("、")]
        is_pct = _is_pct(m.group(2)) or m.group(3) == "%"
        if len(attrs) == 1:
            p = {"value": _num(m.group(2)), "isRate": is_pct,
                 "attr": attrs[0], "valueFrom": value_from}
        else:
            p = {"value": _num(m.group(2)), "isRate": is_pct,
                 "attrs": attrs, "valueFrom": value_from}
        return _row("AttrMod", params=p, origin=origin)

    # ---- 造成伤害提高 ----
    rules_out = [
        (r"^主动及追击武将主战法伤害提高%s%%?$" % VAL,
         lambda m: ("OutDmgMod", _src(sources=["主动战法", "追击战法"], mainSkillOnly=True), {})),
        (r"^主动武将主战法伤害提高%s%%?$" % VAL,
         lambda m: ("OutDmgMod", _src(sources=["主动战法"], mainSkillOnly=True), {})),
        (r"^追击武将主战法伤害提高%s%%?$" % VAL,
         lambda m: ("OutDmgMod", _src(sources=["追击战法"], mainSkillOnly=True), {})),
        (r"^主动及追击武将主战法造成的伤害无视规避$",
         lambda m: ("Ignore", {}, {"ignoreDodge": True})),
        (r"^(追击(?:武将主)?战法|普通攻击|主动战法)?伤害(?:提高|提升|增加)%s%%?$" % VAL,
         lambda m: ("OutDmgMod", _src(sources=[("普通攻击" if "普通攻击" in (m.group(0) or "") else
                                                "主动战法" if "主动" in (m.group(0) or "") else
                                                "追击战法" if "追击" in (m.group(0) or "") else None)] if any(
                     k in (m.group(0) or "") for k in ("普通攻击", "主动", "追击")) else None), {})),
        (r"^主动战法的(攻击|策略)伤害提高%s%%?$" % VAL,
         lambda m: ("OutDmgMod", _src(sources=["主动战法"], kind="物理" if m.group(1) == "攻击" else "策略"), {})),
        (r"^(?:火攻|燃烧|恐慌|妖术)(?:、|及)(?:(?:火攻|燃烧|恐慌|妖术)(?:、|及))*(?:火攻|燃烧|恐慌|妖术)伤害(?:提高|提升)%s%%?$" % VAL,
         lambda m: ("OutDmgMod", _src(kind="策略"), {})),
        (r"^正式回合后，前%s次造成的策略伤害提高%s%%?$" % (NUM, VAL),
         lambda m: ("OutDmgMod", _src(kind="策略"), {"firstHits": int(float(m.group(1)))})),
        (r"^女性武将携带时，主战法施加控制的目标，受该控制期间受到的所有伤害提高%s%%?$" % VAL,
         lambda m: ("OutDmgMod", _src(selfState="controlled"), {"sex": "女", "mainSkillOnly": True})),
        (r"^造成的(攻击|策略)伤害(?:提高|提升)%s%%?$" % VAL,
         lambda m: ("OutDmgMod", _src(kind="物理" if m.group(1) == "攻击" else "策略"), {})),
        (r"^(?:正式回合后，)?前%s回合(?:普通攻击|造成的攻击)伤害(?:提高|提升)%s%%?$" % (NUM, VAL),
         lambda m: ("OutDmgMod", _src(rounds=[1, int(float(m.group(1)))],
                                      sources=["普通攻击"] if "普通攻击" in m.group(0) else None,
                                      kind="物理" if "攻击" in m.group(0) else None), {})),
        (r"^与目标距离每提高%s，造成的攻击伤害提高%s%%?$" % (NUM, NUM),
         lambda m: ("OutDmgMod", _src(kind="物理"), {"distScale": _num(m.group(2)) / max(1, float(m.group(1))),
                                                    "valueFrom": value_from, "isRate": True})),
        (r"^处于连击状态时，普通攻击伤害提高%s%%?$" % VAL,
         lambda m: ("OutDmgMod", _src(sources=["普通攻击"], selfState="连击"), {})),
        (r"^对兵力最低的敌军造成伤害提高%s%%?$" % VAL,
         lambda m: ("OutDmgMod", _src(vsLowestHp=True), {})),
        (r"^正式回合后，目标每存在一种持续性伤害或控制效果，自身对其造成的伤害提升%s，最多可计算%s种$" % (RANGE, NUM),
         lambda m: ("OutDmgMod", _src(), {"perDotOrCtrl": True, "maxStacks": int(float(m.group(2))),
                                         "value": _num(m.group(1)), "valueFrom": "forge"})),
    ]
    for pat, fn in rules_out:
        mm = re.match(pat, d)
        if mm:
            op, cond, extra = fn(mm)
            if op == "Ignore":
                return _row(op, params={**extra, "valueFrom": value_from}, cond=cond, origin=origin)
            return _mod(op, mm.group(mm.lastindex) if mm.lastindex else "0",
                        cond=cond, value_from=value_from, **extra)

    # ---- 受到伤害降低 ----
    rules_in = [
        (r"^受(?:到的)?(所有|攻击|策略|普通攻击|主动战法|指挥战法)?伤害(?:降低|减少)%s%%?$" % VAL,
         lambda m: _in_cond(m.group(1))),
        (r"^控制状态下受伤害降低%s%%?$" % VAL,
         lambda m: {"selfState": "controlled"}),
        (r"^正式回合后，每回合首次受到的伤害降低%s%%?$" % VAL,
         lambda m: {"firstPerRound": True}),
        (r"^前%s回合受到的所有伤害降低%s%%?$" % (NUM, VAL),
         lambda m: {"rounds": [1, int(float(m.group(1)))]}),
        (r"^受到初始统率值低于自身武将的所有伤害降低%s$" % RANGE,
         lambda m: {"attCostLtSelf": True}),
        (r"^每次受到伤害后，本回合受到所有伤害降低%s，该效果可叠加$" % RANGE,
         lambda m: {"onDamageTaken": True, "stack": "add", "roundDuration": 1}),
    ]
    for pat, fn in rules_in:
        mm = re.match(pat, d)
        if mm:
            tok = next((g for g in reversed(mm.groups()) if g and re.search(r"\d", g)), "0")
            return _mod("InDmgMod", tok, cond=fn(mm), value_from=value_from, sign=-1)

    # ---- 无视 ----
    mm = re.match(r"^造成的(攻击|策略)伤害无视目标%s%%?的(防御|谋略)属性$" % VAL, d)
    if mm:
        key = "ignoreDef" if mm.group(3) == "防御" else "ignoreInt"
        return _row("Ignore", params={key: _num(mm.group(2)),
                                      "valueFrom": "forge" if "#" in str(mm.group(2)) else value_from,
                                      "isRate": True},
                    cond=_src(kind="物理" if mm.group(1) == "攻击" else "策略"), origin=origin)
    if re.match(r"^前%s回合，主动及追击武将主战法造成的伤害无视规避$" % RANGE, d):
        mm = re.match(r"^前%s回合，主动及追击武将主战法造成的伤害无视规避$" % RANGE, d)
        return _row("Ignore", params={"ignoreDodge": True}, cond=_src(
            rounds=[1, int(float(re.findall(r"[\d.]+", mm.group(1))[0]))],
            sources=["主动战法", "追击战法"]), origin=origin)

    # ---- 发动率 ----
    rules_rate = [
        (r"^武将主战法发动率(?:提高|提升)%s$" % RANGE, lambda m: ("active", {})),
        (r"^需要准备的主动武将主战法发动率(?:提高|提升)%s$" % RANGE, lambda m: ("active", {"needPrepare": True})),
        (r"^造成(攻击|策略)伤害的武将主战法发动率(?:提高|提升)%s%%?$" % VAL,
         lambda m: ("active", {"mainSkillKind": "物理" if m.group(1) == "攻击" else "策略"})),
        (r"^第([\d,，]+)回合，造成攻击伤害的武将主战法发动率提高%s%%?$" % VAL,
         lambda m: ("active", {"oddRounds": [int(x) for x in re.findall(r"\d+", m.group(1))]})),
        (r"^追击战法发动率(?:提高|提升)%s$" % RANGE, lambda m: ("chase", {})),
    ]
    for pat, fn in rules_rate:
        mm = re.match(pat, d)
        if mm:
            target, extra = fn(mm)
            tok = next(g for g in reversed(mm.groups()) if g and re.search(r"\d", g))
            return _mod("CastRateMod", tok, cond=extra, value_from=value_from,
                        rateTarget=target, **extra)

    # ---- 距离与状态 ----
    mm = re.match(r"^攻击距离\+%s$" % NUM, d)
    if mm:
        return _row("CastMod", params={"attackDistanceMod": int(float(mm.group(1))), "valueFrom": value_from},
                    origin=origin)
    mm = re.match(r"^主动武将主战法的战法距离\+%s$" % NUM, d)
    if mm:
        return _row("CastMod", params={"skillDistanceMod": int(float(mm.group(1))), "valueFrom": value_from},
                    origin=origin)
    mm = re.match(r"^第(?:%s|%s)回合武将行动时获得洞察状态$" % (NUM, RANGE), d)
    if mm:
        rnd = int(float(re.findall(r"[\d.]+", mm.group(1) or mm.group(2))[0]))
        return _row("State", params={"state": "洞察"}, cond={"rounds": [rnd, rnd]},
                    trigger="roundStart", origin=origin)
    mm = re.match(r"^前%s回合免疫混乱及暴走$" % RANGE, d)
    if mm:
        rnd = int(float(re.findall(r"[\d.]+", mm.group(1))[0]))
        return _row("State", params={"immuneControl": ["混乱", "暴走"]},
                    cond={"rounds": [1, rnd]}, origin=origin)
    mm = re.match(r"^第%s回合有%s%%?几率获得连击效果$" % (NUM, NUM), d)
    if mm:
        return _row("ExtraAction", params={"prob": _num(mm.group(2)) / 100.0},
                    cond={"rounds": [int(float(mm.group(1))), int(float(mm.group(1)))]},
                    origin=origin)
    mm = re.match(r"^战斗开始后前%s回合，援护我军大营$" % NUM, d)
    if mm:
        return _row("Guard", duration=int(float(mm.group(1))), params={"guardCommander": True}, origin=origin)
    if re.match(r"^战斗中首次受到伤害后，进入规避状态，免疫下%s次受到的伤害$" % NUM, d):
        mm = re.match(r"^战斗中首次受到伤害后，进入规避状态，免疫下%s次受到的伤害$" % NUM, d)
        return _row("Dodge", params={"onFirstDamageTaken": True, "charges": int(float(mm.group(1)))},
                    trigger="onDamageTaken", origin=origin)
    mm = re.match(r"^正式回合后武将主战法成功施加的前%s个控制效果\(混乱\\暴走\\怯战\\犹豫\)增加%s回合$" % (RANGE, NUM), d)
    if mm:
        cands = re.findall(r"[\d.]+", mm.group(1))
        return _row("SkillInstanceMod", params={"controlDurationAdd": int(float(mm.group(2))),
                                                "mainSkillOnly": True,
                                                "maxTargets": int(float(cands[-1]))},
                    origin=origin)
    mm = re.match(r"^追击武将主战法施加的控制效果增加%s回合$" % NUM, d)
    if mm:
        return _row("SkillInstanceMod", params={"controlDurationAdd": int(float(mm.group(1))),
                                                "mainSkillOnly": True}, origin=origin)
    mm = re.match(r"^第%s次发动需要准备的主动武将主战法时，跳过%s个准备回合$" % (NUM, NUM), d)
    if mm:
        return _row("SkillInstanceMod", params={"skipPrepareProb": 1.0,
                                                "onCastOrdinal": int(float(mm.group(1)))}, origin=origin)
    if re.match(r"^前%s回合普通攻击不会触发反击$" % RANGE, d):
        mm = re.match(r"^前%s回合普通攻击不会触发反击$" % RANGE, d)
        rnd = int(float(re.findall(r"[\d.]+", mm.group(1))[0]))
        return _row("Counter", cond={"rounds": [1, rnd]}, params={"noCounter": True}, origin=origin)

    # ---- 恢复效果类（Heal 修饰） ----
    mm = re.match(r"^(?:造成的|自身受到的)恢复效果(?:提高|提升)(%s)%%?$" % (RANGE if "#" in d else NUM), d)
    if mm:
        return _row("Heal", params={"healBonus": _num(mm.group(1)), "isRate": True,
                                    "valueFrom": "forge" if "#" in str(mm.group(1)) else value_from,
                                    "targetSelf": "自身受到" in d}, origin=origin)
    if re.match(r"^女性武将携带时，主战法造成的恢复效果提高%s%%?$" % VAL, d):
        mm = re.match(r"^女性武将携带时，主战法造成的恢复效果提高(%s)%%?$" % (RANGE if "#" in d else NUM), d)
        return _row("Heal", cond={"sex": "女"}, params={"healBonus": _num(mm.group(1)), "isRate": True,
                                                       "valueFrom": value_from, "mainSkillOnly": True}, origin=origin)

    # ---- 未精确映射：保留定义行，标记 unimplemented（战斗不执行，仅展示） ----
    return _row("NoActive", params={"unimplemented": True, "valueFrom": value_from}, origin=origin)


def _in_cond(src):
    """把「受X伤害降低」的 X 映射为 EffectSpec 条件键。"""
    if not src:
        return _src()
    mapping = {
        "攻击": {"kinds": ["物理"]},
        "策略": {"kinds": ["策略"]},
        "所有": {},
        "普通攻击": {"sources": ["普通攻击"]},
        "主动战法": {"sources": ["主动战法"]},
        "指挥战法": {"sources": ["指挥战法"]},
    }
    return _src(**mapping.get(src, {}))


def _parse_forge(name, desc, group_id, seq):
    """解析一条官方锻造词条；source_id = 'forge:{group}:{seq}'。"""
    if isinstance(desc, str) and desc.strip().startswith("{"):
        try:
            desc = json.loads(desc).get("effectDesc") or ""
        except (ValueError, TypeError):
            pass
    sid = "forge:%d:%d" % (int(group_id), int(seq))
    row = _parse_base(desc, seq, "forge", desc)
    if row is None:
        return None
    row["source_type"] = "TreasureForge"
    row["source_id"] = sid
    row["seq"] = 1
    row["params"]["wordName"] = name
    row["params"]["group"] = int(group_id)
    if _is_pct(desc) and row["op"] in ("OutDmgMod", "InDmgMod", "CastRateMod"):
        row["params"].setdefault("isRate", True)
    return row


def generate_all_rows(treasures, forges):
    """生成全部宝物 EffectSpec 目录行（120 基础 + 100 锻造 = 220 行）。"""
    rows = []
    for t in treasures:
        tid = int(t["id"])
        raw = t.get("raw_json")
        if isinstance(raw, str) and raw.strip().startswith("{"):
            try:
                raw = json.loads(raw)
            except (ValueError, TypeError):
                raw = {}
        raw = raw if isinstance(raw, dict) else {}
        names = [x.strip() for x in (t.get("skillName") or raw.get("skillName") or "").split("；") if x.strip()]
        descs = [x.strip() for x in (t.get("skillDesc") or raw.get("skillDesc") or "").split("；") if x.strip()]
        for i, (nm, d) in enumerate(zip(names, descs)):
            vf = "enhance%d" % i if i < 2 else "base"
            r = _parse_base(d, i + 1, vf, d)
            if r:
                r["source_type"] = "TreasureDef"
                r["source_id"] = str(tid)
                r["seq"] = i + 1
                r["params"]["wordName"] = nm
                r["params"]["treasureId"] = tid
                rows.append(r)
    for f in forges:
        r = _parse_forge(f.get("name") or "", f.get("raw_json") or f.get("desc") or "",
                         f["group_id"], f["seq"])
        if r:
            rows.append(r)
    return rows


def compile_instance_rows(catalog_rows, inst, tv):
    """按实例强化等级与锻造最终值编译战斗用 _native_rows。

    - 属性类由 engine.Unit 按非复利公式结算，此处跳过避免重复；
    - 第 3 条基础词条与锻造效果仅在强化满 10 级时激活；
    - 未精确映射（unimplemented）行不参与战斗分发。
    """
    out = []
    enh = tv.get("enhance") or [0, 0]
    forge = tv.get("forge") or {}
    if not tv.get("thirdActive"):
        third_seq = len(tv.get("base") or [])
    else:
        third_seq = -1
    for r in catalog_rows:
        p = dict(r.get("params") or {})
        if p.get("unimplemented") or r["op"] == "AttrMod":
            continue
        st = r["source_type"]
        if st == "TreasureDef":
            sid = str(int(inst.get("id") or 0))
            if str(r["source_id"]) != sid:
                continue
            if int(r["seq"]) == third_seq:
                continue
            vf = p.get("valueFrom")
            if vf in ("enhance0", "enhance1"):
                idx = int(vf[-1])
                factor = 1 + int(enh[idx] or 0)
                if p.get("isRate"):
                    p["value"] = float(p.get("value") or 0.0) * factor
                elif r["op"] in ("AttrMod", "CastMod"):
                    p["value"] = float(p.get("value") or 0.0) * factor
            if int(r["seq"]) >= 3 and not tv.get("thirdActive"):
                continue
        elif st == "TreasureForge":
            if not forge or not tv.get("forgeActive"):
                continue
            if p.get("wordName") != forge.get("name"):
                continue
            if int(p.get("group") or 0) != int(tv.get("featureGroup") or 0):
                continue
            fv = float(forge.get("value") or 0.0)
            if p.get("isRate"):
                p["value"] = -fv if r["op"] == "InDmgMod" else fv
            elif r["op"] == "Ignore":
                key = "ignoreInt" if "谋略" in (r.get("origin_text") or "") else "ignoreDef"
                p[key] = fv
            elif r["op"] == "Heal":
                p["healBonus"] = fv
            elif "attackDistanceMod" in p or "skillDistanceMod" in p or "controlDurationAdd" in p:
                key = next(k for k in ("attackDistanceMod", "skillDistanceMod", "controlDurationAdd") if k in p)
                p[key] = int(round(fv))
        else:
            continue
        cond = dict(r.get("cond") or {})
        # 强化/激活后由分发器按战斗事件触发
        out.append({
            "source_type": st, "source_id": r["source_id"], "seq": r["seq"],
            "op": r["op"], "trigger": r["trigger"], "cond": cond,
            "target": r["target"], "duration": r.get("duration"),
            "stack": r.get("stack") or "replace", "params": p,
            "origin_text": r.get("origin_text") or "",
        })
    return out


def coverage_report(rows):
    by_op, unimplemented = {}, []
    for r in rows:
        p = r.get("params") or {}
        if p.get("unimplemented"):
            unimplemented.append((r["source_type"], r["source_id"], r["seq"], r.get("origin_text")))
        else:
            by_op[r["op"]] = by_op.get(r["op"], 0) + 1
    return {"total": len(rows), "mapped": len(rows) - len(unimplemented),
            "unimplemented": len(unimplemented), "byOp": by_op,
            "unimplementedSamples": unimplemented[:10]}
