# -*- coding: utf-8 -*-
"""
官方战报文本编译器（只改最终输出文本）
==================================================================
数据流：
  engine.js 事件流（现有数值核心，不改数值）
    -> 本模块：结构化事件 -> 官方 aid + 参数 -> cmd 11/6231 段码
    -> 官方 607 条 ActionDescDict 模板 + 官方武将/战法/效果名表
    -> 最终展示文本（officialText）/ 官方段码（officialSeg）/ 飘字 / 动画

边界：
  - 只读本目录 templates.json / names.json（由官方 others.npk 导出，见
    _tools/game_res/export_stzb_official_text_assets.py）
  - 不修改 engine.js / data.js 的任何数值计算
  - 无法用官方模板表达的事件：fallback 保留原文；官方战报没有的调试行：hidden
"""
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
B36 = "0123456789abcdefghijklmnopqrstuvwxyz"
PLACEHOLDER = re.compile(r"\{([A-Za-z])(\d+)\}")
SUFFIX = re.compile(r"\{([tp])(\d+)\}")

# 攻方 1=大营 2=中军 3=前锋；守方 4=前锋 5=中军 6=大营
SLOT_A = {"大营": "1", "中军": "2", "前锋": "3"}
SLOT_B = {"前锋": "4", "中军": "5", "大营": "6"}

# 官方设施/阵营增益 ID（与真实抓包 0k0/0k7/属性 段码对齐）
FAC_ID = {
    "军机营": "295093", "铁壁营": "295092", "疾风营属性": "295094",
    "疾风营": "295060", "尚武营": "295090", "备战营": "295091", "扩军营": "295092",
}
# 官方段码里这些 ID 是「增益」类名（客户端另有名字表，这里补成中文名，避免出现 增益#xxx）
GAIN_NAME = {
    "295020": "阵营兵种加成", "295040": "阵营兵种加成",
    "295060": "疾风营", "295070": "铁壁营", "295080": "军机营",
    "295090": "尚武营", "295091": "备战营", "295092": "铁壁营",
    "295093": "军机营", "295094": "疾风营",
}
BONUS_ID = "295040"   # 攻方 部队获得增益
BONUS_ID_B = "295020"  # 守方 部队获得增益

STATE_AID = {"混乱": 65, "犹豫": 66, "暴走": 67, "怯战": 87}
STATE_AID_GAIN = {
    "洞察": 70, "规避": 73, "连击": 84, "先攻": 83, "先手": 88, "分兵": 85,
}
ATTR_AID = {"攻击": 31, "防御": 32, "谋略": 33, "速度": 34, "攻城": 35, "兵力上限": 37}
ATTR_DOWN_AID = {"攻击": 38, "防御": 39, "谋略": 40, "速度": 41, "攻城": 42, "兵力上限": 44}

# 伤害增减：受/造 × 类型 × 升降 -> aid
DMG_TAKEN = {
    ("攻击", "提高"): 75, ("攻击", "降低"): 76,
    ("策略", "提高"): 77, ("策略", "降低"): 203,
    ("普通攻击", "提高"): 247, ("普通攻击", "降低"): 248,
    ("主动战法", "提高"): 259, ("主动战法", "降低"): 260,
    ("追击战法", "提高"): 263, ("追击战法", "降低"): 264,
    ("全部", "提高"): 75, ("全部", "降低"): 76,
}
DMG_DEALT = {
    ("攻击", "提高"): 78, ("攻击", "降低"): 79,
    ("策略", "提高"): 80, ("策略", "降低"): 204,
    ("普通攻击", "提高"): 249, ("普通攻击", "降低"): 250,
    ("主动战法", "提高"): 261, ("主动战法", "降低"): 262,
    ("追击战法", "提高"): 265, ("追击战法", "降低"): 266,
    ("全部", "提高"): 78, ("全部", "降低"): 79,
}
DMG_CLASS = {"activeChase": "追击战法", "chase": "追击战法", "active": "主动战法",
             "normal": "普通攻击", "passive": "被动战法"}

# 官方战报中本就不显示的社区调试行
HIDDEN_KINDS = {"order", "speed", "final", "system", "summary"}

# 文本中括号里的名字：『名』 或 【名】
NAME = r"[『【]([^』】]+)[』】]"


def aid_to_prefix(aid):
    n = int(aid)
    return B36[n // 36] + B36[n % 36]


def prefix_to_aid(code):
    return B36.index(code[0]) * 36 + B36.index(code[1])


class OfficialTextRenderer:
    def __init__(self, asset_dir=None):
        d = asset_dir or HERE
        with open(os.path.join(d, "templates.json"), encoding="utf-8") as f:
            t = json.load(f)
        with open(os.path.join(d, "names.json"), encoding="utf-8") as f:
            n = json.load(f)
        self.ad = t["ActionDescDict"]
        self.effect_text = t.get("EffectTextDict") or {}
        self.ignore = set(int(x) for x in (t.get("IgnoreActionSet") or []))
        self.heroes = n.get("heroes") or {}
        self.tactics = n.get("tactics") or {}
        self.effects = n.get("effects") or {}
        self._hero_by_name = self._index(self.heroes)
        self._tactic_by_name = self._index(self.tactics)

    @staticmethod
    def _index(m):
        out = {}
        for k, v in m.items():
            if not v:
                continue
            if v not in out or int(k) < int(out[v]):
                out[v] = str(k)
        return out

    # ---------------- 名表解析 ----------------
    def hero_ref(self, name):
        if not name:
            return ""
        s = str(name).strip().strip("『』【】")
        if s in self._hero_by_name:
            return self._hero_by_name[s]
        return s

    def tactic_ref(self, name):
        if not name:
            return ""
        s = str(name).strip().strip("『』【】")
        if re.fullmatch(r"\d{6}", s):
            return s
        tid = self._tactic_by_name.get(s)
        if tid:
            return tid
        if s.startswith("200") and s[3:] in self._tactic_by_name:
            return self._tactic_by_name[s[3:]]
        return s  # 不在官方名表：保留社区名字原样渲染

    def bind(self, units):
        """uid -> 官方阵位 1..6；slot -> 官方武将引用；name -> slot"""
        ctx = {"uid_slot": {}, "slot_hero": {}, "name_slot": {}, "uid_name": {}, "uid_side": {},
               "tactic_owner": {}, "hero_names": []}
        for u in units or []:
            uid = u.get("uid")
            side = u.get("side")
            pos = u.get("posName") or ""
            table = SLOT_A if side == "A" else SLOT_B
            slot = table.get(pos)
            name = u.get("name") or ""
            if name:
                ctx["hero_names"].append(name)
            ctx["uid_side"][uid] = side
            ctx["uid_name"][uid] = name
            if slot:
                ctx["uid_slot"][uid] = slot
                ctx["slot_hero"][slot] = self.hero_ref(name)
            if name:
                ctx["name_slot"].setdefault(name, slot or "")
            for t in u.get("tactics") or []:
                tn = t.get("name") if isinstance(t, dict) else ""
                if tn:
                    ctx["tactic_owner"].setdefault(tn, []).append(uid)
        return ctx

    def _actor_slot(self, tactic, ctx, fallback=""):
        """按战法归属武将得到行动者阵位：{武将}【{战法}】使… 的 H1 参数。"""
        owners = (ctx.get("tactic_owner") or {}).get((tactic or "").strip())
        if owners and len(owners) == 1:
            s = self._slot_uid(owners[0], ctx)
            if s:
                return s
        return fallback

    def _slot_uid(self, uid, ctx):
        return ctx["uid_slot"].get(uid, "") if uid is not None else ""

    def _slot_name(self, name, ctx):
        s = str(name or "").strip().strip("『』【】")
        return ctx["name_slot"].get(s, "")

    def _slot_any(self, ev, name=None, ctx=None, uid_key="uid"):
        s = self._slot_uid(ev.get(uid_key), ctx)
        if s:
            return s
        if name:
            return self._slot_name(name, ctx)
        return ""

    # ---------------- 段码编解码（与官方 report 段码一致） ----------------
    def encode(self, aid, params):
        tpl = self.ad[str(aid)][0]
        max_idx = 0
        for m in PLACEHOLDER.finditer(tpl):
            max_idx = max(max_idx, int(m.group(2)))
        code = aid_to_prefix(aid)
        args = []
        for i in range(1, max_idx + 1):
            v = params.get(i, "")
            v = "" if v is None else str(v)
            if i == 1 and re.fullmatch(r"\d", v):
                code += v
            else:
                args.append(v)
        return ",".join([code] + args) if args else code

    def _entity(self, kind, v, ctx):
        if kind in ("H", "h"):
            if not v or v == "0":
                return ""
            if not re.fullmatch(r"\d+", v):
                return v
            if v in ctx["slot_hero"]:
                ref = ctx["slot_hero"][v]
                return self.heroes.get(ref, ref) if re.fullmatch(r"\d+", ref) else ref
            return self.heroes.get(v, "武将#" + v)
        if kind == "S":
            if re.fullmatch(r"\d+", v):
                if v in GAIN_NAME:
                    return GAIN_NAME[v]
                return self.tactics.get(v, "增益#" + v)
            return v
        if kind == "E":
            if re.fullmatch(r"\d+", v):
                e = self.effects.get(v) or (self.effect_text.get(v) or "").split("#")[0]
                return e or "效果#" + v
            return v
        return v

    # ---------------- 文本美化（只改文案呈现，不改数值） ----------------
    def _pretty(self, text, ctx):
        """官方战报展示规范化：武将名统一用【】包裹（保留官方原句式，如
        「【荀彧】【举贤决机】的效果使【曹纯】损失了796兵力(9204)」）。"""
        if not text:
            return text
        names = [n for n in set(ctx.get("hero_names") or []) if n]
        if names:
            parts = re.split(r"(【[^】]*】|『[^』]*』)", text)
            order = sorted(names, key=len, reverse=True)
            for i in range(0, len(parts), 2):
                seg = parts[i]
                if not seg:
                    continue
                for nm in order:
                    if nm in seg:
                        seg = seg.replace(nm, "【" + nm + "】")
                parts[i] = seg
            text = "".join(parts)
            # 引擎内部用『名』标识角色，官方一律写作【名】
            text = re.sub(r"『([^』]+)』", lambda m: "【" + m.group(1) + "】" if m.group(1) in names else m.group(0), text)
        return text

    def decode(self, seg, ctx):
        parts = seg.split(",")
        code = parts[0] or ""
        if len(code) < 2:
            return {"known": False, "text": "", "float": "", "anim": ""}
        aid = prefix_to_aid(code[:2])
        row = self.ad.get(str(aid))
        if not row:
            return {"aid": aid, "known": False, "text": "", "float": "", "anim": ""}
        params = []
        if len(code) == 3 and code[2].isdigit():
            params.append(code[2])
        params.extend(parts[1:])

        def repl(m):
            k, idx = m.group(1), int(m.group(2))
            if idx > len(params):
                return ""
            return self._entity(k, params[idx - 1], ctx)

        text = PLACEHOLDER.sub(repl, row[0])
        text = text.replace("@", "")
        text = SUFFIX.sub("", text)
        text = re.sub(r"\(\s*\)", "", text)
        text = re.sub(r"\s{2,}", " ", text).strip()
        text = self._pretty(text, ctx)
        return {"aid": aid, "known": True, "text": text,
                "float": row[1] if len(row) > 1 else "",
                "anim": row[2] if len(row) > 2 else ""}

    def render(self, aid, params, ctx, hidden=False):
        seg = self.encode(aid, params)
        d = self.decode(seg, ctx)
        hidden = hidden or (aid in self.ignore)
        return {
            "officialAid": aid, "officialSeg": seg, "officialText": d["text"],
            "officialFloat": d["float"], "officialAnim": d["anim"],
            "officialHidden": bool(hidden), "officialFallback": False, "officialSrc": "official",
        }

    # ---------------- 事件编译 ----------------
    def compile_entry(self, ev, ctx):
        kind = ev.get("kind")
        prev_kind = ctx.get("prev_kind")
        # 规避事件与随后的 0 伤害事件是同一件事：只保留规避行
        if kind == "damage" and ev.get("evaded") and prev_kind == "dodge":
            return self._hidden()
        r = self._compile(ev, ctx)
        ctx["prev_kind"] = kind
        if r is None:
            if kind in HIDDEN_KINDS:
                return {"officialAid": None, "officialSeg": "", "officialText": "",
                        "officialFloat": "", "officialAnim": "",
                        "officialHidden": True, "officialFallback": False, "officialSrc": "hidden"}
            return {"officialAid": None, "officialSeg": "", "officialText": "",
                    "officialFloat": "", "officialAnim": "",
                    "officialHidden": False, "officialFallback": True, "officialSrc": "fallback"}
        return r

    def _multi(self, lines):
        """一条引擎事件拆成多条官方段码行（官方战报每条只描述一个属性/对象）。"""
        lines = [x for x in lines if x]
        if not lines:
            return None
        first = dict(lines[0])
        first["officialLines"] = [
            {"aid": x["officialAid"], "seg": x["officialSeg"], "text": x["officialText"],
             "float": x["officialFloat"], "anim": x["officialAnim"], "hidden": x["officialHidden"]}
            for x in lines
        ]
        return first

    def _hidden(self):
        return {"officialAid": None, "officialSeg": "", "officialText": "",
                "officialFloat": "", "officialAnim": "",
                "officialHidden": True, "officialFallback": False, "officialSrc": "hidden"}

    def _custom(self, text, ctx):
        """官方客户端本地文本行（如属性变化「【曹纯】的攻击属性降低了78.6(232.9)」，
        这类句子不在 ActionDescDict 模板里）：只做武将名【】包裹与半角括号。"""
        t = self._pretty(text, ctx)
        t = t.replace("（", "(").replace("）", ")")
        return {"officialAid": None, "officialSeg": "", "officialText": t,
                "officialFloat": "", "officialAnim": "",
                "officialHidden": False, "officialFallback": False, "officialSrc": "official"}

    def _compile(self, ev, ctx):
        t = str(ev.get("text") or "")
        kind = str(ev.get("kind") or "")
        uid = ev.get("uid")
        src_uid = ev.get("sourceUid")
        tgt_uid = ev.get("targetUid")
        slot_self = self._slot_uid(uid, ctx)
        slot_src = self._slot_uid(src_uid, ctx)
        # 记住最近的行动者，供「受到了{X}【战法】的镇静」等需要来源武将的行使用
        if kind in ("tactic", "command", "passive", "trigger") and uid is not None:
            ctx["actor_uid"] = uid

        # ---------- 开场登记（由前端 prelude 用官方 205/士气行呈现） ----------
        if kind in ("team", "unit"):
            return self._hidden()
        if kind == "morale" and "当前" not in t:
            return self._hidden()
        if kind == "stage":
            return self._hidden()
        if kind in ("troop", "trait"):
            # 兵种/兵种特性的逐条效果明细（获得【特性】+ 具体效果行）走客户端本地文本
            if ev.get("indent") or "获得【" in t:
                return self._custom(t, ctx)
            m = re.match(r"^.{0,1}?[『【]?([^』】]+?)[』】]?携带兵种特性【([^】]+)】", t)
            if m:
                return self.render(330, {1: slot_self or self._slot_name(m.group(1), ctx), 2: m.group(2)}, ctx)
            return self._hidden()
        if kind == "treasure":
            if ev.get("indent"):
                return self._custom(t, ctx)
            m = re.match(r"^.{0,1}?[『【]?([^』】]+?)[』】]?的宝物『([^』]+)』强化\+(\d+)", t)
            if m:
                return self.render(406, {1: slot_self or self._slot_name(m.group(1), ctx), 2: m.group(2)}, ctx)
            return self._hidden()
        # 指挥战法预施加行：{武将}的【战法】效果已施加
        if kind in ("command", "trigger", "buff") and "的战法" not in t and re.match(r"^.{0,1}?[『【]?[^』】]+?[』】]?的【[^】]+】效果已施加$", t):
            return self._custom(t, ctx)

        # ---------- 状态发动/施加/刷新/叠加 ----------
        m = re.match(r"^.{0,1}?[『【]?([^』】]+?)[』】]?(?:进入|处于|获得)" + r"(混乱|犹豫|暴走|怯战|洞察|规避|连击|先攻|先手|援护|分兵)状态[^（]*?（([^）]+)）$", t)
        if m and kind in ("control", "buff"):
            return self._state_gain(m.group(1), m.group(2), m.group(3), ctx, slot_self)
        # 反击/挑衅/围困/同心/免疫/无法被选为目标 等状态（部分官方仅有「效果已施加」）
        m = re.match(r"^.{0,1}?[『【]?([^』】]+?)[』】]?(?:进入|处于|获得)"
                     r"(挑衅|围困|反击|同心|无法被选为目标|无法普通攻击|无法发动主动战法|无视规避|免疫混乱|免疫暴走|免疫犹豫|免疫怯战)"
                     r"状态[^（]*?（([^）]+)）$", t)
        if m and kind in ("control", "buff"):
            state, source = m.group(2), m.group(3)
            target = slot_self or self._slot_name(m.group(1), ctx)
            actor = self._actor_slot(source, ctx)
            if state == "反击":
                return self.render(86, {1: actor, 2: self.tactic_ref(source), 3: target}, ctx)
            if state == "挑衅":
                return self.render(69, {1: actor, 2: self.tactic_ref(source), 3: target}, ctx)
            if state == "无视规避":
                return self.render(74, {1: actor, 2: self.tactic_ref(source), 3: target}, ctx)
            imm = {"免疫混乱": 341, "免疫暴走": 342, "免疫犹豫": 343, "免疫怯战": 344}
            if state in imm:
                return self.render(imm[state], {1: actor, 2: self.tactic_ref(source), 3: target}, ctx)
            return self.render(28, {1: target, 2: self._effect_label(state)}, ctx)

        # 已存在…无法叠加
        m = re.match(r"^.*?[『【]?([^』】]+?)[』】]?已存在(?:更强|同等或更强|同类)?(.+?)(?:效果)?，无法叠加$", t)
        if m:
            label = m.group(2).replace("效果", "").strip()
            return self.render(210, {1: slot_self or self._slot_name(m.group(1), ctx), 2: label}, ctx)

        # 状态/效果刷新
        m = re.match(r"^.*?[『【]?([^』】]+?)[』】]?的(.+?)状态已刷新$", t)
        if m:
            return self.render(290, {1: slot_self or self._slot_name(m.group(1), ctx), 2: m.group(2)}, ctx)
        m = re.match(r"^.*?[『【]?([^』】]+?)[』】]?的(.+?)效果已刷新$", t)
        if m:
            return self.render(290, {1: slot_self or self._slot_name(m.group(1), ctx), 2: m.group(2)}, ctx)

        # 效果已施加（特性/被动/设施等）
        m = re.match(r"^(.*?)的(.+?)效果已施加", t)
        if m and kind in ("passive", "trait", "facility", "control", "buff"):
            s = slot_self or self._slot_name(m.group(1), ctx)
            e = self._effect_label(m.group(2))
            return self.render(28, {1: s, 2: e}, ctx)

        # ---------- 设施 / 阵营 / 兵种加成 ----------
        if kind == "facility":
            return self._facility(t, ctx, slot_self)
        if kind in ("faction", "systemBonus"):
            return self._bonus(t, kind, ctx, slot_self, ev)

        # ---------- 战法发动 / 准备 / 未发动 / 发动率 ----------
        if kind in ("tactic", "chase") and "损失了" not in t:
            return self._tactic_line(t, kind, ctx, slot_self)
        if kind == "command":
            m = re.match(r"^.*?[『【]?([^』】]+?)[』】]?发动【([^】]+)】(?:（[^）]*）)?$", t)
            if m:
                return self.render(22, {1: slot_self or self._slot_name(m.group(1), ctx), 2: self.tactic_ref(m.group(2))}, ctx)
            if "损失了" not in t:
                return None
        if kind == "passive":
            m = re.match(r"^.*?[『【]?([^』】]+?)[』】]?的战法【([^】]+)】(生效|效果已施加)$", t)
            if m:
                s = slot_self or self._slot_name(m.group(1), ctx)
                if m.group(3) == "生效":
                    return self.render(21, {1: s, 2: self.tactic_ref(m.group(2))}, ctx)
                return self.render(300, {1: s, 2: self.tactic_ref(m.group(2))}, ctx)
            if "损失了" not in t:
                return None
        if kind == "trigger":
            # 官方几率行：「【目标】来自【施法者】的【战法】当前生效几率为40%」
            m = re.match(r"^.*?[『【]?([^』】]+?)[』】]?来自[『【]?([^』】]+?)[』】]?的【([^】]+)】当前生效几率为([\d.]+)%$", t)
            if m:
                tgt = self._slot_uid(tgt_uid, ctx) or self._slot_name(m.group(1), ctx)
                src = slot_self or self._slot_name(m.group(2), ctx)
                return self.render(592, {1: tgt, 2: src, 3: self.tactic_ref(m.group(3)), 4: m.group(4)}, ctx)
            # 官方执行行：「【目标】执行来自【施法者】的【战法】效果！」
            m = re.match(r"^.*?[『【]?([^』】]+?)[』】]?执行来自[『【]?([^』】]+?)[』】]?的【([^】]+)】效果！?$", t)
            if m:
                tgt = self._slot_uid(tgt_uid, ctx) or self._slot_name(m.group(1), ctx)
                src = slot_self or self._slot_name(m.group(2), ctx)
                return self.render(301, {1: tgt, 2: src, 3: self.tactic_ref(m.group(3))}, ctx)
            m = re.match(r"^.*?[『【]?([^』】]+?)[』】]?的【([^】]+)】生效几率为([\d.]+)%$", t)
            if m:
                s = slot_self or self._slot_name(m.group(1), ctx)
                return self.render(592, {1: s, 2: s, 3: self.tactic_ref(m.group(2)), 4: m.group(3)}, ctx)
            # 判定失败：「XX的【战法】对YY没有生效」
            m = re.match(r"^.*?[『【]?([^』】]+?)[』】]?的【([^】]+)】对[『【]?([^』】]+?)[』】]?没有生效", t)
            if m:
                s = slot_self or self._slot_name(m.group(1), ctx)
                tgt = self._slot_name(m.group(3), ctx) or self._slot_any(ev, m.group(3), ctx, "targetUid")
                return self.render(295, {1: s, 2: self.tactic_ref(m.group(2)), 3: tgt}, ctx)
            m = re.match(r"^.*?兵力首次低于[\d.]+%，【([^】]+)】触发$", t)
            if m:
                return self.render(277, {1: slot_self, 2: self.tactic_ref(m.group(1))}, ctx)
            if "损失了" not in t:
                return None

        # ---------- 行动 / 普攻 / 反击 / 分兵 ----------
        if kind == "action":
            m = re.match(r"^【([^】]+)】(行动开始|行动结束|无法再战)$", t)
            if m:
                s = slot_self or self._slot_name(m.group(1), ctx)
                aid = {"行动开始": 10, "行动结束": 11, "无法再战": 123}[m.group(2)]
                return self.render(aid, {1: s}, ctx)
            return None
        if kind == "attack":
            if "再次发动普通攻击" in t:
                return self.render(113, {1: slot_self}, ctx)
            m = re.match(r"^.*?[『【]?([^』】]+?)[』】]?对[『【]?([^』】]+?)[』】]?发动普通攻击$", t)
            if m:
                a = self._slot_any(ev, m.group(1), ctx) or slot_self
                b = self._slot_uid(tgt_uid, ctx) or self._slot_name(m.group(2), ctx)
                return self.render(119, {1: a, 2: b}, ctx)
            if "射程不足" in t:
                return self.render(125, {1: slot_self}, ctx)
            if "不攻" in t:
                return self.render(116, {1: slot_self}, ctx)
            return None
        if kind == "counter" and "反击" in t and "损失" not in t:
            return self.render(120, {1: slot_self}, ctx)
        if kind == "split" and "分兵" in t and "损失" not in t:
            return self.render(114, {1: slot_self}, ctx)

        # ---------- 伤害增减幅汇总（官方 624/625/626） ----------
        if kind == "dmgmod":
            m = re.match(r"^.*?[『【]?([^』】]+?)[』】]?该次造成伤害(?:共计(提高|降低)([\d.]+)%|(大幅降低))$", t)
            if m:
                actor = slot_self or self._slot_name(m.group(1), ctx)
                if m.group(4):
                    return self.render(626, {1: actor}, ctx)
                aid = 624 if m.group(2) == "提高" else 625
                return self.render(aid, {1: actor, 2: m.group(3)}, ctx)
            return None

        # ---------- 伤害（普通攻击 / 战法 / 追击 / 反击 / dot） ----------
        m = re.match(r"^.*?使.*?损失了(\d+)兵力（(\d+)）", t)
        if m and ("损失了" in t):
            amount = str(ev.get("amount", m.group(1)))
            remaining = str(ev.get("remaining", m.group(2)))
            tm = re.match(r"^.*?的(?:【([^】]+)】|(普通攻击))使", t)
            tactic = (tm.group(1) or tm.group(2)) if tm else ""
            am = re.match(r"^[『【]?([^』】]+?)[』】]?的", t)
            actor_name = am.group(1) if am else ""
            target = slot_self or ""
            actor = slot_src or self._slot_name(actor_name, ctx)
            if tactic == "普通攻击" or (not tactic and kind == "normal"):
                return self.render(121, {1: target, 2: amount, 3: remaining}, ctx)
            # 持续伤害（燃烧/恐慌/妖术）
            if tactic in ("燃烧", "恐慌", "妖术"):
                aid = {"燃烧": 242, "恐慌": 62, "妖术": 243}[tactic]
                return self.render(aid, {1: target, 2: actor, 3: self.tactic_ref(tactic), 4: amount, 5: remaining}, ctx)
            return self.render(59, {1: actor, 2: self.tactic_ref(tactic), 3: target, 4: amount, 5: remaining}, ctx)
        if "损失了" in t:
            m = re.search(r"损失了(\d+)兵力（(\d+)）", t)
            if m:
                amount = str(ev.get("amount", m.group(1)))
                remaining = str(ev.get("remaining", m.group(2)))
                tm = re.search(r"的(【[^】]+】|普通攻击)使", t)
                tactic = tm.group(1).strip("【】") if tm and tm.group(1) != "普通攻击" else ""
                am = re.match(r"^[『【]?([^』】]+?)[』】]?的", t)
                actor = slot_src or self._slot_name(am.group(1) if am else "", ctx)
                if not tactic:
                    return self.render(121, {1: slot_self, 2: amount, 3: remaining}, ctx)
                return self.render(59, {1: actor, 2: self.tactic_ref(tactic), 3: slot_self,
                                        4: amount, 5: remaining}, ctx)

        # 规避 / 伤害无效（普通攻击被规避用 211「攻击无效」，其余用 110「伤害无效」）
        if "规避" in t and ("处于规避状态" in t or "规避了" in t):
            aid = 211 if ctx.get("prev_kind") == "attack" else 110
            return self.render(aid, {1: slot_self}, ctx)
        if "受到0兵力伤害" in t:
            return self.render(110, {1: slot_self}, ctx)
        if "通过【同心】" in t and "分摊" in t:
            return self.render(382, {1: slot_self, 2: str(ev.get("amount", "")), 3: str(ev.get("remaining", ""))}, ctx)
        if "护盾吸收" in t:
            return None

        # ---------- 治疗 / 休整 / 急救 ----------
        if "恢复无效" in t or ("围困状态" in t and "无法恢复兵力" in t):
            return self._hidden()
        # 官方句式：「【施法者】【战法】的急救效果使【目标】恢复了N兵力(M)」（休整走 64，用「为」）
        m = re.match(r"^[『【]?([^』】]+?)[』】]?(?:【([^】]+)】)?的(急救|休整)效果(?:使|为)[『【]?([^』】]+?)[』】]?恢复了(\d+)兵力（(\d+)）$", t)
        if m and kind == "heal":
            src = self._slot_name(m.group(1), ctx) or slot_src
            target = self._slot_name(m.group(4), ctx) or slot_self
            aid = 63 if m.group(3) == "急救" else 64
            return self.render(aid, {1: src, 2: self.tactic_ref(m.group(2) or ""), 3: target,
                                     4: m.group(5), 5: m.group(6)}, ctx)
        m = re.match(r"^.*?使.*?恢复(\d+)兵力（(\d+)）(?:【([^】]+)】)?$", t)
        if m and kind == "heal":
            amount = str(ev.get("amount", m.group(1)))
            remaining = str(ev.get("remaining", m.group(2)))
            tactic = m.group(3) or ""
            src = slot_src if slot_src else self._slot_from_text_actor(t, ctx) or slot_self
            aid = 63 if "急救" in tactic else 64
            return self.render(aid, {1: src, 2: self.tactic_ref(tactic), 3: slot_self,
                                     4: amount, 5: remaining}, ctx)
        m = re.match(r"^.*?获得持续型急救效果", t)
        if m:
            return self.render(28, {1: slot_self, 2: "急救"}, ctx)
        m = re.match(r"^.*?获得休整效果", t)
        if m:
            return self.render(28, {1: slot_self, 2: "休整"}, ctx)
        if "已存在同等或更强的休整效果" in t:
            return self.render(210, {1: slot_self, 2: "休整"}, ctx)

        # ---------- 控制 ----------
        m = re.match(r"^.*?处于混乱状态，无法执行行动$", t)
        if m:
            return self.render(104, {1: slot_self}, ctx)
        if t.endswith("无法发动主动战法") and "获得" not in t:
            return self.render(105, {1: slot_self}, ctx)
        if t.endswith("无法普通攻击") and "获得" not in t:
            return self.render(116, {1: slot_self}, ctx)
        m = re.match(r"^.*?处于(?:犹豫状态，)?无法发动主动战法", t)
        if m:
            return self.render(105, {1: slot_self}, ctx)
        m = re.match(r"^.*?处于怯战状态，无法普通攻击", t)
        if m:
            return self.render(116, {1: slot_self}, ctx)
        m = re.match(r"^.*?处于洞察状态，免疫(.+)$", t)
        if m:
            return self.render(109, {1: slot_self, 2: m.group(1)}, ctx)
        # 洞察解除已存在的硬控（官方 ActionDescDict 无对应段码，按客户端本地文本输出）
        if "洞察状态解除了" in t and "状态" in t:
            return self._custom(t, ctx)
        m = re.match(r"^.*?免疫(混乱|暴走|犹豫|怯战)$", t)
        if m:
            aid = {"混乱": 337, "暴走": 338, "犹豫": 339, "怯战": 340}[m.group(1)]
            return self.render(aid, {1: slot_self, 2: m.group(1)}, ctx)

        # ---------- 增益 / 减益（数值类） ----------
        if kind == "buff":
            return self._buff(t, ev, ctx, slot_self)
        if kind == "morale":
            m = re.match(r"^.*?士气(提高|降低)([\d.]+)（当前([\d.]+)，", t)
            if m:
                aid = 150 if m.group(1) == "提高" else 151
                return self.render(aid, {1: "", 2: slot_self, 3: m.group(2), 4: m.group(3)}, ctx)
            return None

        # ---------- 持续伤害状态 ----------
        if kind == "dot":
            m = re.match(r"^.*?陷入(燃烧|恐慌|妖术|动摇|围困)状态", t)
            if m:
                return self.render(28, {1: slot_self, 2: m.group(1)}, ctx)
            m = re.match(r"^.*?立即引发.*?的(恐慌|燃烧|妖术|动摇)$", t)
            if m:
                return self.render(376, {1: slot_self, 2: m.group(1)}, ctx)
            m = re.match(r"^.*?的(.+?)效果被更强效果覆盖", t)
            if m:
                return self.render(210, {1: slot_self, 2: m.group(1)}, ctx)
            if "受到" in t and "伤害" in t:
                return self._hidden()
            return None
        if kind == "death" or "兵力归零，无法再战" in t:
            return self.render(123, {1: slot_self}, ctx)
        if kind == "crit":
            return self._hidden()

        # ---------- 结算 ----------
        if kind == "end":
            return self._end(t, ev, ctx)
        return None

    # ---------------- 细分编译 ----------------
    def _effect_label(self, label):
        label = (label or "").strip()
        table = {"无视兵种相克": "871", "洞察": "511", "规避": "248"}
        return table.get(label, label)

    def _slot_from_text_actor(self, text, ctx):
        m = re.match(r"^[『【]?([^』】]+?)[』】]?使", text)
        if m:
            return self._slot_name(m.group(1), ctx)
        return ""

    def _state_gain(self, target_name, state, source, ctx, slot_self):
        target = slot_self or self._slot_name(target_name, ctx)
        # 官方格式：{行动者}【{战法}】使/令 {目标} 进入…状态；无战法来源（设施）时 H1 留空
        actor = self._actor_slot(source, ctx) if source else ""
        if state in STATE_AID_GAIN:
            aid = STATE_AID_GAIN[state]
            if state == "援护":
                return self.render(68, {1: actor, 2: self.tactic_ref(source), 3: target}, ctx)
            return self.render(aid, {1: actor, 2: self.tactic_ref(source), 3: target}, ctx)
        if state == "援护":
            return self.render(68, {1: actor, 2: self.tactic_ref(source), 3: target}, ctx)
        aid = STATE_AID.get(state)
        if aid:
            return self.render(aid, {1: actor, 2: self.tactic_ref(source), 3: target}, ctx)
        return None

    def _facility(self, t, ctx, slot_self):
        if re.search(r"设施加成$", t):
            return self._hidden()
        m = re.match(r"^军机营：[『【]?([^』】]+?)[』】]?进入洞察状态", t)
        if m:
            return self.render(70, {1: "", 2: FAC_ID["军机营"], 3: slot_self or self._slot_name(m.group(1), ctx)}, ctx)
        m = re.match(r"^疾风营：[『【]?([^』】]+?)[』】]?的速度属性提高(\d+)（(\d+)）", t)
        if m:
            return self.render(34, {1: "", 2: FAC_ID["疾风营属性"], 3: slot_self or self._slot_name(m.group(1), ctx),
                                     4: m.group(2), 5: m.group(3)}, ctx)
        m = re.match(r"^尚武营：[『【]?([^』】]+?)[』】]?造成的首次伤害无视兵种相克", t)
        if m:
            return self.render(28, {1: slot_self or self._slot_name(m.group(1), ctx), 2: "871"}, ctx)
        m = re.match(r"^铁壁营：[『【]?([^』】]+?)[』】]?受到首次伤害时进入规避状态", t)
        if m:
            return self.render(73, {1: "", 2: FAC_ID["铁壁营"], 3: slot_self or self._slot_name(m.group(1), ctx)}, ctx)
        return None

    def _bonus(self, t, kind, ctx, slot_self, ev):
        side = ev.get("side") or ctx["uid_side"].get(ev.get("uid")) or "A"
        bid = "阵营加成" if kind == "faction" else "兵种加成"
        # 阵营/兵种加成总述行
        if re.search(r"获得.*?(阵营|兵种)加成", t):
            mp = re.search(r"提高([\d.]+)%", t)
            if mp:
                pct = mp.group(1)
                if "." in pct:
                    pct = pct.rstrip("0").rstrip(".")
                ctx.setdefault("bonus_pct", {})[side] = pct
            return self.render(208, {1: "", 2: bid}, ctx)
        # 属性明细行：『庞统』：攻击+7（94），防御+8（112）...
        m = re.match(r"^[『【]?([^』】]+?)[』】]?：(.+)$", t)
        if m:
            slot = slot_self or self._slot_name(m.group(1), ctx)
            parts = re.findall(r"(攻击|防御|谋略|速度)\+(\d+)（(\d+)）", m.group(2))
            if not parts:
                return None
            pct = (ctx.get("bonus_pct") or {}).get(side)
            lines = []
            for attr, val, final in parts:
                if pct is not None:
                    aid = {  # 官方百分比属性增益行
                        "攻击": 45, "防御": 46, "谋略": 47, "速度": 48,
                    }[attr]
                    lines.append(self.render(aid, {1: "", 2: bid, 3: slot,
                                                   4: pct, 5: val, 6: final}, ctx))
                else:
                    lines.append(self.render(ATTR_AID[attr], {1: "", 2: bid, 3: slot,
                                                              4: val, 5: final}, ctx))
            return self._multi(lines)
        return None

    def _tactic_line(self, t, kind, ctx, slot_self):
        m = re.match(r"^.*?的【([^】]+)】(?:当前)?发动率为([\d.]+)%$", t)
        if m:
            return self.render(591, {1: slot_self, 2: self.tactic_ref(m.group(1)), 3: m.group(2)}, ctx)
        m = re.match(r"^.*?未发动【([^】]+)】$", t)
        if m:
            return self.render(593, {1: slot_self, 2: self.tactic_ref(m.group(1))}, ctx)
        m = re.match(r"^.*?开始准备【([^】]+)】，将于第?\d+回合发动$", t)
        if m:
            return self.render(25, {1: slot_self, 2: self.tactic_ref(m.group(1))}, ctx)
        m = re.match(r"^.*?准备好的【([^】]+)】发动！$", t)
        if m:
            return self.render(22, {1: slot_self, 2: self.tactic_ref(m.group(1))}, ctx)
        m = re.match(r"^.*?发动【([^】]+)】！?$", t)
        if m:
            aid = 24 if kind == "chase" else 22
            return self.render(aid, {1: slot_self, 2: self.tactic_ref(m.group(1))}, ctx)
        m = re.match(r"^.*?处于混乱状态，?【([^】]+)】准备中断$", t)
        if m:
            return self.render(27, {1: slot_self, 2: self.tactic_ref(m.group(1))}, ctx)
        m = re.match(r"^.*?有效距离内没有目标，【([^】]+)】(?:未能生效|无法发动)$", t)
        if m:
            return self.render(126, {1: slot_self, 2: self.tactic_ref(m.group(1))}, ctx)
        if "自带战法" in t or "学习战法" in t:
            return self._hidden()
        return None

    def _buff(self, t, ev, ctx, slot_self):
        # 移除有害状态 -> 官方「镇静」行：{H1}受到了{H2}【{S3}】的镇静
        m = re.match(r"^.*?[『【]?([^』】]+?)[』】]?移除全部有害负面状态（([^）]+)）$", t)
        if m:
            target = slot_self or self._slot_name(m.group(1), ctx)
            actor = self._actor_slot(m.group(2), ctx,
                                     self._slot_uid(ctx.get("actor_uid"), ctx) or target)
            return self.render(229, {1: target, 2: actor, 3: self.tactic_ref(m.group(2))}, ctx)
        # 无来源战法的状态获得（特性/兵种等）：官方用「效果已施加」行
        m = re.match(r"^.*?获得(洞察|规避|连击|先攻|先手|援护|分兵|反击|挑衅|围困|同心|"
                     r"无法被选为目标|无法普通攻击|无法发动主动战法|无视规避)状态", t)
        if m and "（" not in t:
            return self.render(28, {1: slot_self, 2: m.group(1)}, ctx)
        # 个有益效果被移除：官方无对应模板，保留原文
        if "个有益效果被移除" in t:
            return None
        # 无视兵种相克
        if "首次伤害无视兵种相克" in t:
            return self.render(28, {1: slot_self, 2: "871"}, ctx)
        # 战法发动率提高/降低
        m = re.match(r"^.*?的战法发动率(提高|降低)([\d.]+)%?（([^），]+)", t)
        if m:
            aid = 711 if m.group(1) == "提高" else 712
            actor = self._actor_slot(m.group(3), ctx)
            return self.render(aid, {1: actor, 2: self.tactic_ref(m.group(3)), 3: slot_self, 4: m.group(2)}, ctx)
        # 造成的/受到的 X 伤害 提高/降低 N%（source）
        m = re.match(r"^.*?(受到|造成)的?(全部|攻击|策略|主动战法|普通攻击|被动战法|追击战法|activeChase|active|chase|normal|passive)?伤害(提高|降低)([\d.]+)%?(?:（([^）]+)）)?$", t)
        if m:
            table = DMG_TAKEN if m.group(1) == "受到" else DMG_DEALT
            cls = m.group(2) or "全部"
            cls = DMG_CLASS.get(cls, cls)
            aid = table.get((cls, m.group(3)))
            if not aid:
                return None
            val = m.group(4)
            if "." in val and val.endswith(".0"):
                val = val[:-2]
            actor = self._actor_slot(m.group(5), ctx) if m.group(5) else ""
            return self.render(aid, {1: actor, 2: self.tactic_ref(m.group(5) or ""), 3: slot_self, 4: val}, ctx)
        # 属性刷新（官方 30）：「【曹纯】的攻击属性降低效果被刷新了」
        m = re.match(r"^.*?[『【]?([^』】]+?)[』】]?的(攻击|防御|谋略|速度|攻城)属性(提高|降低)效果被刷新了$", t)
        if m:
            tgt = slot_self or self._slot_name(m.group(1), ctx)
            return self.render(30, {1: tgt, 2: m.group(2) + "属性" + m.group(3)}, ctx)
        # 官方属性变化行（客户端本地文本）：「【曹纯】的攻击属性降低了78.6(232.9)」
        m = re.match(r"^[『【]?[^』】]+?[』】]?的(攻击|防御|谋略|速度|攻城)属性(提高|降低)了?[\d.]+%?（-?[\d.]+）$", t)
        if m:
            return self._custom(t, ctx)
        # 属性提高/降低 N（source，可能带 % 与第N层）
        m = re.match(r"^.*?的?(攻击|防御|谋略|速度|攻城)(提高|降低)([\d.]+)(%?)（([^，）]+)", t)
        if m:
            attr, updown, val, pct, source = m.group(1), m.group(2), m.group(3), m.group(4), m.group(5)
            vnum = val[:-2] if val.endswith(".0") else val
            actor = self._actor_slot(source, ctx) if source else ""
            if pct:
                table = ({"攻击": 45, "防御": 46, "谋略": 47, "速度": 48, "攻城": 49} if updown == "提高"
                         else {"攻击": 52, "防御": 53, "谋略": 54, "速度": 55, "攻城": 56})
                return self.render(table[attr], {1: actor, 2: self.tactic_ref(source), 3: slot_self,
                                                  4: vnum, 5: "", 6: ""}, ctx)
            table = ATTR_AID if updown == "提高" else ATTR_DOWN_AID
            aid = table.get(attr)
            if aid:
                return self.render(aid, {1: actor, 2: self.tactic_ref(source), 3: slot_self,
                                         4: vnum, 5: ""}, ctx)
        # 已存在同类指挥效果，后手无效
        if "已存在同类指挥效果" in t:
            return self.render(210, {1: slot_self, 2: "指挥"}, ctx)
        return None

    def _end(self, t, ev, ctx):
        if t == "战斗结束":
            return self.render(13, {}, ctx)
        m = re.match(r"^.*?战斗后兵力为(\d+)，伤兵(\d+)$", t)
        if m:
            return self.render(224, {1: self._slot_any(ev, None, ctx), 2: m.group(1), 3: m.group(2)}, ctx)
        m = re.match(r"^.*?战斗后兵力为0，产生伤兵(\d+)$", t)
        if m:
            return self.render(224, {1: self._slot_any(ev, None, ctx), 2: "0", 3: m.group(1)}, ctx)
        m = re.match(r"^.*?因大营无法再战，溃逃(\d+)兵力（战报保留(\d+)", t)
        if m:
            return self.render(286, {1: self._slot_any(ev, None, ctx), 2: m.group(1), 3: m.group(2)}, ctx)
        if "平局" in t:
            return self.render(206, {1: "3"}, ctx)
        if "获胜" in t:
            winner = ev.get("winner")
            if winner == "B":
                return self.render(207, {}, ctx)
            return self._hidden()
        return None


def build_renderer(asset_dir=None):
    return OfficialTextRenderer(asset_dir)


def _cover_tag(kind, text):
    """设施行与其对应的通用增益行做同名去重：返回 (uid, tag) 的 tag 部分。"""
    t = text or ""
    if kind == "facility":
        if "洞察状态" in t:
            return "洞察"
        if "规避状态" in t:
            return "规避"
        if "无视兵种相克" in t:
            return "无视相克"
        return None
    if kind == "buff" and "（" not in t:
        if re.search(r"获得(洞察|规避)状态", t):
            return "洞察" if "洞察" in t else "规避"
        if "首次伤害无视兵种相克" in t:
            return "无视相克"
    return None


def annotate_log(log, units, renderer=None):
    """给 ref_result['log'] 的每条 entry 附加官方渲染字段，返回统计。"""
    r = renderer or build_renderer()
    ctx = r.bind(units)
    stats = {"total": 0, "official": 0, "fallback": 0, "hidden": 0, "aids": set(), "fallbacks": []}
    blocks = list(log or [])
    entries = [e for b in blocks for e in (b.get("entries") or [])]
    # 预扫：设施已经给出的效果行（洞察/规避/无视相克），对应通用 buff 行不再重复出字
    fac_keys = set()
    for e in entries:
        k = e.get("kind")
        tag = _cover_tag(k, e.get("text"))
        if k == "facility" and tag:
            fac_keys.add((e.get("uid"), tag))
    for e in entries:
        stats["total"] += 1
        k = e.get("kind")
        tag = _cover_tag(k, e.get("text"))
        if k == "buff" and tag and (e.get("uid"), tag) in fac_keys:
            e.update(r._hidden())
            e["officialSrc"] = "hidden"
            stats["hidden"] += 1
            continue
        out = r.compile_entry(e, ctx)
        e.update(out)
        if out["officialHidden"]:
            stats["hidden"] += 1
        elif out["officialFallback"]:
            stats["fallback"] += 1
            if len(stats["fallbacks"]) < 30:
                stats["fallbacks"].append((k, (e.get("text") or "")[:60]))
        else:
            stats["official"] += 1
            for ln in out.get("officialLines") or [{"aid": out.get("officialAid")}]:
                if ln.get("aid") is not None:
                    stats["aids"].add(ln["aid"])
    stats["aids"] = sorted(stats["aids"])
    return stats
