/* 战斗引擎 · 纯前端无依赖 */
(function (root) {
  'use strict';
  const DATA = root.STZB_DATA;
  const STZB = root.STZB = root.STZB || {};
  if (!DATA) throw new Error('STZB_DATA 未加载');

  /* 数据清洗：个别战法的阶段被解析成了自相矛盾的时间窗
     （例如「前3回合……第4回合起……」被合成 window{maxRound:3,minRound:4}），
     inWindow 会永远返回 false，导致这类战法「发动了但完全不生效」。
     这里把它们拆成「只带上限」和「只带下限」两个阶段，效果照常执行。 */
  (function normalizeWindows() {
    if (!Array.isArray(DATA.tactics)) return;
    let fixed = 0;
    for (const t of DATA.tactics) {
      if (!Array.isArray(t.phases)) continue;
      const out = [];
      let changed = false;
      for (const p of t.phases) {
        const w = p.window;
        if (w && w.maxRound != null && w.minRound != null && w.maxRound < w.minRound) {
          changed = true;
          const a = Object.assign({}, p, { window: Object.assign({}, w, { minRound: undefined }) });
          const b = Object.assign({}, p, { window: Object.assign({}, w, { maxRound: undefined }) });
          out.push(a, b);
        } else {
          out.push(p);
        }
      }
      if (changed) { t.phases = out; fixed++; }
    }
    if (fixed) {
      try { console.log('[engine] 已修正 ' + fixed + ' 个战法的矛盾时间窗'); } catch (e) { /* 忽略 */ }
    }
  })();

  /* ---------------- 可配置规则（L1 全局常量 / L2 战法覆盖） ----------------
     后台「战斗规则」页签把配置写入 /local-api/rules，前端/桥接层注入到
     window.STZB_RULES（稀疏覆盖，点分路径）与 window.STZB_TACTIC_OVERRIDES
     （{战法ID: {字段路径: 值}}）。未配置时与 DEFAULT_RULES 完全一致。 */
  const DEFAULT_RULES = {
    battle: { maxRounds: 8, moraleBase: 100, moraleK: 0.006 },
    dmg: {
      physTroopK: 373, physTroopBase: 7700,
      stratTroopK: 178, stratTroopBase: 6459,
      mainK: 300, mainBase: 3500,
      physRandomMin: 0.30, physRandomSteps: 10, physRandomStep: 0.01,
      shakeAttrCoef: 0.4,
      stratAttrCoef: 0.5, stratDotAttrCoef: 0.25,
      dotTroopDiv: 3, intelThreshold: 50,
      rateRoundBias: 0.1
    },
    tacticLevel: { max: 10, minRatio: 0.5 },
    trigger: { hpThresholds: [0.9, 0.8, 0.7, 0.6], togetherShareRatio: 0.15, maxDamageChain: 6 }
  };
  function cloneJson(o) { return JSON.parse(JSON.stringify(o)); }
  const RULES = cloneJson(DEFAULT_RULES);
  function setPathForce(obj, path, value) {
    const parts = String(path || '').replace(/\[(\d+)\]/g, '.$1').split('.').filter(s => s !== '');
    if (!parts.length) return;
    let cur = obj;
    for (let i = 0; i < parts.length - 1; i++) {
      const k = parts[i];
      if (Array.isArray(cur)) {
        if (!/^\d+$/.test(k) || Number(k) >= cur.length) return;
      }
      if (cur[k] == null || typeof cur[k] !== 'object') {
        cur[k] = /^\d+$/.test(parts[i + 1]) ? [] : {};
      }
      cur = cur[k];
    }
    const last = parts[parts.length - 1];
    if (Array.isArray(cur) && (!/^\d+$/.test(last) || Number(last) >= cur.length)) return;
    cur[last] = value;
  }
  function syncRules(raw) {
    const fresh = cloneJson(DEFAULT_RULES);
    for (const k of Object.keys(raw || {})) {
      const v = raw[k];
      if (v === undefined) continue;
      setPathForce(fresh, k, (v !== null && typeof v === 'object') ? cloneJson(v) : v);
    }
    for (const g of Object.keys(RULES)) {
      const dst = RULES[g], src = fresh[g];
      for (const k of Object.keys(dst)) delete dst[k];
      Object.assign(dst, src);
    }
  }
  function moraleMultOf(m) {
    return 1 + (toNum(m, RULES.battle.moraleBase) - RULES.battle.moraleBase) * RULES.battle.moraleK;
  }
  /* L2 战法覆盖：快照原始阶段数据，按 {路径: 值} 覆盖，恢复默认时还原 */
  const BASE_TACTIC = {};
  (function snapshotTactics() {
    for (const t of (DATA.tactics || [])) BASE_TACTIC[String(t.id)] = JSON.stringify(t);
  })();
  const OVERRIDE_PATH_RE = /^(probability\.(min|max)|prepare|phases\.\d+\.(on|chance|duration|threshold|window\.(minRound|maxRound))|phases\.\d+\.effects\.\d+\.[A-Za-z_][A-Za-z0-9_]*)$/;
  let _ovApplied = [];
  function syncTactics(ovRaw) {
    const ov = (ovRaw && typeof ovRaw === 'object') ? ovRaw : {};
    const keys = Object.keys(ov);
    const touched = new Set(_ovApplied.concat(keys));
    if (!touched.size) return;
    const indexById = {};
    (DATA.tactics || []).forEach((t, i) => { indexById[String(t.id)] = i; });
    for (const id of touched) {
      const idx = indexById[id];
      if (idx === undefined) continue;
      const baseStr = BASE_TACTIC[id];
      if (!baseStr) continue;
      const patch = ov[id];
      if (!patch || typeof patch !== 'object' || !Object.keys(patch).length) {
        DATA.tactics[idx] = JSON.parse(baseStr);
        continue;
      }
      const clone = JSON.parse(baseStr);
      for (const path of Object.keys(patch)) {
        if (!OVERRIDE_PATH_RE.test(path)) continue;
        const v = patch[path];
        if (v !== null && typeof v !== 'number' && typeof v !== 'string') continue;
        setPathForce(clone, path, v);
      }
      DATA.tactics[idx] = clone;
    }
    _ovApplied = keys;
  }
  let _cfgSig = null;
  function syncConfig(force) {
    const rawRules = (root && root.STZB_RULES) || {};
    const rawOv = (root && root.STZB_TACTIC_OVERRIDES) || {};
    let sig;
    try { sig = JSON.stringify(rawRules) + '|' + JSON.stringify(rawOv); } catch (e) { sig = ''; }
    if (!force && sig === _cfgSig) return;
    _cfgSig = sig;
    syncRules(rawRules);
    syncTactics(rawOv);
  }
  syncConfig(true);

  const POS_KEYS = ['front', 'mid', 'rear'];
  const ROUND_START_COMMANDS = ['匠心不竭', '帝临回光', '节镇关东'];
  const POS_NAMES = { front: '前锋', mid: '中军', rear: '大营' };
  const POS_ALIAS = { 前锋: 0, 中军: 1, 大营: 2, front: 0, mid: 1, rear: 2, 0: 0, 1: 1, 2: 2 };
  const STAT_KEYS = ['attack', 'def', 'ruse', 'speed', 'siege'];
  const STAT_NAMES = { attack: '攻击', def: '防御', ruse: '谋略', speed: '速度', siege: '攻城' };
  const HARD_CONTROLS = ['chaos', 'fear', 'hesitate', 'berserk', 'taunt'];
  const CONTROL_NAMES = { chaos: '混乱', fear: '怯战', hesitate: '犹豫', berserk: '暴走', taunt: '挑衅', noheal: '围困', silence: '沉默' };
  /* 星级换算：quality 4-SR=5星、3-R=4星、2-UC=3星（与 catalog_hero.star 一致） */
  function heroStar(hero) {
    const q = hero && hero.quality ? String(hero.quality) : '';
    if (q === '4-SR') return 5;
    if (q === '3-R') return 4;
    if (q === '2-UC') return 3;
    return 0;
  }
  const STATE_NAMES = { insight: '洞察', evade: '规避', combo: '连击', first: '先手', counter: '反击', split: '分兵', guard: '援护', immuneFear: '免疫怯战', ignoreEvade: '无视规避', noNormalAttack: '无法普通攻击', noActive: '无法发动主动战法', untargetable: '无法被选为目标', together: '同心', repeatCast: '连发', stratShare: '分摊' };
  const NEGATIVE_STATES = ['noNormalAttack', 'noActive'];
  const DOT_NAMES = { panic: '恐慌', burn: '燃烧', poison: '妖术', shake: '动摇', extra: '策略反噬' };
  const DOT_COND_TEXT = { normal: '发动或受到普通攻击', damaged: '每次受到伤害', statDebuff: '被施加属性下降效果' };
  const KIND_NAMES = { normal: '普通攻击', active: '主动战法', chase: '追击战法', command: '指挥战法', passive: '被动战法', dot: '持续伤害', counter: '反击', split: '分兵' };

  const TROOP_TABLE = [
    [0, 0.05], [500, 0.37], [1000, 0.65], [2000, 1.10], [3500, 1.50],
    [5000, 1.75], [7000, 2.00], [8000, 2.08], [10000, 2.20], [11000, 2.25]
  ];

  function mulberry32(seed) {
    let a = seed >>> 0;
    return function () {
      a |= 0; a = a + 0x6D2B79F5 | 0;
      let t = Math.imul(a ^ a >>> 15, 1 | a);
      t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t;
      return ((t ^ t >>> 14) >>> 0) / 4294967296;
    };
  }
  function roundHalf(x) { return Math.floor(x + 0.5); }
  function clamp(v, a, b) { return v < a ? a : v > b ? b : v; }
  /* 官方百分比显示不带多余的 .0（如「40%」「100%」「42.4%」） */
  function pct(v) {
    const x = Math.round(v * 1000) / 10;
    return (Number.isInteger(x) ? String(x) : x.toFixed(1)) + '%';
  }
  function signPct(v) { return (v >= 0 ? '+' : '') + pct(v); }
  function toNum(v, d) { const n = Number(v); return Number.isFinite(n) ? n : (d === undefined ? 0 : d); }
  function shuffleSelf(arr, rng) {
    for (let i = arr.length - 1; i > 0; i--) {
      const j = Math.floor(rng() * (i + 1));
      const t = arr[i]; arr[i] = arr[j]; arr[j] = t;
    }
    return arr;
  }
  function sample(arr, n, rng) {
    const copy = arr.slice();
    shuffleSelf(copy, rng);
    return copy.slice(0, Math.max(0, n));
  }
  function weightedCount(rng, min, max) {
    if (min === max) return min;
    if (min === 1 && max === 2) return rng() < 0.6 ? 1 : 2;
    if (min === 2 && max === 3) return rng() < 0.7 ? 2 : 3;
    if (min === 2 && max === 4) { const r = rng(); return r < 0.5 ? 2 : r < 0.85 ? 3 : 4; }
    return min + Math.floor(rng() * (max - min + 1));
  }
  function troopMultiplier(troops) {
    const t = Math.max(0, troops);
    if (t <= TROOP_TABLE[0][0]) return TROOP_TABLE[0][1];
    for (let i = 1; i < TROOP_TABLE.length; i++) {
      if (t <= TROOP_TABLE[i][0]) {
        const [x0, y0] = TROOP_TABLE[i - 1], [x1, y1] = TROOP_TABLE[i];
        return y0 + (y1 - y0) * (t - x0) / (x1 - x0);
      }
    }
    return Math.min(2.5, 2.25 + (t - 11000) / 10000 * 0.2);
  }
  /* ---------------- 伤害公式口径（2026-12-28） ----------------
     物理伤害 = 兵力基础伤害 + 攻击基础伤害 + 主要伤害
       兵力基础 = 373×兵力/(7700+兵力)（动摇 ×1/3）
       攻击基础 = 攻击属性 × 随机数(0.30~0.39) × 伤害率 × 最大(10%, 1+Σ增减伤)（动摇用 0.4）
       主要伤害 = 300×兵力/(3500+兵力) × 伤害率 × 最大(10%, 1+Σ增减伤) × 攻防差影响
       攻防差 = 攻击属性 − 目标防御×(1−Σ无视防御)；影响 = 差≥0 ? 3−500/(250+差) : 100/(100−差)
     策略伤害 = 兵力基础伤害 + 谋略基础伤害 + 主要伤害
       兵力基础 = 178×兵力/(6459+兵力)（燃烧/恐慌/妖术 ×1/3）
       谋略基础 = 谋略属性 × 0.5 × 最大(10%, 1+Σ增减伤) × 目标谋略影响（燃烧/恐慌/妖术用 0.25）
       主要伤害 = 300×兵力/(3500+兵力) × 伤害率 × 最大(10%, 1+Σ增减伤) × 目标谋略影响
       目标谋略' = 目标谋略×(1−Σ无视谋略)；影响 = 谋略'≥50 ? 1−[75−9375/(75+谋略')]/100 : 1
     伤害率 = 基础伤害率 + 伤害率增长率×(对应属性−80)，最终按 1% 取整（八舍九入） */
  const DMG_FORMULA = RULES.dmg;
  /* 伤害率按 1% 取整，规则「八舍九入」：小数部分不足 0.9% 舍去，达到 0.9% 进 1% */
  function roundRate1(rate) {
    const r = Number(rate);
    if (!Number.isFinite(r) || r <= 0) return 0;
    return Math.floor(r * 100 + RULES.dmg.rateRoundBias + 1e-9) / 100;
  }
  function findHero(key) {
    if (key === undefined || key === null) return null;
    return DATA.heroes.find(h => h.id === key) ||
      DATA.heroes.find(h => h.uniqueName === key) ||
      DATA.heroes.find(h => h.name === key) || null;
  }
  function findTactic(key) {
    if (key === undefined || key === null) return null;
    return DATA.tactics.find(t => t.id === key) ||
      DATA.tactics.find(t => t.name === key) || null;
  }
  /* 百家战法预设：按 preset.params 的 path 覆盖克隆对象的数值（绝不改 DATA.tactics 原对象） */
  function setPathValue(obj, path, value) {
    const parts = String(path || '').replace(/\[(\d+)\]/g, '.$1').split('.').filter(s => s !== '');
    if (!parts.length) return;
    let cur = obj;
    for (let i = 0; i < parts.length - 1; i++) {
      if (cur == null) return;
      cur = cur[parts[i]];
    }
    const last = parts[parts.length - 1];
    if (cur != null && last in cur) cur[last] = value;
  }
  function applyTacticPreset(base, ov) {
    if (!base || !ov || typeof ov !== 'object') return base;
    const schema = (base.preset && base.preset.params) || [];
    let clone = null;
    for (const p of schema) {
      if (!p || !p.key || !(p.key in ov)) continue;
      const v = Number(ov[p.key]);
      if (!Number.isFinite(v)) continue;
      if (!clone) clone = JSON.parse(JSON.stringify(base));
      const val = clamp(v, p.min != null ? Number(p.min) : -Infinity, p.max != null ? Number(p.max) : Infinity);
      setPathValue(clone, p.path, val);
    }
    return clone || base;
  }
  /* 战法等级复刻：源数据同时给了 1 级和满级两套数值。
   * 实测 642 个战法的两级描述，比例固定为 1 级 50% → 满级 100%；
   * 只有带「受XX影响」的数值和百分比会缩放，固定属性点数（如三军夺帅 +10 攻击）不随等级变化。 */
  const LEVEL_SCALED_FIELDS = ['rate', 'rateAlt', 'heal', 'chance', 'extraTargetChance'];
  function tacticLevelMax() { return Math.max(1, Math.floor(RULES.tacticLevel.max)); }
  function tacticLevelRatio(lv) {
    const mx = tacticLevelMax();
    const n = toNum(lv, mx);
    return clamp((n - 1) / Math.max(1e-9, mx - 1), 0, 1);
  }
  function tacticAtLevel(t, lv) {
    const r = tacticLevelRatio(lv);
    if (r >= 1) return t;
    const minRatio = clamp(RULES.tacticLevel.minRatio, 0, 1);
    const num = minRatio + (1 - minRatio) * r;
    const cache = t._byLevel || (t._byLevel = {});
    const rounded = Math.round(r * 1000);
    if (cache[rounded]) return cache[rounded];
    const p = t.probability;
    const eff = p ? p.min + (p.max - p.min) * r : p;
    const out = Object.assign({}, t, {
      probability: p ? { min: eff, max: eff, raw: p.raw } : p,
      phases: (t.phases || []).map(ph => {
        const nph = Object.assign({}, ph, {
          effects: (ph.effects || []).map(e => {
            const clone = Object.assign({}, e);
            for (const k of LEVEL_SCALED_FIELDS) if (typeof clone[k] === 'number') clone[k] = clone[k] * num;
            // mod 的 value 是增减伤百分比；stat 的 value 只在受属性影响或显式 lvScale 时随等级走
            if (typeof clone.value === 'number' &&
              (clone.t === 'mod' || clone.lvScale || (clone.growth && Number(clone.growth) !== 0))) clone.value = clone.value * num;
            return clone;
          })
        });
        // 阶段级几率默认不随等级缩放；显式 chanceLv 的阶段（如青丘媚祸）1 级为满级的一半
        if (ph.chanceLv) {
          if (typeof ph.chance === 'number') nph.chance = ph.chance * num;
          if (typeof ph.chanceGrowth === 'number') nph.chanceGrowth = ph.chanceGrowth * num;
        }
        return nph;
      })
    });
    delete out._byLevel;
    cache[rounded] = out;
    return out;
  }
  /* 战法主伤害类型：宝物第四词条里「造成攻击/策略伤害的武将」靠这个判定 */
  function tacticDamageKind(t) {
    for (const ph of (t.phases || [])) {
      for (const e of (ph.effects || [])) {
        if (e.t === 'damage' && (e.dmg === 'phys' || e.dmg === 'strat')) return e.dmg;
        if (e.t === 'sideBranch') return e.dmg === 'phys' ? 'phys' : 'strat';
        /* 随机发动子战法（如【光武中兴】→落雷/落石/绝水遏敌）：按子战法的伤害类型归类 */
        if (e.t === 'castTactic' && Array.isArray(e.names) && e.names.length) {
          const kinds = e.names.map(n => {
            const et = (DATA.tactics || []).find(x => x.name === n);
            return et ? tacticDamageKind(et) : null;
          }).filter(Boolean);
          if (kinds.length && kinds.every(k => k === kinds[0])) return kinds[0];
        }
      }
    }
    return null;
  }

  /* 第四词条 29 条里只有纯发动率加成的几条口径明确，先按档位数值接入战斗；
   * 属性、增减伤、概率控制类词条语义未确认，仍只展示不计入。 */
  const FOURTH_APPLIED = {
    机敏: { scope: 'main' },
    奔袭: { scope: 'chase' },
    熟虑: { scope: 'prepare' },
    筹算: { scope: 'main', dmg: 'strat' },
    英勇: { scope: 'main', dmg: 'phys' },
    善谋: { scope: 'main', dmg: 'phys', rounds: [4, 6] }
  };
  function fourthAffixEffects(name, value) {
    const v = toNum(value, 0) / 100;
    const base = FOURTH_APPLIED[String(name || '')];
    if (!(v > 0) || !base) return [];
    return [{ t: 'activation', scope: base.scope, value: v, dmg: base.dmg || null, rounds: base.rounds || null }];
  }

  function findTreasure(key) {
    if (key === undefined || key === null) return null;
    return DATA.treasures.find(t => t.id === key) ||
      DATA.treasures.find(t => t.name === key) || null;
  }
  function findTroop(name) {
    if (!name) return null;
    return DATA.advancedTroops.find(t => t.name === name) || null;
  }
  function findTrait(name) {
    if (!name) return null;
    return DATA.generalTraits.find(t => t.name === name) || null;
  }
  function systemName(sys) {
    const s = DATA.systems[sys];
    return s ? s.name : (sys || '未知');
  }

  class Battle {
    constructor(config) {
      this.config = config || {};
      syncConfig();
      this.seed = this.config.seed == null ? (Date.now() >>> 0) : (this.config.seed >>> 0);
      this.rng = mulberry32(this.seed);
      this.maxRounds = this.config.maxRounds || RULES.battle.maxRounds;
      this.terrain = this.config.terrain || this.config.mode || 'field';
      this.round = 0;
      this.actionSeq = 0;
      this.over = false;
      this.winner = null;
      this.units = [];
      this.byUid = {};
      this.teams = {};
      this.triggers = [];
      this.preparing = [];
      /* 全队共享计数（如【七擒七纵】我军共享前7次规避/抵御次数）：key = 施法者uid:战法id */
      this.sharedCounters = {};
      this.log = [];
      this.block = null;
      this.damageSerial = 0;
      this._uid = 0;
      this.init();
    }

    /* ---------------- 初始化 ---------------- */
    init() {
      this.startBlock('prep', '准备回合');
      for (const side of ['A', 'B']) {
        const cfg = side === 'A' ? this.config.attacker : this.config.defender;
        if (!cfg || !Array.isArray(cfg.heroes)) throw new Error((side === 'A' ? '攻方' : '守方') + '阵容为空');
        const team = {
          side, name: cfg.name || (side === 'A' ? '攻方' : '守方'),
          morale: cfg.morale == null ? RULES.battle.moraleBase : toNum(cfg.morale, RULES.battle.moraleBase),
          facilities: cfg.facilities || [], heroes: [],
          faction: null, factionCount: 0, factionPct: 0,
          system: null, systemCount: 0, systemPct: 0,
          initialTroops: 0, totalDamage: 0, totalHeal: 0
        };
        this.teams[side] = team;
        cfg.heroes.slice(0, 3).forEach((hc, idx) => {
          const u = this.createUnit(side, team, hc, idx);
          team.heroes.push(u);
          this.units.push(u);
          this.byUid[u.uid] = u;
          team.initialTroops += u.initialTroops;
        });
        const rear = team.heroes.find(u => u.posIndex === 2) || team.heroes[team.heroes.length - 1];
        team.rear = rear;
        team.keyUid = rear ? rear.uid : null;
      }
      this.prepComposition();
      this.applyFacilities();
      this.applyTeamBonuses();
      this.applyStaticUnitBonuses();
      this.applyTreasures();
      this.applyPrepPassivesAndCommands();
      this.registerTriggers();
      this.prepFinalStats();
      this.startBlock('prepDone', '准备完毕');
      this.msg('双方阵容集结完毕，战斗即将开始。', 'system');
    }

    createUnit(side, team, hc, idx) {
      const hero = findHero(hc.heroId != null ? hc.heroId : hc.hero);
      if (!hero) throw new Error('找不到武将：' + (hc.heroId || hc.hero));
      const level = clamp(toNum(hc.level, 40), 1, 50);
      const usedPos = team.heroes.map(u => u.posIndex);
      let posIndex = POS_ALIAS[hc.position] !== undefined ? POS_ALIAS[hc.position] : idx;
      if (usedPos.includes(posIndex)) {
        for (let i = 0; i < 3; i++) if (!usedPos.includes(i)) { posIndex = i; break; }
      }
      posIndex = clamp(posIndex, 0, 2);
      const alloc = hc.alloc || {};
      const core = {};
      for (const k of STAT_KEYS) {
        const base = toNum(hero[k], 0);
        const grow = toNum(hero[k === 'attack' ? 'attGrow' : k === 'def' ? 'defGrow' : k === 'ruse' ? 'ruseGrow' : k === 'speed' ? 'speedGrow' : 'siegeGrow'], 0);
        core[k] = roundHalf(base + grow * (level - 1) + toNum(alloc[k], 0));
      }
      // 副将（百家战法绑定）：主将最终四维/攻城 = 80% 主将 + 30% 副将（副将等级同步、不计加点/进阶）
      let deputyHero = null;
      if (hc.deputyHeroId != null) {
        const dh = findHero(hc.deputyHeroId);
        if (dh && Number(dh.id) !== Number(hero.id)) {
          deputyHero = dh;
          for (const k of STAT_KEYS) {
            const dg = toNum(dh[k === 'attack' ? 'attGrow' : k === 'def' ? 'defGrow' : k === 'ruse' ? 'ruseGrow' : k === 'speed' ? 'speedGrow' : 'siegeGrow'], 0);
            const dep = toNum(dh[k], 0) + dg * (level - 1);
            core[k] = roundHalf(core[k] * 0.8 + dep * 0.3);
          }
        }
      }
      const troopName = hc.troopType || hc.advancedTroop || '';
      const troopDef = findTroop(troopName);
      const heroSystem = hero.system || '步';
      const system = troopDef ? troopDef.system : heroSystem;
      const traitNames = (hc.traits || []).slice(0, 2);
      const traitDefs = traitNames.map(n => findTrait(n)).filter(Boolean);
      const tactics = [];
      const lvMap = hc.tacticLevels || {};
      const presetMap = (hc.tacticPresets && typeof hc.tacticPresets === 'object') ? hc.tacticPresets : {};
      const addTactic = (key, source, lv) => {
        const baseRaw = findTactic(key);
        if (!baseRaw) return;
        const ov = presetMap[baseRaw.id] || presetMap[String(baseRaw.id)];
        const base = ov ? applyTacticPreset(baseRaw, ov) : baseRaw;
        if (tactics.some(x => x.tactic.id === base.id)) return;
        const level = lv != null ? lv : lvMap[base.id];
        tactics.push({ tactic: tacticAtLevel(base, level), source, lvl: Math.round(toNum(level, tacticLevelMax())) });
      };
      addTactic(hero.tacticId, 'main', hc.mainTacticLevel);
      (hc.tacticIds || []).slice(0, 2).forEach((id, i) => addTactic(id, 'slot' + (i + 1)));
      if (hc.tacticId != null) addTactic(hc.tacticId, 'main', hc.mainTacticLevel);
      const mainEntry = tactics.find(x => x.source === 'main');
      const mainDamageType = mainEntry ? tacticDamageKind(mainEntry.tactic) : null;
      const initialTroops = Math.max(1, Math.floor(toNum(hc.troops, 10000)));
      let baseDistance = toNum(hero.distance, 1);
      if (troopDef && troopDef.static && troopDef.static.distance) baseDistance += troopDef.static.distance;
      const unit = {
        uid: side + (this._uid++),
        side, team, idx, posIndex, posKey: POS_KEYS[posIndex], posName: POS_NAMES[POS_KEYS[posIndex]],
        hero, level, coreStats: core,
        deputyHero,
        stats: Object.assign({}, core),
        permFlat: { attack: 0, def: 0, ruse: 0, speed: 0, siege: 0 },
        permPct: { attack: 0, def: 0, ruse: 0, speed: 0, siege: 0 },
        baseDistance, distance: baseDistance,
        tacticRange: 0,
        tactics, traitNames, traitDefs,
        mainDamageType,
        troopName: troopDef ? troopDef.name : systemName(heroSystem),
        troopDef, system,
        treasure: null,
        troops: initialTroops, initialTroops, wounded: 0, maxTroops: initialTroops,
        dead: false, deathRound: null,
        mods: [], statMods: [], controls: [], dots: [], states: [], restHeals: [], hotHeals: [],
        shields: [], pierces: [], rangeMods: [], dotBoosts: [], activationMods: [], prepareMods: [],
        recastMods: [], _flags: {},
        critRate: 0, critDamageBonus: 0,
        preparing: [],
        specials: new Set(troopDef && troopDef.special ? troopDef.special : []),
        traitspecial: new Set(traitDefs.reduce((a, t) => a.concat(t.special || []), [])),
        hpTriggered: {},
        actedRound: 0,
        pendingActions: [], pendingControls: [],
        scatterUsed: false,
        morale: team.morale,
        config: hc,
        statsCount: { dealt: 0, taken: 0, healed: 0, kills: 0, normalAttacks: 0, tactics: 0, dodges: 0, crits: 0, dotDamage: 0 },
        tacticStats: {},
        _turnDamage: 0, _lastDamage: 0, _lastElem: null
      };
      unit.statesSpecial = unit.specials;
      return unit;
    }

    /* ---------------- 日志 ---------------- */
    startBlock(kind, title, round) {
      this.block = { kind, title, round: round == null ? this.round : round, entries: [] };
      this.log.push(this.block);
    }
    ensureBlock() { if (!this.block) this.startBlock('prep', '准备回合'); }
    entry(kind, text, extra) {
      this.ensureBlock();
      const e = Object.assign({ kind, text }, extra || {});
      this.block.entries.push(e);
      return e;
    }
    msg(text, kind, extra) { return this.entry(kind || 'text', text, extra); }
    unitName(u) { return '『' + u.hero.name + '』'; }
    sideName(u) { return u.side === 'A' ? this.teams.A.name : this.teams.B.name; }
    tacticName(t) { return t ? '【' + t.name + '】' : ''; }
    isAlive(u) { return u && !u.dead && u.troops > 0; }

    /* ---------------- 阵容与准备 ---------------- */
    prepComposition() {
      this.stageMark('阵容加载');
      for (const side of ['A', 'B']) {
        const team = this.teams[side];
        this.entry('team', `${team.name}阵容（士气 ${team.morale}）`, { side });
        const order = team.heroes.slice().sort((a, b) => b.posIndex - a.posIndex);
        for (const u of order) {
          const fac = u.hero.country || '无';
          const sys = systemName(u.system);
          this.entry('unit', `（${u.posName}）${this.unitName(u)}${u.level}级，兵力${u.initialTroops}｜${fac}·${sys}｜攻击${u.coreStats.attack} 防御${u.coreStats.def} 谋略${u.coreStats.ruse} 速度${u.coreStats.speed} 距离${u.baseDistance}`, { side, uid: u.uid });
        }
        const moraleMult = moraleMultOf(team.morale);
        if (team.morale !== RULES.battle.moraleBase) {
          this.entry('morale', `${team.name}士气为${team.morale}，战法发动率与效果生效几率${moraleMult >= 1 ? '增幅' : '衰减'}为${pct(Math.abs(moraleMult - 1))}（变为原几率的${pct(moraleMult)}）`, { side, moraleInfo: { morale: team.morale, mult: moraleMult } });
        }
        for (const u of order) {
          if (u.troopDef) this.entry('troop', `${this.unitName(u)}兵种为${u.troopDef.name}（${systemName(u.system)}）${u.troopDef.desc ? '：' + u.troopDef.desc : ''}`, { side, uid: u.uid });
          for (const t of u.tactics) this.entry('tactic', `${this.unitName(u)}${t.source === 'main' ? '自带' : '学习'}战法【${t.tactic.name}】（${kindName(t.tactic.kind)}，发动率${t.tactic.probability ? pct(t.tactic.probability.max) : '—'}）`, { side, uid: u.uid });
        }
      }
      const lineA = this.actionPreview('A');
      const lineB = this.actionPreview('B');
      this.entry('order', `预计行动顺序：${lineA.concat(lineB).join(' → ')}`, {});
    }
    actionPreview(side) {
      return this.teams[side].heroes.slice().sort((a, b) => b.stats.speed - a.stats.speed).map(u => this.unitName(u));
    }
    applyFacilities() {
      this.stageMark('设施加载');
      for (const side of ['A', 'B']) {
        const team = this.teams[side];
        if (!team.facilities.length) continue;
        this.entry('facility', `${team.name}设施加成`, { side });
        const living = team.heroes.slice();
        for (const fid of team.facilities) {
          const def = DATA.facilities.find(f => f.id === fid);
          if (!def) continue;
          if (fid === 'jijun') {
            const u = this.pick(living);
            if (u) {
              this.addState(u, 'insight', 1, { source: '军机营', silent: false });
              this.entry('facility', `军机营：${this.unitName(u)}进入洞察状态，持续1回合`, { side, uid: u.uid });
            }
          } else if (fid === 'jifeng') {
            for (const u of living) {
              u.permFlat.speed += 10;
              this.entry('facility', `疾风营：${this.unitName(u)}的速度属性提高10（${this.recalcStats(u).speed}）`, { side, uid: u.uid });
            }
          } else if (fid === 'shangwu') {
            const u = this.pick(living);
            if (u) { u.ignoreRestraintOnce = true; this.entry('facility', `尚武营：${this.unitName(u)}造成的首次伤害无视兵种相克`, { side, uid: u.uid }); }
          } else if (fid === 'tiebi') {
            const u = this.pick(living);
            if (u) { this.addState(u, 'evade', 1, { stacks: 1, source: '铁壁营' }); this.entry('facility', `铁壁营：${this.unitName(u)}受到首次伤害时进入规避状态`, { side, uid: u.uid }); }
          }
        }
      }
    }
    stageMark(title) { this.entry('stage', title, {}); }
    /* 准备阶段加载顺序：先攻方后守方，同方内按行动顺序（速度、站位） */
    prepSideOrder() {
      const ord = this.actionOrder();
      return ['A', 'B'].flatMap(s => ord.filter(u => u.side === s));
    }
    /* 伤害/属性增减去向的官方化文本片段：taken/dealt + dtype → 伤害类别 */
    prepDmgLabels(dtype) {
      const map = { all: ['攻击', '策略攻击'], phys: ['攻击'], strat: ['策略攻击'], normal: ['普通攻击'], chase: ['追击战法'], active: ['主动战法'], passive: ['被动战法'] };
      return map[dtype || 'all'] || ['全部'];
    }
    prepEffectLines(unit, tag, mods, opts) {
      const lines = [];
      const uname = this.unitName(unit);
      for (const m of mods || []) {
        const verb = m.value >= 0 ? '提高' : '降低';
        const v = pct(Math.abs(m.value));
        const cond = [];
        if (m.terrain === 'garrison') cond.push('驻守时');
        else if (m.terrain === 'field') cond.push('野外战斗时');
        else if (m.terrain === 'city') cond.push('城池/要塞内');
        if (m.minRound != null) cond.push(`第${m.minRound}回合起`);
        if (m.maxRound != null) cond.push(`前${m.maxRound}回合`);
        if (m.fromSystem) cond.push(`受到${m.fromSystem}兵`);
        if (m.fromSystems) cond.push(`受到${m.fromSystems.join('、')}兵`);
        if (m.vsSystem) cond.push(`对${m.vsSystem}兵`);
        if (m.vsPos) cond.push(`对敌方${m.vsPos.map(x => ({ front: '前锋', mid: '中军', rear: '大营' }[x] || x)).join('、')}`);
        const condTxt = cond.length ? `（${cond.join('，')}）` : '';
        for (const nm of this.prepDmgLabels(m.dtype)) {
          if (m.side === 'taken') lines.push(`${uname}${tag}使${uname}受到${nm}伤害${verb}${v}${condTxt}`);
          else if (m.side === 'dealt') lines.push(`${uname}${tag}使${uname}造成的${nm}伤害${verb}${v}${condTxt}`);
        }
      }
      return lines;
    }
    applyTeamBonuses() {
      /* 官方兵种加成：同兵系 2 人 +5%、3 人 +10%，仅加成该兵系对应的两项属性；器械无兵种加成。
         与阵营加成一样，以核心面板（等级成长 + 自由属性点，不含宝物/兵种固有属性）为基数独立相加。
         加载顺序：先攻守双方阵营加成，再攻守双方兵种加成。 */
      const SYSTEM_BONUS_ATTRS = { '步': ['attack', 'def'], '骑': ['attack', 'speed'], '弓': ['def', 'speed'] };
      this.stageMark('阵营加载');
      for (const side of ['A', 'B']) {
        const team = this.teams[side];
        const cCount = {};
        for (const u of team.heroes) cCount[u.hero.country] = (cCount[u.hero.country] || 0) + 1;
        let bestC = null, bestCC = 0;
        for (const k in cCount) if (cCount[k] > bestCC) { bestCC = cCount[k]; bestC = k; }
        if (bestCC >= 2) {
          const p = bestCC === 3 ? 0.10 : 0.08;
          team.faction = bestC; team.factionCount = bestCC; team.factionPct = p;
          this.entry('faction', `${team.name}获得${bestC}阵营加成：${bestC}阵营武将攻击、防御、谋略、速度提高${pct(p)}（${bestCC === 3 ? '三' : '两'}名同阵营）`, { side });
          for (const u of team.heroes) {
            if (u.hero.country !== bestC) continue;
            const parts = [];
            for (const k of ['attack', 'def', 'ruse', 'speed']) {
              const add = u.coreStats[k] * p;
              u.permPct[k] += p;
              parts.push(`${STAT_NAMES[k]}+${roundHalf(add)}（${roundHalf(u.coreStats[k] + add)}）`);
            }
            this.entry('faction', `${this.unitName(u)}：${parts.join('，')}`, { side, uid: u.uid });
          }
        }
      }
      this.stageMark('兵种加载');
      for (const side of ['A', 'B']) {
        const team = this.teams[side];
        const sCount = {};
        for (const u of team.heroes) sCount[u.system] = (sCount[u.system] || 0) + 1;
        let bestS = null, bestSC = 0;
        for (const k in sCount) if (sCount[k] > bestSC) { bestSC = sCount[k]; bestS = k; }
        const bonusAttrs = SYSTEM_BONUS_ATTRS[bestS];
        if (bestSC >= 2 && bonusAttrs) {
          const p = bestSC === 3 ? 0.10 : 0.05;
          team.system = bestS; team.systemCount = bestSC; team.systemPct = p;
          const attrTxt = bonusAttrs.map(k => STAT_NAMES[k]).join('、');
          this.entry('systemBonus', `${team.name}获得${systemName(bestS)}兵种加成：${systemName(bestS)}武将${attrTxt}提高${pct(p)}（${bestSC === 3 ? '三' : '两'}名同兵种）`, { side });
          for (const u of team.heroes) {
            if (u.system !== bestS) continue;
            const parts = [];
            for (const k of bonusAttrs) {
              const add = u.coreStats[k] * p;
              u.permPct[k] += p;
              parts.push(`${STAT_NAMES[k]}+${roundHalf(add)}（${roundHalf(u.coreStats[k] + add)}）`);
            }
            this.entry('systemBonus', `${this.unitName(u)}：${parts.join('，')}`, { side, uid: u.uid });
          }
        }
      }
    }
    applyStaticUnitBonuses() {
      const ordered = this.prepSideOrder();
      /* 兵种：高级兵种的兵种基础属性（如重步兵【披甲】【负重】）先于兵种特性加载 */
      for (const u of ordered) {
        if (!u.troopDef) continue;
        const st = u.troopDef.static || {};
        for (const k of STAT_KEYS) if (st[k]) u.permFlat[k] += st[k];
        for (const m of u.troopDef.mods || []) {
          this.addMod(u, {
            side: m.side, dtype: m.dtype, value: m.value, duration: 99,
            sourceName: u.troopDef.name, sourceKind: 'troop', terrain: m.terrain,
            vsSystem: m.vsSystem, fromSystem: m.fromSystem, fromSystems: m.fromSystems,
            vsPos: m.vsPos, vsMostTroops: m.vsMostTroops, minRound: m.minRound, maxRound: m.maxRound,
            condition: m.condition, exceptFire: m.exceptFire
          }, { silent: true });
        }
        this.applyTroopSpecial(u);
        this.recalcStats(u);
        for (const ex of (u.troopDef.exclusive || [])) {
          this.entry('troop', `${this.unitName(u)}获得【${ex.name}】`, { side: u.side, uid: u.uid });
          for (const line of this.troopExclusiveLines(u, ex)) this.entry('troop', line, { side: u.side, uid: u.uid, indent: 1 });
        }
      }
      /* 兵种特性加载：先攻方后守方，先输出「获得【特性】」，再逐条输出具体效果 */
      this.stageMark('兵种特性加载');
      for (const u of ordered) {
        for (const tr of u.traitDefs) {
          for (const m of tr.mods || []) {
            this.addMod(u, {
              side: m.side, dtype: m.dtype, value: m.value, duration: 99,
              sourceName: tr.name, sourceKind: 'trait', terrain: m.terrain,
              vsSystem: m.vsSystem, fromSystem: m.fromSystem, fromSystems: m.fromSystems,
              vsPos: m.vsPos, vsMostTroops: m.vsMostTroops, minRound: m.minRound, maxRound: m.maxRound,
              condition: m.condition, exceptFire: m.exceptFire
            }, { silent: true });
          }
          this.entry('trait', `${this.unitName(u)}获得【${tr.name}】`, { side: u.side, uid: u.uid });
          let lines = this.prepEffectLines(u, `【${tr.name}】`, tr.mods);
          const ownSpecial = (tr.special || []).some(x => ['blade', 'geLi', 'gallop'].indexOf(x) >= 0);
          if (!lines.length && !ownSpecial && tr.desc) lines = [`${this.unitName(u)}【${tr.name}】${tr.desc}`];
          for (const line of lines) this.entry('trait', line, { side: u.side, uid: u.uid, indent: 1 });
          this.applyTraitSpecial(u, tr);
        }
      }
      const order = this.actionOrder();
      this.entry('speed', `准备阶段速度排序：${order.map(u => this.unitName(u) + '（' + u.stats.speed + '）').join(' → ')}`, {});
    }
    /* 高级兵种基础属性的具体效果行（desc 形如「受到的主动战法伤害降低12%」「战斗中速度属性降低15」） */
    troopExclusiveLines(u, ex) {
      const uname = this.unitName(u);
      const desc = String(ex.desc || '');
      const m = /^(?:战斗中)?(.+?属性)(降低|提高)(\d+(?:\.\d+)?)$/.exec(desc);
      if (m) {
        const key = { '攻击属性': 'attack', '防御属性': 'def', '谋略属性': 'ruse', '速度属性': 'speed', '攻城属性': 'siege' }[m[1]];
        const total = key && u.stats[key] != null ? roundHalf(u.stats[key]) : null;
        return [`${uname}【${ex.name}】的效果使${uname}的${m[1]}${m[2]}了${m[3]}${total == null ? '' : `(${total})`}`];
      }
      if (desc.startsWith('受到')) return [`${uname}【${ex.name}】使${uname}${desc}`];
      return [`${uname}【${ex.name}】${desc}`];
    }
    applyTroopSpecial(u) {
      const sp = u.specials;
      if (sp.has('heavyCavalry')) {
        this.addState(u, 'counter', 2, { rate: 0.75, source: '重骑兵' });
        this.entry('troop', `${this.unitName(u)}【重骑兵】前两回合获得反击（伤害率75%）`, { side: u.side, uid: u.uid });
      }
      if (sp.has('lightCavalry')) {
        this.addMod(u, { side: 'dealt', dtype: 'all', value: 0.12, duration: 3, charges: 4, sourceName: '轻骑兵', sourceKind: 'troop' }, { silent: true });
        this.entry('troop', `${this.unitName(u)}【轻骑兵】造成的前四次伤害提高12%`, { side: u.side, uid: u.uid });
      }
      if (sp.has('ironCavalry')) {
        this.addMod(u, { side: 'taken', dtype: 'all', value: -0.25, duration: 99, condition: 'controlled', sourceName: '铁骑兵', sourceKind: 'troop' }, { silent: true });
        this.entry('troop', `${this.unitName(u)}【铁骑兵】处于控制状态时受到伤害降低25%`, { side: u.side, uid: u.uid });
      }
      if (sp.has('longBow')) {
        this.addState(u, 'first', 2, { source: '长弓兵' });
        this.entry('troop', `${this.unitName(u)}【长弓兵】前2回合获得先手，攻击距离+1`, { side: u.side, uid: u.uid });
      }
      if (sp.has('whiteDeathSoldier')) {
        this.addState(u, 'first', 2, { source: '白衣死士' });
        this.addMod(u, { side: 'taken', dtype: 'all', value: -0.15, duration: 99, sourceName: '白衣死士', sourceKind: 'troop' }, { silent: true });
        this.addMod(u, { side: 'taken', dtype: 'all', value: -0.9, duration: 99, charges: 1, sourceName: '白衣死士·首伤', sourceKind: 'troop' }, { silent: true });
        this.entry('troop', `${this.unitName(u)}【白衣死士】前两回合优先行动，受到全部伤害降低15%，首次受伤大幅降低（-90%），克制弓兵且不受兵种克制`, { side: u.side, uid: u.uid });
      }
      if (sp.has('heavyInfantry')) {
        this.entry('troop', `${this.unitName(u)}【重步兵】每回合行动前额外减伤8%`, { side: u.side, uid: u.uid });
      }
      if (sp.has('vineArmor')) {
        this.entry('troop', `${this.unitName(u)}【藤甲兵】受到火攻/燃烧时暴走2回合`, { side: u.side, uid: u.uid });
      }
      if (systemOf(u) === '步' && u.troopDef && u.troopDef.name === '蛮兵') {
        this.addMod(u, { side: 'dealt', dtype: 'all', value: -0.08, duration: 99, terrain: 'city', sourceName: '蛮兵', sourceKind: 'troop' }, { silent: true });
      }
      u.distance = u.baseDistance + this.sumRangeMods(u);
    }
    applyTraitSpecial(u, tr) {
      if (tr.special && tr.special.includes('blade')) {
        const count = u.tactics.filter(t => t.tactic.kind !== 'active').length;
        u.permFlat.attack += 22 * count;
        this.entry('trait', `${this.unitName(u)}【利刃】携带${count}个非主动战法，攻击+${22 * count}`, { side: u.side, uid: u.uid, indent: 1 });
      }
      if (tr.special && tr.special.includes('geLi')) {
        const add = { front: { def: 24 }, mid: { def: 10, ruse: 10 }, rear: { def: 6, ruse: 6, attack: 6 } }[u.posKey] || {};
        for (const k in add) u.permFlat[k] += add[k];
        const txt = Object.keys(add).map(k => STAT_NAMES[k] + '+' + add[k]).join('，');
        this.entry('trait', `${this.unitName(u)}【地利】位于${u.posName}，${txt}`, { side: u.side, uid: u.uid, indent: 1 });
      }
      if (tr.special && tr.special.includes('gallop')) {
        this.addState(u, 'first', 3, { source: '疾行' });
        this.entry('trait', `${this.unitName(u)}【疾行】战斗前3回合获得先手`, { side: u.side, uid: u.uid, indent: 1 });
      }
      if (tr.special && tr.special.includes('straightShot')) u.straightShot = true;
      if (tr.special && tr.special.includes('scatter')) u.scatterTrait = true;
    }
    applyTreasures() {
      this.stageMark('宝物效果加载');
      for (const u of this.prepSideOrder()) {
        const tr = findTreasure(u.config.treasureId != null ? u.config.treasureId : u.config.treasure);
        if (!tr) continue;
        u.treasure = tr;
        const level = clamp(Math.round(toNum(u.config.treasureLevel, 10)), 0, 10);
        const affixes = (Array.isArray(tr.affixEffects) && tr.affixEffects.length) ? tr.affixEffects : [tr.effects || []];
        const names = tr.skillNames || [];
        const descs = tr.skillDescs || [];
        const highPoints = Math.max(0, level - 5);
        const upgrades = Array.isArray(u.config.treasureUpgrades) ? u.config.treasureUpgrades : [];
        let firstExtra = 0, secondExtra = 0;
        for (let i = 0; i < highPoints; i++) {
          const dir = upgrades[i] === 'first' || affixes.length < 2 ? 'first' : 'second';
          if (dir === 'first') firstExtra++; else secondExtra++;
        }
        const firstBonus = Math.min(level, 5) + firstExtra;
        const secondBonus = secondExtra;
        const activeAffixes = [];
        activeAffixes.push({ slot: 1, name: names[0] || '第一词条', desc: descs[0] || '', mult: 1 + firstBonus, effects: affixes[0] || [] });
        if (affixes[1]) activeAffixes.push({ slot: 2, name: names[1] || '第二词条', desc: descs[1] || '', mult: 1 + secondBonus, effects: affixes[1] });
        if (level >= 10 && affixes[2]) activeAffixes.push({ slot: 3, name: names[2] || '第三词条', desc: descs[2] || '', mult: 1, effects: affixes[2] });
        let fourth = null;
        if (level >= 10 && u.config.treasureFourth != null) {
          const fourthPool = DATA.treasureFourthPool || DATA.treasureAffixes || [];
          fourth = fourthPool.find(a => a.id === Number(u.config.treasureFourth)) || null;
          if (fourth) {
            const columns = (DATA.treasureAffixTiers && DATA.treasureAffixTiers.columns) || [];
            let tierIdx = columns.indexOf(u.config.treasureFourthTier);
            if (tierIdx < 0 || !fourth.values || fourth.values[tierIdx] == null) {
              tierIdx = -1;
              for (let i = (fourth.values || []).length - 1; i >= 0; i--) {
                if (fourth.values[i] != null) { tierIdx = i; break; }
              }
            }
            const tierLabel = tierIdx >= 0 ? String(columns[tierIdx]).replace(/[（(].*?[)）]/g, '') : '';
            const tierValue = tierIdx >= 0 ? fourth.values[tierIdx] : null;
            const valueTxt = tierValue == null ? '' : `，${tierLabel} ${tierValue}${fourth.suffix || ''}`;
            activeAffixes.push({ slot: 4, name: fourth.name, desc: (fourth.desc || '') + valueTxt, mult: 1,
              effects: (fourth.effects || []).concat(fourthAffixEffects(fourth.name, tierValue)) });
          }
        }
        const bonusTxt = [];
        if (firstBonus) bonusTxt.push(`第一条+${firstBonus * 100}%`);
        if (secondBonus) bonusTxt.push(`第二条+${secondBonus * 100}%`);
        this.entry('treasure', `${this.unitName(u)}的宝物『${tr.name}』强化+${level}${bonusTxt.length ? '（' + bonusTxt.join('，') + '）' : ''}`, { side: u.side, uid: u.uid });
        for (const aff of activeAffixes) {
          const scaleTxt = aff.mult !== 1 ? `，效果×${aff.mult.toFixed(1)}` : '';
          const descTxt = aff.desc || (aff.slot === 4 ? '（暂无详细数值，不计入战斗效果）' : '');
          this.entry('treasure', `${this.unitName(u)}第${aff.slot}词条【${aff.name}】${descTxt}${scaleTxt}`, { side: u.side, uid: u.uid });
        }
        if (level < 10) {
          const pending = [];
          if (affixes[2]) pending.push('第三词条');
          if (u.config.treasureFourth != null) pending.push('第四词条');
          if (pending.length) this.entry('treasure', `${this.unitName(u)}的宝物『${tr.name}』强化+${level}，${pending.join('、')}需强化至10级生效`, { side: u.side, uid: u.uid });
        }
        const pendingStat = [];
        for (const aff of activeAffixes) {
          const sourceName = '宝物·' + tr.name + '·' + aff.name;
          for (const e of aff.effects || []) {
            if (e.t === 'stat') {
              if (e.maxHeroCost && toNum(u.hero.cost, 0) > e.maxHeroCost) continue;
              const val = toNum(e.value, 0) * aff.mult;
              if (e.mode === 'pct') {
                u.permPct[e.stat] += val;
                pendingStat.push({ stat: e.stat, mode: 'pct', pctVal: val });
              } else {
                u.permFlat[e.stat] += val;
                pendingStat.push({ stat: e.stat, mode: 'flat', val: val });
              }
            } else if (e.t === 'mod') {
              const mv = toNum(e.value, 0) * aff.mult;
              this.addMod(u, {
                side: e.side, dtype: e.dtype || 'all', value: mv, duration: 99,
                sourceName: sourceName, sourceKind: 'treasure', condition: e.condition,
                mainTacticOnly: e.mainTacticOnly, charges: e.charges,
                perDistance: e.perDistance ? e.perDistance * aff.mult : 0,
                minRound: e.minRound, maxRound: e.maxRound,
                dmgType: e.dmgType, vsLeastTroops: e.vsLeastTroops
              }, { silent: true });
              if (e.side === 'taken') {
                const label = ({ all: '全部', phys: '攻击', strat: '策略攻击', normal: '普通攻击', chase: '追击战法', active: '主动战法', passive: '被动战法' })[e.dtype || 'all'] || '全部';
                this.entry('treasure', `${this.unitName(u)}受到${label}伤害${mv >= 0 ? '提高' : '降低'}${pct(Math.abs(mv))}`, { side: u.side, uid: u.uid, indent: 1 });
              } else if (e.side === 'dealt') {
                const label = ({ all: '全部', phys: '攻击', strat: '策略攻击', normal: '普通攻击', chase: '追击战法', active: '主动战法', passive: '被动战法' })[e.dtype || 'all'] || '全部';
                this.entry('treasure', `${this.unitName(u)}造成的${label}伤害${mv >= 0 ? '提高' : '降低'}${pct(Math.abs(mv))}`, { side: u.side, uid: u.uid, indent: 1 });
              }
            } else if (e.t === 'range') {
              const rv = Math.round(toNum(e.value, 0) * aff.mult);
              this.addRangeMod(u, { key: e.key || 'distance', value: rv, duration: 99, sourceName: sourceName });
              this.entry('treasure', `${this.unitName(u)}的攻击距离提高${rv}`, { side: u.side, uid: u.uid, indent: 1 });
            } else if (e.t === 'pierce') {
              u.pierces.push({ defPct: (e.defPct || 0) * aff.mult, resPct: (e.resPct || 0) * aff.mult, duration: 99, sourceName: sourceName });
            } else if (e.t === 'dotBoost') {
              u.dotBoosts.push({ value: toNum(e.value, 0) * aff.mult, duration: 99, sourceName: sourceName });
            } else if (e.t === 'activation') {
              const val = toNum(e.value, 0) * aff.mult;
              u.activationMods.push({ value: val, scope: e.scope || 'all', duration: 99, sourceName, dmg: e.dmg || null, rounds: e.rounds || null, charges: null });
              this.entry('treasure', `${this.unitName(u)}的【${aff.name}】限定战法发动率提高${pct(val)}`, { side: u.side, uid: u.uid, indent: 1 });
            } else if (e.t === 'guard') {
              const rear = this.teams[u.side] && this.teams[u.side].rear;
              const t = rear && this.isAlive(rear) ? rear : null;
              if (t) {
                this.addState(t, 'guard', e.duration == null ? 2 : e.duration, { protectNames: [u.hero.name], sourceName: sourceName });
                this.entry('treasure', `${this.unitName(t)}被${this.unitName(u)}援护中`, { side: t.side, uid: t.uid, indent: 1 });
              }
            }
          }
        }
        if (pendingStat.length) {
          this.recalcStats(u);
          for (const ps of pendingStat) {
            const total = roundHalf(u.stats[ps.stat] || 0);
            if (ps.mode === 'pct') {
              const delta = roundHalf((u.coreStats[ps.stat] || 0) * ps.pctVal);
              this.entry('treasure', `${this.unitName(u)}的${STAT_NAMES[ps.stat]}属性提高了${pct(ps.pctVal)}(${delta})(${total})`, { side: u.side, uid: u.uid, indent: 1 });
            } else {
              this.entry('treasure', `${this.unitName(u)}的${STAT_NAMES[ps.stat]}属性提高了${roundHalf(ps.val)}(${total})`, { side: u.side, uid: u.uid, indent: 1 });
            }
          }
        }
        u.treasureInfo = {
          id: tr.id, name: tr.name, quality: tr.quality, level: level,
          firstBonus: firstBonus, secondBonus: secondBonus,
          fourth: fourth ? { id: fourth.id, name: fourth.name, desc: fourth.desc } : null,
          affixes: activeAffixes.map(a => ({ slot: a.slot, name: a.name, desc: a.desc, mult: a.mult }))
        };
        const crit = /(?:暴击率|暴击几率)(?:提高|提升)?\s*([\d.]+)\s*%/.exec(tr.skillDesc || '');
        if (crit) u.critRate = Math.min(0.5, u.critRate + parseFloat(crit[1]) / 100);
        const critD = /暴击伤害(?:提高|提升)\s*([\d.]+)\s*%/.exec(tr.skillDesc || '');
        if (critD) u.critDamageBonus += parseFloat(critD[1]) / 100;
      }
      for (const u of this.units) this.recalcStats(u);
    }
    applyPrepPassivesAndCommands() {
      const sorted = this.prepSideOrder();
      /* 一类指挥战法的「战前指定目标」：准备阶段选定的目标集合固定整场，不随之后受伤/随机重新抽人。
         同一战法多个阶段共用同一次锁定结果（例如相同目标范围的效果阶段），只抽取一次。
         必须在执行 prep 阶段之前完成，这样 prep 阶段自身也作用于锁定目标。 */
      for (const u of sorted) for (const t of u.tactics) {
        t.lockedTargets = null;
        /* 二类指挥实时选目标，不锁定战前目标 */
        if (this.cmdClassOf(t.tactic) === 2) continue;
        const lockPhase = t.tactic.phases.find(p => p.lockTargets);
        if (!lockPhase) continue;
        const locked = this.resolveTargets(u, lockPhase.lockTarget || lockPhase.target || {}, { defaultDistance: this.tacticDistance(u, t.tactic) });
        t.lockedTargets = locked;
        if (locked.length) {
          this.entry('command', `${this.unitName(u)}的${this.tacticName(t.tactic)}战前指定目标：${locked.map(x => this.unitName(x)).join('、')}`, { side: u.side, uid: u.uid });
        }
      }
      this.stageMark('被动战法加载');
      for (const u of sorted) {
        for (const t of u.tactics) {
          if (t.tactic.kind !== 'passive') continue;
          const stat = this.tacticStatOf(u, t.tactic.id);
          const prep = t.tactic.phases.filter(p => p.on === 'prep');
          /* 只有准备回合实际施加了 prep 效果的被动记 1 次；纯触发型被动由战斗中每次生效累计 */
          if (prep.length) stat.casts = Math.max(1, stat.casts);
          if (prep.length) {
            this.entry('passive', `${this.unitName(u)}的战法${this.tacticName(t.tactic)}生效`, { side: u.side, uid: u.uid });
            for (const p of prep) this.executePhase(u, t, p, { kind: 'passive', prepOnly: true });
          }
        }
      }
      for (const u of sorted) {
        for (const t of u.tactics) {
          if (t.tactic.kind !== 'passive') continue;
          const hasTrigger = t.tactic.phases.some(p => p.on !== 'prep' && p.on !== 'activate');
          if (hasTrigger) this.entry('passive', `${this.unitName(u)}的战法${this.tacticName(t.tactic)}效果已施加`, { side: u.side, uid: u.uid });
        }
      }
      const commands = [];
      this.stageMark('指挥战法加载');
      for (const u of sorted) for (const t of u.tactics) if (t.tactic.kind === 'command') commands.push({ u, t });
      const isType2 = (t) => this.cmdClassOf(t) === 2;
      for (const { u, t } of commands) {
        const stat = this.tacticStatOf(u, t.tactic.id);
        const prep = t.tactic.phases.filter(p => p.on === 'prep');
        /* 有 prep 阶段（准备回合已实际发动并施加效果）记 1 次；纯战斗中生效的指挥（如【举贤决机】）
           不预设 1 次，由战斗中每次实际生效按次数累计 */
        if (prep.length) stat.casts = Math.max(1, stat.casts);
        if (isType2(t.tactic)) {
          this.entry('command', `${this.unitName(u)}发动${this.tacticName(t.tactic)}（二类指挥，动态结算）`, { side: u.side, uid: u.uid });
          this.entry('command', `${this.unitName(u)}的${this.tacticName(t.tactic)}效果已施加`, { side: u.side, uid: u.uid });
          this.announcePreparedAuras(u, t);
          continue;
        }
        this.entry('command', `${this.unitName(u)}发动${this.tacticName(t.tactic)}`, { side: u.side, uid: u.uid });
        this.entry('command', `${this.unitName(u)}的${this.tacticName(t.tactic)}效果已施加`, { side: u.side, uid: u.uid });
        for (const p of prep) this.executePhase(u, t, p, { kind: 'command', prepOnly: true, forceTargets: p.lockTargets && t.lockedTargets && t.lockedTargets.length ? t.lockedTargets.slice() : undefined });
        this.announcePreparedAuras(u, t);
      }
      // 主动/追击战法中的战前效果（少见，按描述执行）
      for (const u of sorted) for (const t of u.tactics) {
        if (t.tactic.kind === 'active' || t.tactic.kind === 'chase') {
          const prep = t.tactic.phases.filter(x => x.on === 'prep');
          if (prep.length) {
            const stat = this.tacticStatOf(u, t.tactic.id);
            stat.casts = Math.max(1, stat.casts);
          }
          for (const p of prep) this.executePhase(u, t, p, { kind: t.tactic.kind, prepOnly: true });
        }
      }
      for (const u of this.units) this.recalcStats(u);
    }
    /* 准备回合：战法给武将「加持」的非立即生效效果（每回合按几率触发、或之后回合才生效的状态，
       如【其疾如风】每回合70%概率连击）按官方格式补一条「XX的{效果}(预备)效果已施加」；
       立即生效并持续的状态则补「XX的{效果}效果已施加」。只预告目标可确定的全体/自身，
       随机抽选的群体（如战必断金随机2人）不在此预告。 */
    announcePreparedAuras(u, t) {
      const tac = t && t.tactic;
      if (!tac || !(tac.phases || []).length) return;
      for (const p of tac.phases) {
        if (p.on === 'prep' || p.on === 'activate') continue;
        const target = p.target || {};
        const effects = p.effects || [];
        if (!effects.length) continue;
        let label = null;
        for (const eff of effects) {
          if (eff.target && (eff.target.side === 'eventTarget' || eff.target.side === 'phaseTarget')) continue;
          if (eff.t === 'state') { label = STATE_NAMES[eff.state] || eff.state; break; }
          if (eff.t === 'control') { label = CONTROL_NAMES[eff.control] || eff.control; break; }
        }
        if (!label) continue;
        let targets = null;
        if (target.side === 'self' || (target.selfOnly && target.mode === 'single')) targets = [u];
        else if (target.side === 'ally' && target.mode === 'all' && !target.excludeSelf) targets = this.livingTeam(u.side);
        else if (target.side === 'enemy' && target.mode === 'all') targets = this.livingEnemies(u.side);
        if (!targets || !targets.length) continue;
        const delayed = p.chance != null || !!p.chanceRamp || p.on !== 'roundStart' || (p.window && toNum(p.window.minRound, 0) > 1);
        const suffix = delayed ? '(预备)' : '';
        for (const x of targets) {
          this.entry('buff', `${this.unitName(x)}的${label}${suffix}效果已施加`, { side: x.side, uid: x.uid });
        }
      }
    }
    /* 指挥战法分类：一类 = 准备回合锁定数值/目标，携带者阵亡后已生效效果继续；
       二类 = 战斗中实时计算，携带者阵亡后不再产生新效果。
       以数据层 commandClass 字段为准（1/2），缺省时按是否含 prep 阶段兜底。 */
    cmdClassOf(tactic) {
      if (!tactic || tactic.kind !== 'command') return 0;
      if (tactic.commandClass === 1 || tactic.commandClass === 2) return tactic.commandClass;
      const hasPrep = (tactic.phases || []).some(p => p.on === 'prep');
      return hasPrep ? 1 : 2;
    }
    /* 官方机制：属于「回合开始」统一结算的一类指挥（持续伤害/伤害结算型） */
    roundPhaseRoute(t, p) {
      /* 数据层显式指定路由优先（如【垒实迎击】每回合开始援护、跨阶段沿用锁定目标等） */
      if (p.roundRoute) return p.roundRoute;
      if (p.on !== 'roundStart' || p.windowFromActivation) return null;
      const kind = t.tactic.kind;
      if (kind === 'command') {
        /* 二类指挥的「每回合」阶段：拥有者自己行动前实时结算，阵亡即停 */
        if (this.cmdClassOf(t.tactic) === 2) return 'selfAction';
        const pt0 = p.target || {};
        /* 沿用战前锁定目标的阶段需要整组结算，不能按对象拆开 */
        if (pt0.side === 'lockedAlly') return 'roundStart';
        /* 敌方目标的一类指挥回合阶段（战必断金/措手不及/明其虚实等）：必须回合开始统一抽选目标并结算。
           若按每个敌方行动前逐人判定，群体「2个目标」会退化成敌方3人各判一次（最多怯战三人）。 */
        if (pt0.side === 'enemy') return 'roundStart';
        const desc = (t.tactic.rawDesc || '') + ' ' + (p.raw || '');
        const forced = ROUND_START_COMMANDS.indexOf(t.tactic.name) >= 0;
        const hasDamage = (p.effects || []).some(e => e.t === 'damage');
        if (forced || hasDamage || desc.indexOf('回合开始') >= 0) return 'roundStart';
        /* 阶段目标与效果目标不一致（如附加给其他友军的群体效果）的，维持原回合开始统一结算 */
        const pt = p.target || {};
        const simple = (p.effects || []).every(e => !e.target || e.target === pt || JSON.stringify(e.target) === JSON.stringify(pt) || e.target.side === 'phaseTarget');
        return simple ? 'targetAction' : 'roundStart';
      }
      /* 被动战法在接触前生效、整场持续；主动战法只在自身行动时发动。
         它们的「每回合…」阶段都应在该武将自己的行动前（准备流程）结算。 */
      return 'selfAction';
    }
    registerTriggers() {
      this.triggers = [];
      for (const u of this.units) for (const t of u.tactics) {
        t.tactic.phases.forEach((p, pi) => {
          if (p.on === 'prep' || p.on === 'activate') return;
          if (p.on === 'sharedExhaust') return; /* 共享计数耗尽时由 triggerSharedExhaust 直接结算，不注册为触发器 */
          if (p.windowFromActivation) return;
          const trig = { unit: u, tactic: t, phase: p, on: p.on, key: t.tactic.id + ':' + pi, left: p.charges == null ? null : toNum(p.charges, 1) };
          const route = this.roundPhaseRoute(t, p);
          if (route) {
            trig.route = route;
            /* 一类指挥在施法者阵亡后仍应生效；二类指挥阵亡即停（不设 allowDeadOwner） */
            if (this.cmdClassOf(t.tactic) === 1 && (route === 'targetAction' || route === 'roundStart')) trig.allowDeadOwner = true;
          }
          this.triggers.push(trig);
        });
      }
    }
    prepFinalStats() {
      for (const side of ['A', 'B']) {
        const team = this.teams[side];
        this.entry('final', `${team.name}最终属性：`, { side });
        for (const u of team.heroes.slice().sort((a, b) => b.posIndex - a.posIndex)) {
          this.recalcStats(u);
          this.entry('final', `（${u.posName}）${this.unitName(u)}攻击${u.stats.attack} 防御${u.stats.def} 谋略${u.stats.ruse} 速度${u.stats.speed} 距离${u.distance} 兵力${u.initialTroops}`, { side, uid: u.uid });
        }
      }
    }

    /* ---------------- 属性与状态 ---------------- */
    recalcStats(u) {
      const st = {};
      for (const k of STAT_KEYS) {
        /* 属性增减：不区分指挥/主动/追击/被动，同一属性同一方向只取生效值最高的一份（可叠加的按层求和）。
           固定值与百分比仍分别取最高后再合计。 */
        const groupMap = new Map();
        for (const m of u.statMods) {
          if (m.stat !== k) continue;
          if (m.duration === 0) continue;
          const mode = m.mode === 'pct' ? 'pct' : 'flat';
          const sign = m.value >= 0 ? '+' : '-';
          const srcId = m.tacticId != null ? ('t:' + m.tacticId) : ('s:' + (m.sourceName || m.battleKey || m.conflict || ''));
          const gk = mode + '|' + sign + '|' + srcId + '|' + (m.stackable ? 'S' : 'F');
          let g = groupMap.get(gk);
          if (!g) { g = { mode, sign, stackable: !!m.stackable, sum: 0, maxVal: 0, maxAbs: -1 }; groupMap.set(gk, g); }
          if (m.stackable) g.sum += m.value;
          else if (Math.abs(m.value) > g.maxAbs) { g.maxAbs = Math.abs(m.value); g.maxVal = m.value; }
        }
        const winners = new Map();
        for (const g of groupMap.values()) {
          const total = g.stackable ? g.sum : g.maxVal;
          if (!total) continue;
          const bk = g.mode + '|' + g.sign;
          const cur = winners.get(bk);
          if (!cur || Math.abs(total) > Math.abs(cur)) winners.set(bk, total);
        }
        let flatSum = 0, pctSum = 0;
        for (const [bk, val] of winners) {
          if (bk.startsWith('pct|')) pctSum += val; else flatSum += val;
        }
        let v = u.coreStats[k] + (u.permFlat[k] || 0) + (u.permPct[k] || 0) * u.coreStats[k] + flatSum + pctSum * u.coreStats[k];
        /* 属性下限为 0，不会出现负属性 */
        st[k] = Math.max(0, roundHalf(v));
      }
      u.stats = st;
      u.distance = Math.max(0, u.baseDistance + this.sumRangeMods(u));
      return st;
    }
    sumRangeMods(u) {
      let sum = 0;
      for (const r of u.rangeMods) if (r.key === 'distance' && r.duration !== 0) sum += r.value;
      return sum;
    }
    tacticDistance(u, tactic) {
      let d = toNum(tactic.distance, 0);
      // 追击战法的战法距离常为「--」，实际按「普通攻击后」触发，沿用自身攻击距离
      if (!(d > 0) && tactic && tactic.kind === 'chase') d = u.distance;
      for (const r of u.rangeMods) if (r.key === 'tacticDistance' && r.duration !== 0) d += r.value;
      return d;
    }
    teamSameTroop(u) {
      const hs = u && u.team ? u.team.heroes : [];
      return hs.length === 3 && hs.every(h => h.system === u.system);
    }
    modKind(m) {
      const sk = m && m.sourceKind ? m.sourceKind : '';
      if (sk === 'command' || sk === 'active' || sk === 'chase' || sk === 'passive') return sk;
      return 'other:' + sk + ':' + ((m && (m.sourceName || m.tacticId)) || '');
    }
    addStatMod(u, opt, flags) {
      flags = flags || {};
      if (!u || u.dead) return null;
      const val = toNum(opt.value, 0);
      if (!val) return null;
      /* 同类属性效果重复施加：官方先输出「【目标】的攻击属性降低效果被刷新了」，再进行本次结算 */
      if (!flags.silent) {
        const dup = u.statMods.find(m => m.stat === opt.stat && (m.mode || 'flat') === (opt.mode || 'flat') &&
          (m.value >= 0) === (val >= 0) && m.duration !== 0 && !m.stackable &&
          ((opt.tacticId != null && m.tacticId === opt.tacticId) ||
            (opt.tacticId == null && opt.sourceName && m.sourceName === opt.sourceName)));
        if (dup) this.entry('buff', `${this.unitName(u)}的${STAT_NAMES[opt.stat]}属性${val >= 0 ? '提高' : '降低'}效果被刷新了`, { side: u.side, uid: u.uid });
      }
      const beforeApply = () => {
        this.fireAttrChange(u, val, opt);
        return !u.dead;
      };
      if (val < 0 && this.beforeNegative(u, 'statDown', { category: 'statDown', stat: opt.stat, value: val })) return null;
      const dur = opt.duration == null ? 1 : opt.duration;
      const stackable = !!(flags.allowPctStack || flags.allowFlatStack);
      if (stackable) {
        const existing = u.statMods.find(m => m.stat === opt.stat && m.mode === (opt.mode || 'flat') &&
          m.stackable && (m.value >= 0) === (val >= 0) &&
          ((opt.tacticId != null && m.tacticId === opt.tacticId) ||
            (opt.tacticId == null && m.battleKey && m.battleKey === opt.battleKey)));
        if (existing) {
          if (!beforeApply()) return null;
          const cap = opt.stacks == null ? 99 : Math.max(1, toNum(opt.stacks, 99));
          const base = existing.baseValue == null ? existing.value : existing.baseValue;
          existing.baseValue = base;
          existing.layers = Math.min(cap, (existing.layers || 1) + 1);
          existing.value = base * existing.layers;
          existing.duration = Math.max(existing.duration, dur);
          this.recalcStats(u);
          if (!flags.silent) this.entry('buff', `${this.unitName(u)}的${STAT_NAMES[opt.stat]}${existing.value >= 0 ? '提高' : '降低'}${opt.mode === 'pct' ? pct(Math.abs(existing.value)) : roundHalf(Math.abs(existing.value))}（${opt.sourceName || ''}，第${existing.layers}层）`, { side: u.side, uid: u.uid });
          if (existing.value < 0) this.triggerCondDots(u, 'statDebuff');
          return existing;
        }
      }
      if (!beforeApply()) return null;
      const mod = {
        stat: opt.stat, mode: opt.mode || 'flat', value: val, baseValue: val, layers: 1, duration: dur,
        sourceName: opt.sourceName || '', sourceKind: opt.sourceKind || '', conflict: opt.conflict || null,
        battleKey: opt.battleKey || null, tacticId: opt.tacticId == null ? null : opt.tacticId,
        ownerUid: opt.ownerUid || null, stackable
      };
      u.statMods.push(mod);
      this.recalcStats(u);
      if (!flags.silent) {
        const total = u.stats ? u.stats[opt.stat] : undefined;
        const statLabel = STAT_NAMES[opt.stat] + '属性';
        const amt = mod.mode === 'pct' ? pct(Math.abs(val)) : roundHalf(Math.abs(val));
        const tail = total != null ? '（' + total + '）' : '';
        const txt = `${this.unitName(u)}的${statLabel}${val >= 0 ? '提高了' : '降低了'}${amt}${tail}`;
        this.entry('buff', txt, { side: u.side, uid: u.uid, sourceName: opt.sourceName || '', stat: opt.stat, value: val });
      }
      if (val < 0) this.triggerCondDots(u, 'statDebuff');
      return mod;
    }
    addMod(target, opt, flags) {
      flags = flags || {};
      if (!target || target.dead) return null;
      const val = toNum(opt.value, 0);
      if (!val && !opt.perDistance && !opt.defPct && !opt.resPct) return null;
      /* 明确可叠加（stacks>1）的效果按层累加；其余同类效果在结算时只取最强的一份。
         不同性质战法（指挥/主动/追击/被动）之间的同类效果仍可叠加。 */
      const cap = opt.stacks == null ? null : toNum(opt.stacks, 1);
      const stackable = !!(cap != null && cap > 1) || !!opt.stackable;
      if (stackable && opt.stackKey) {
        const count = target.mods.filter(m => m.stackKey === opt.stackKey && m.duration !== 0).length;
        if (cap != null && count >= cap) {
          if (!flags.silent) this.entry('buff', `${this.unitName(target)}的${opt.sourceName || '效果'}已达叠加上限`, { side: target.side, uid: target.uid });
          return null;
        }
      }
      const m = {
        side: opt.side || 'dealt', dtype: opt.dtype || 'all', value: val,
        duration: opt.duration == null ? 1 : (opt.duration <= 0 ? 1 : opt.duration),
        sourceName: opt.sourceName || '', sourceKind: opt.sourceKind || '',
        condition: opt.condition || null, exceptFire: !!opt.exceptFire,
        vsSystem: opt.vsSystem, fromSystem: opt.fromSystem, fromSystems: opt.fromSystems,
        vsOtherSystem: !!opt.vsOtherSystem,
        vsPos: opt.vsPos, vsMostTroops: !!opt.vsMostTroops, vsLeastTroops: !!opt.vsLeastTroops,
        minRound: opt.minRound, maxRound: opt.maxRound, terrain: opt.terrain,
        mainTacticOnly: !!opt.mainTacticOnly, dmgType: opt.dmgType || null,
        tacticNames: opt.tacticNames || null,
        requireSelfDot: opt.requireSelfDot || null,
        charges: opt.charges == null ? null : opt.charges,
        untilNextAction: !!opt.untilNextAction,
        consumeOnCast: opt.consumeOnCast || null,
        procChance: opt.procChance == null ? null : opt.procChance,
        perDistance: opt.perDistance || 0,
        commandKey: opt.sourceKind === 'command' ? (opt.side || 'dealt') + ':' + (opt.dtype || 'all') : null,
        stackKey: opt.stackKey || null, stackable, decayOnStrat: opt.decayOnStrat || null,
        decayBase: opt.decayOnStrat ? val : null,
        tacticId: opt.tacticId == null ? null : opt.tacticId,
        ownerUid: opt.ownerUid || null
      };
      target.mods.push(m);
      /* 治疗增减益（healReceive / healDealt）按「同源战法」刷新而非无限叠加 */
      if (m.side === 'healReceive' || m.side === 'healDealt') {
        const same = target.mods.find(x => x !== m && x.side === m.side && x.tacticId === m.tacticId && x.sourceName === m.sourceName && x.duration !== 0);
        if (same) {
          same.value = Math.max(same.value, m.value);
          same.duration = Math.max(same.duration, m.duration);
          target.mods = target.mods.filter(x => x !== m);
          return same;
        }
      }
      if (!flags.silent && val) {
        let txt;
        if (m.side === 'taken') txt = `${this.unitName(target)}受到的${dtypeName(m.dtype)}伤害${val >= 0 ? '提高' : '降低'}${pct(Math.abs(val))}`;
        else if (m.side === 'healReceive') txt = `${this.unitName(target)}受到的恢复效果提高${pct(val)}`;
        else if (m.side === 'healDealt') txt = `${this.unitName(target)}造成的恢复效果提高${pct(val)}`;
        else if (m.side === 'rateAdd') txt = `${this.unitName(target)}的${m.sourceName || '战法'}伤害率${val >= 0 ? '提高' : '降低'}${pct(Math.abs(val))}`;
        else txt = `${this.unitName(target)}造成的${dtypeName(m.dtype)}伤害${val >= 0 ? '提高' : '降低'}${pct(Math.abs(val))}`;
        this.entry('buff', txt + (m.sourceName && m.side !== 'rateAdd' ? '（' + m.sourceName + '）' : ''), { side: target.side, uid: target.uid });
      }
      return m;
    }
    addPierce(u, opt) {
      u.pierces.push({ defPct: opt.defPct || 0, resPct: opt.resPct || 0, duration: opt.duration == null ? 1 : opt.duration, sourceName: opt.sourceName || '' });
    }
    addRangeMod(u, opt) {
      u.rangeMods.push({ key: opt.key || 'distance', value: toNum(opt.value, 0), duration: opt.duration == null ? 1 : opt.duration, sourceName: opt.sourceName || '' });
      this.recalcStats(u);
    }
    addControl(u, control, duration, opt) {
      opt = opt || {};
      if (!u || u.dead) return false;
      /* 共享规避/抵御（如【七擒七纵】）：受到控制效果时同样消耗共享次数并判定是否抵御 */
      if (!opt._sharedBypass) {
        const ev = this.getState(u, 'evade');
        if (ev && ev.sharedKey && ev.evadeControl) {
          const res = this.consumeSharedEvade(u, 'control', null, CONTROL_NAMES[control] || control);
          if (res && res.hit) {
            if (!opt.silent) this.entry('control', `${this.unitName(u)}抵御了${CONTROL_NAMES[control] || control}（${ev.sourceName || '规避'}）`, { side: u.side, uid: u.uid });
            if (res.exhaustKey) this.triggerSharedExhaust(this.sharedCounters[res.exhaustKey]);
            return false;
          }
          if (res && res.exhaustKey) this.triggerSharedExhaust(this.sharedCounters[res.exhaustKey]);
        }
      }
      if (this.beforeNegative(u, control, { category: 'control', name: CONTROL_NAMES[control] || control })) return false;
      if (HARD_CONTROLS.includes(control)) {
        if (u.states.some(s => s.state === 'insight' && s.duration !== 0)) {
          if (!opt.silent) this.entry('control', `${this.unitName(u)}处于洞察状态，免疫${CONTROL_NAMES[control] || control}`, { side: u.side, uid: u.uid });
          return false;
        }
        if (control === 'fear' && u.states.some(s => s.state === 'immuneFear' && s.duration !== 0)) {
          if (!opt.silent) this.entry('control', `${this.unitName(u)}免疫怯战`, { side: u.side, uid: u.uid });
          return false;
        }
      }
      const existing = u.controls.find(c => c.control === control);
      if (existing) {
        if (!opt.silent) this.entry('control', `${this.unitName(u)}已存在${CONTROL_NAMES[control] || control}效果，无法叠加`, { side: u.side, uid: u.uid });
        return false;
      }
      u.controls.push({
        control, duration: duration == null ? 1 : duration,
        sourceName: opt.sourceName || '', sourceKind: opt.sourceKind || '',
        sourceUid: opt.sourceUid || null
      });
      if (!opt.silent) this.entry('control', `${this.unitName(u)}进入${CONTROL_NAMES[control] || control}状态${duration ? '，持续' + duration + '回合' : ''}${opt.sourceName ? '（' + opt.sourceName + '）' : ''}`, { side: u.side, uid: u.uid });
      return true;
    }
    addState(u, state, duration, opt) {
      opt = opt || {};
      if (!u || u.dead) return false;
      if (state === 'cleanse') {
        this.cleanse(u, opt.sourceName);
        return true;
      }
      const stacks = opt.stacks || 1;
      const rate = opt.rate;
      const pKey = (st) => (st === 'guard' ? JSON.stringify(opt.protectNames || null) : '');
      const existing = u.states.find(s => s.state === state && !(state === 'guard' && pKey(state) !== JSON.stringify(s.protectNames || null)));
      if (existing) {
        existing.duration = Math.max(existing.duration || 1, duration == null ? 1 : duration);
        if (state === 'evade') {
          existing.stacks = Math.max(existing.stacks || 1, stacks);
          if (opt.shared) existing.sharedKey = opt.sharedKey || existing.sharedKey || null;
          if (opt.evadeChance != null) existing.evadeChance = toNum(opt.evadeChance, 1);
          if (opt.evadeControl) existing.evadeControl = true;
        }
        if (rate != null) existing.rate = Math.max(existing.rate || 0, rate);
        if (opt.tacticId != null) existing.tacticId = opt.tacticId;
        if (opt.tacticOwnerUid) existing.tacticOwnerUid = opt.tacticOwnerUid;
        if (state === 'insight') this.clearInsightImmuneControls(u, opt);
        if (!opt.silent) this.entry('buff', `${this.unitName(u)}的${STATE_NAMES[state] || state}状态已刷新`, { side: u.side, uid: u.uid });
        return true;
      }
      let sharedKey = opt.shared ? (opt.sharedKey || null) : null;
      if (opt.shared && !sharedKey) {
        /* 共享规避：全队共用一个计数（先扣次数再判定几率），耗尽后触发战法的 sharedExhaust 阶段 */
        sharedKey = (opt.tacticOwnerUid || (opt.sourceUid || '')) + ':' + (opt.tacticId == null ? 'shared' : opt.tacticId);
        if (!this.sharedCounters[sharedKey]) {
          this.sharedCounters[sharedKey] = {
            key: sharedKey, used: 0, total: Math.max(1, toNum(stacks, 1)),
            chance: opt.evadeChance == null ? 1 : toNum(opt.evadeChance, 1),
            tacticId: opt.tacticId == null ? null : opt.tacticId, ownerUid: opt.tacticOwnerUid || null,
            sourceName: opt.sourceName || '', exhausted: false
          };
        }
      }
      if (state === 'insight') this.clearInsightImmuneControls(u, opt);
      u.states.push({
        state, duration: duration == null ? 1 : duration, stacks, rate: rate == null ? null : rate, sourceName: opt.sourceName || '',
        tacticId: opt.tacticId == null ? null : opt.tacticId, tacticOwnerUid: opt.tacticOwnerUid || null,
        protectNames: opt.protectNames || null,
        /* 概率型规避（如【七擒七纵】每次 50% 规避）：每次受击消耗 1 层并单独判定 */
        evadeChance: opt.evadeChance == null ? null : toNum(opt.evadeChance, 1),
        /* 共享规避（全队共享次数）与是否同时抵御控制效果 */
        sharedKey, evadeControl: !!opt.evadeControl
      });
      if (!opt.silent) this.entry('buff', `${this.unitName(u)}获得${STATE_NAMES[state] || state}状态${duration ? '，持续' + duration + '回合' : ''}${opt.sourceName ? '（' + opt.sourceName + '）' : ''}`, { side: u.side, uid: u.uid });
      return true;
    }
    /* 洞察免疫混乱、犹豫、怯战、暴走、挑衅：进入/刷新洞察时解除已存在的同类硬控 */
    clearInsightImmuneControls(u, opt) {
      const immune = u.controls.filter(c => HARD_CONTROLS.includes(c.control) && c.duration !== 0);
      if (!immune.length) return;
      u.controls = u.controls.filter(c => !(HARD_CONTROLS.includes(c.control) && c.duration !== 0));
      if (!(opt && opt.silent)) {
        for (const c of immune) {
          this.entry('control', `${this.unitName(u)}的洞察状态解除了${CONTROL_NAMES[c.control] || c.control}状态`, { side: u.side, uid: u.uid });
        }
      }
    }
    cleanse(u, sourceName) {
      const before = u.controls.length + u.dots.length;
      u.controls = [];
      u.dots = [];
      u.statMods = u.statMods.filter(m => !(m.value < 0));
      u.mods = u.mods.filter(m => !((m.side === 'taken' && m.value > 0) || (m.side === 'dealt' && m.value < 0) || (m.side === 'healReceive' && m.value < 0)));
      u.states = u.states.filter(s => !NEGATIVE_STATES.includes(s.state));
      this.recalcStats(u);
      this.entry('buff', `${this.unitName(u)}移除全部有害负面状态${sourceName ? '（' + sourceName + '）' : ''}`, { side: u.side, uid: u.uid });
    }
    purgeUnit(u, sourceName) {
      const had = u.states.filter(s => !NEGATIVE_STATES.includes(s.state) && s.state !== 'cleanse').length +
        u.statMods.filter(m => m.value > 0).length +
        u.mods.filter(m => (m.side === 'dealt' && m.value > 0) || (m.side === 'taken' && m.value < 0) || (m.side === 'healReceive' && m.value > 0) || (m.side === 'rateAdd' && m.value > 0)).length;
      u.states = u.states.filter(s => NEGATIVE_STATES.includes(s.state));
      u.statMods = u.statMods.filter(m => !(m.value > 0));
      u.mods = u.mods.filter(m => !((m.side === 'dealt' && m.value > 0) || (m.side === 'taken' && m.value < 0) || (m.side === 'healReceive' && m.value > 0) || (m.side === 'rateAdd' && m.value > 0)));
      this.recalcStats(u);
      if (had > 0) this.entry('buff', `${this.unitName(u)}的${had}个有益效果被移除${sourceName ? '（' + sourceName + '）' : ''}`, { side: u.side, uid: u.uid });
    }
    /* 共享规避/抵御：全队共用一份次数（如【七擒七纵】我军共享前7次）。
       规则：先扣次数再判定几率，无论是否成功都算消耗；第7次消耗后触发战法的 sharedExhaust 阶段。 */
    consumeSharedEvade(target, kind, source, label) {
      const ev = target && this.getState(target, 'evade');
      if (!ev || !ev.sharedKey) return null;
      const ctr = this.sharedCounters[ev.sharedKey];
      if (!ctr || ctr.exhausted || ctr.used >= ctr.total) return { hit: false, consumed: false, chance: ctr ? ctr.chance : 0, left: 0 };
      if (this.round < 1) return { hit: false, consumed: false, chance: ctr.chance, left: ctr.total - ctr.used };
      ctr.used += 1;
      const chance = ctr.chance == null ? 1 : ctr.chance;
      const hit = chance >= 1 || this.roll(chance);
      const left = Math.max(0, ctr.total - ctr.used);
      const srcName = ev.sourceName || ctr.sourceName || '共享规避';
      if (!hit) {
        this.entry(kind === 'control' ? 'control' : 'dodge',
          `${this.unitName(target)}的【${srcName}】未能${kind === 'control' ? '抵御' : '规避'}${kind === 'control' ? (label || '控制效果') : '本次伤害'}（几率${pct(chance)}，剩余${left}/${ctr.total}次）`,
          { side: target.side, uid: target.uid, sourceUid: source ? source.uid : null });
      }
      if (left <= 0 && !ctr.exhausted) {
        ctr.exhausted = true;
        this.clearSharedEvade(ev.sharedKey);
        return { hit, consumed: true, chance, left, exhaustKey: ev.sharedKey };
      }
      return { hit, consumed: true, chance, left };
    }
    clearSharedEvade(key) {
      if (!key) return;
      for (const u of this.units) {
        if (u.states && u.states.length) u.states = u.states.filter(s => s.sharedKey !== key);
      }
    }
    triggerSharedExhaust(ctr) {
      const owner = ctr.ownerUid ? this.byUid[ctr.ownerUid] : null;
      if (!owner) return;
      const entry = (owner.tactics || []).find(t => t.tactic && String(t.tactic.id) === String(ctr.tacticId));
      if (!entry) return;
      const phases = (entry.tactic.phases || []).filter(p => p.on === 'sharedExhaust');
      if (!phases.length) return;
      this.entry('trigger', `${this.unitName(owner)}的【${entry.tactic.name}】${ctr.total}次规避/抵御已耗尽，触发后续效果`, { side: owner.side, uid: owner.uid });
      for (const p of phases) {
        if (this.over) return;
        if (p.ifCountry && ((owner.hero && owner.hero.country) || '') !== p.ifCountry) continue;
        this.executePhase(owner, entry, p, { tacticOwner: owner, kind: entry.tactic.kind, allowDeadOwner: true });
      }
    }
    hasControl(u, c) { return u.controls.some(x => x.control === c && x.duration !== 0); }
    hasState(u, s) { return u.states.some(x => x.state === s && x.duration !== 0); }
    getState(u, s) { return u.states.find(x => x.state === s && x.duration !== 0); }
    isControlled(u) { return u.controls.some(c => HARD_CONTROLS.includes(c.control) && c.duration !== 0); }
    tacticStatOf(owner, key) {
      if (!owner) return null;
      const k = key == null ? 'normal' : String(key);
      let entry = owner.tacticStats[k];
      if (!entry) entry = owner.tacticStats[k] = { casts: 0, tries: 0, damage: 0, damageHits: 0, heal: 0, healHits: 0, boost: 0 };
      return entry;
    }
    creditTactic(owner, key, field, amount) {
      if (!owner || !(amount > 0)) return;
      const entry = this.tacticStatOf(owner, key);
      if (!entry) return;
      entry[field] += amount;
      if (field === 'damage') entry.damageHits += 1;
      else if (field === 'heal') entry.healHits += 1;
    }
    addDot(target, eff, source, tactic, owner, opt) {
      if (!target || target.dead) return;
      if (this.beforeNegative(target, 'dot', { category: 'dot', dotType: eff.dot })) return;
      const srcStat = source.stats[eff.scale || (eff.dmg === 'phys' ? 'attack' : 'ruse')] || 0;
      let rate = toNum(eff.rate, 0);
      if (eff.growth) rate += eff.growth * (srcStat - 80);
      rate = roundRate1(Math.max(0, rate));
      const dot = {
        type: eff.dot, dmg: eff.dmg || 'strat', rate,
        // 持续 N 回合 = 结算 N 次；写明「可生效M次」的按 M 补足跳数预算
        duration: Math.max(eff.duration == null ? 1 : eff.duration, eff.maxTimes == null ? 0 : eff.maxTimes),
        sourceName: tactic ? tactic.name : '', sourceUid: source.uid, sourceUnit: source,
        tacticId: tactic ? tactic.id : null, tacticOwnerUid: (owner || source).uid,
        element: eff.element || null, ignoreEvade: !!eff.ignoreEvade,
        armedSeq: this.actionSeq,
        cond: eff.cond || null,
        left: eff.maxTimes == null ? Infinity : eff.maxTimes,
        /* 由「回合开始」类指挥（匠心不竭/帝临回光/节镇关东）施加的持续伤害：在回合开始时统一跳伤 */
        roundTick: !!(opt && opt.roundTick),
        appliedRound: this.round,
        perm: (eff.duration === 99)
      };
      // duration 就是剩余跳数：持续 N 回合 = 结算 N 次，跳完即消失（净化也会吞掉没跳完的份数）
      target.dots = target.dots.filter(d => d.type !== dot.type || (d.duration > 0 && d.left > 0));
      const existing = target.dots.find(d => d.type === dot.type);
      if (existing) {
        /* 同一战法重复施加的整场持续伤害（如匠心不竭每回合开始的判定）不重复刷新、不刷屏 */
        if (existing.tacticId === dot.tacticId && existing.sourceName === dot.sourceName && existing.perm && dot.perm) {
          existing.duration = 99;
          existing.left = Math.max(existing.left, dot.left);
          return;
        }
        // 同类不叠加：数值取高的那份，持续时间一律刷新为新挂上的值
        if (rate >= existing.rate) {
          Object.assign(existing, dot);
          this.entry('dot', `${this.unitName(target)}的${DOT_NAMES[dot.type] || dot.type}效果被更强效果覆盖（伤害率${pct(rate)}）`, { side: target.side, uid: target.uid });
        } else {
          existing.duration = dot.duration;
          existing.armedSeq = dot.armedSeq;
          this.entry('dot', `${this.unitName(target)}已存在更强${DOT_NAMES[dot.type] || dot.type}效果，无法叠加`, { side: target.side, uid: target.uid });
        }
      } else {
        target.dots.push(dot);
        this.entry('dot', `${this.unitName(target)}陷入${DOT_NAMES[dot.type] || dot.type}状态，伤害率${pct(rate)}，持续${dot.duration}回合${isFinite(dot.left) ? '，最多生效' + dot.left + '次' : ''}${dot.cond ? '（' + DOT_COND_TEXT[dot.cond] + '时结算）' : ''}`, { side: target.side, uid: target.uid });
        this.fireAppliedDot(target, source, dot);
      }
    }
    fireAppliedDot(target, source, dot) {
      const list = this.triggers.filter(x => x.on === 'appliedDot' && x.unit.side !== target.side && this.isAlive(x.unit));
      for (const trig of list) {
        if (this.over) return;
        this.tryTrigger(trig, { damaged: target, source, dotType: dot.type });
      }
    }
    /* 恢复效果实际生效后触发（如【守静却敌】：我军武将每受到一次恢复效果叠一层增伤） */
    /* 士气提升后触发（如【佐命晋武】：我军全体士气提升时叠层增伤） */
    fireMoraleUp(target, before) {
      if (this.over || !target) return;
      const list = this.triggers.filter(x => x.on === 'moraleUp' && this.isAlive(x.unit) &&
        (x.unit === target || (x.phase.aura && x.unit.side === target.side)));
      for (const trig of list) {
        if (this.over) return;
        this.tryTrigger(trig, { actionUnit: target, owner: trig.unit, moraleBefore: before });
      }
    }
    fireHealReceived(target, source, amount, opts) {
      if (this.over || !(amount > 0)) return;
      const list = this.triggers.filter(x => x.on === 'healReceived' && this.isAlive(x.unit) && x.unit.side === target.side);
      for (const trig of list) {
        if (this.over) return;
        this.tryTrigger(trig, { healed: target, source, amount, healOpts: opts || null });
      }
    }
    addHealEffect(target, eff, source, tactic, owner) {
      if (!target || target.dead) return;
      const srcStat = source.stats[eff.scale || 'ruse'] || 0;
      let rate = toNum(eff.rate, 0);
      if (eff.growth) rate += eff.growth * (srcStat - 80);
      rate = Math.max(0, rate);
      const heal = {
        mode: eff.mode, rate, rateBase: toNum(eff.rate, 0), growth: eff.growth || 0, scale: eff.scale || 'ruse',
        duration: eff.duration == null ? 1 : eff.duration, sourceName: tactic ? tactic.name : '',
        sourceUid: source.uid, sourceUnit: source, every: eff.every || null, ramp: eff.ramp || null,
        tacticId: tactic ? tactic.id : null, tacticOwnerUid: (owner || source).uid,
        tickCount: 0
      };
      if (eff.mode === 'rest') {
        const existing = target.restHeals[0];
        if (existing && heal.rate <= existing.rate) {
          existing.duration = Math.max(existing.duration, heal.duration);
          this.entry('heal', `${this.unitName(target)}已存在同等或更强的休整效果`, { side: target.side, uid: target.uid });
          return;
        }
        target.restHeals = [heal];
        this.entry('heal', `${this.unitName(target)}获得休整效果（恢复率${pct(rate)}，持续${heal.duration}回合）`, { side: target.side, uid: target.uid });
      } else {
        target.hotHeals.push(heal);
        this.entry('heal', `${this.unitName(target)}获得持续型急救效果（恢复率${pct(rate)}，持续${heal.duration}回合）`, { side: target.side, uid: target.uid });
      }
    }

    /* ---------------- 目标与距离 ---------------- */
    livingAll() { return this.units.filter(u => this.isAlive(u)); }
    livingTeam(side) { return this.teams[side].heroes.filter(u => this.isAlive(u)); }
    livingEnemies(side) { return this.livingTeam(side === 'A' ? 'B' : 'A'); }
    /* 条件判定辅助：敌方全员（须为完整 3 人）处于某控制状态 / 敌方任意单体带有某类持续伤害 */
    allEnemiesInControl(u, ctrl) {
      const es = this.livingEnemies(u.side);
      return es.length === 3 && es.every(e => this.hasControl(e, ctrl));
    }
    anyEnemyHasDot(u, type) {
      return this.livingEnemies(u.side).some(e => (e.dots || []).some(d => d.type === type && d.duration > 0 && (d.left == null || d.left > 0)));
    }
    livingRank(u) {
      if (!this.isAlive(u)) return u.posIndex;
      return this.teams[u.side].heroes.filter(x => this.isAlive(x) && x.posIndex < u.posIndex).length;
    }
    distanceBetween(a, b) {
      if (a.side === b.side) return 0;
      return this.livingRank(a) + this.livingRank(b) + 1;
    }
    inRange(a, b, range) {
      if (!this.isAlive(b)) return false;
      return this.distanceBetween(a, b) <= range;
    }
    pick(arr) { return arr.length ? arr[Math.floor(this.rng() * arr.length)] : null; }
    resolveTargets(unit, spec, ctx) {
      spec = spec || {};
      ctx = ctx || {};
      let pool = [];
      const side = spec.side || 'enemy';
      if (spec.selfOnly || side === 'self') {
        pool = unit && this.isAlive(unit) ? [unit] : [];
      } else if (side === 'enemy') {
        pool = this.livingEnemies(unit.side);
      } else if (side === 'ally') {
        pool = this.livingTeam(unit.side);
      } else if (side === 'any') {
        pool = this.livingAll();
      } else if (side === 'attackTarget') {
        const t = ctx.attackTarget;
        pool = t && this.isAlive(t) ? [t] : [];
      } else if (side === 'damagedAlly') {
        const t = ctx.damaged;
        pool = t && this.isAlive(t) && t.side === unit.side ? [t] : [];
      } else if (side === 'damagedEnemy') {
        const t = ctx.damaged;
        pool = t && this.isAlive(t) && t.side !== unit.side ? [t] : [];
      } else if (side === 'eventTarget') {
        const t = ctx.eventTarget;
        pool = t && this.isAlive(t) ? [t] : [];
      } else if (side === 'source') {
        const s = ctx.source;
        pool = s && this.isAlive(s) ? [s] : [];
      } else if (side === 'sourceAlly') {
        const s = ctx.source;
        pool = s ? this.livingTeam(s.side) : [];
      } else if (side === 'sourceEnemy') {
        const s = ctx.source;
        pool = s ? this.livingEnemies(s.side) : [];
      } else if (side === 'actionUnit') {
        const a = ctx.actionUnit;
        pool = a && this.isAlive(a) ? [a] : [];
      } else if (side === 'allUnits') {
        pool = this.livingAll();
      } else if (side === 'lockedAlly') {
        pool = (ctx.lockedTargets || []).filter(x => this.isAlive(x));
      } else if (side === 'linkedTargets') {
        /* 沿用本次发动 activate 阶段锁定的目标（如【猜忌】每回合开始移除同一目标的有益状态） */
        pool = (ctx.linkedTargets || []).filter(x => this.isAlive(x));
      } else if (side === 'healed') {
        const h = ctx.healed;
        pool = h && this.isAlive(h) ? [h] : [];
      } else if (side === 'adjacentDamagedEnemy') {
        const d = ctx.damaged;
        pool = d ? this.teams[d.side].heroes.filter(x => this.isAlive(x) && x !== d && Math.abs(x.posIndex - d.posIndex) === 1) : [];
      }
      if (spec.excludeSelf) pool = pool.filter(x => x !== unit);
      if (spec.excludeSource && ctx.source) pool = pool.filter(x => x !== ctx.source);
      if (side === 'enemy' || side === 'any' || side === 'sourceEnemy' || side === 'damagedEnemy') {
        pool = pool.filter(x => !this.hasState(x, 'untargetable'));
      }
      if (spec.heroNames) pool = pool.filter(x => spec.heroNames.indexOf(x.hero.name) >= 0);
      if (spec.pos) pool = pool.filter(x => x.posKey === spec.pos);
      if (spec.posIn) pool = pool.filter(x => spec.posIn.indexOf(x.posKey) >= 0);
      if (spec.gender) pool = pool.filter(x => ((x.hero && x.hero.sex) || '') === spec.gender);
      if (spec.starMin != null) pool = pool.filter(x => heroStar(x.hero) >= spec.starMin);
      if (spec.troopNames) pool = pool.filter(x => spec.troopNames.indexOf(x.troopName) >= 0);
      if (spec.controlsAny) pool = pool.filter(x => spec.controlsAny.some(c => this.hasControl(x, c)));
      if (spec.system) pool = pool.filter(x => x.system === spec.system);
      if (spec.systems && spec.systems.length) pool = pool.filter(x => spec.systems.indexOf(x.system) >= 0);
      const distLimit = spec.distance != null ? spec.distance : (ctx.defaultDistance != null ? ctx.defaultDistance : null);
      if (distLimit != null && distLimit > 0) pool = pool.filter(x => this.distanceBetween(unit, x) <= distLimit);
      if (!pool.length && side !== 'attackTarget' && side !== 'damagedAlly' && side !== 'damagedEnemy' && spec.fallbackEnemy) {
        pool = this.livingEnemies(unit.side);
        if (distLimit != null && distLimit > 0) pool = pool.filter(x => this.distanceBetween(unit, x) <= distLimit);
      }
      if (!pool.length) return [];
      if (spec.includeSelf && unit && pool.indexOf(unit) >= 0 && spec.mode !== 'all') {
        const others = pool.filter(x => x !== unit);
        let need = spec.count;
        if (spec.countMin != null && spec.countMax != null) need = weightedCount(this.rng, spec.countMin, spec.countMax);
        if (need == null) need = spec.mode === 'group' ? 2 : 1;
        if (spec.mode === 'single') need = 1;
        need = Math.max(1, Math.min(need, pool.length));
        return [unit].concat(sample(others, need - 1, this.rng));
      }
      if (spec.mode === 'all') return pool.slice();
      let count = spec.count;
      if (spec.countMin != null && spec.countMax != null) count = weightedCount(this.rng, spec.countMin, spec.countMax);
      if (count == null) count = spec.mode === 'group' ? 2 : 1;
      if (spec.mode === 'single') count = 1;
      /* 蓄势标记生效：本回合目标数增加（如【尽言直谏】：下回合可选择3个主动战法） */
      if (spec.bonusCountKey && unit && unit._flags && unit._flags[spec.bonusCountKey] === this.round) {
        count = toNum(count, spec.mode === 'group' ? 2 : 1) + toNum(spec.bonusCount, 1);
        delete unit._flags[spec.bonusCountKey];
      }
      count = Math.min(count, pool.length);
      if (spec.pick) {
        const sorted = pool.slice();
        switch (spec.pick) {
          case 'rear': sorted.sort((a, b) => b.posIndex - a.posIndex); break;
          case 'front': sorted.sort((a, b) => a.posIndex - b.posIndex); break;
          case 'mostTroops': sorted.sort((a, b) => b.troops - a.troops); break;
          case 'leastTroops': sorted.sort((a, b) => a.troops - b.troops); break;
          case 'mostWounded': sorted.sort((a, b) => b.wounded - a.wounded); break;
          case 'fastest': sorted.sort((a, b) => b.stats.speed - a.stats.speed); break;
          case 'highestAttack': sorted.sort((a, b) => b.stats.attack - a.stats.attack); break;
          case 'lowestAttack': sorted.sort((a, b) => a.stats.attack - b.stats.attack); break;
          case 'highestRuse': sorted.sort((a, b) => b.stats.ruse - a.stats.ruse); break;
          case 'lowestRuse': sorted.sort((a, b) => a.stats.ruse - b.stats.ruse); break;
          case 'lowestDef': sorted.sort((a, b) => a.stats.def - b.stats.def); break;
          case 'highestMorale': sorted.sort((a, b) => toNum(b.morale, 100) - toNum(a.morale, 100)); break;
          case 'lowestMorale': sorted.sort((a, b) => toNum(a.morale, 100) - toNum(b.morale, 100)); break;
          /* 累计造成伤害最高/最低（如【七擒七纵】7次结束后选造成伤害累计最高的敌军） */
          case 'mostDamage': sorted.sort((a, b) => toNum((b.statsCount && b.statsCount.dealt), 0) - toNum((a.statsCount && a.statsCount.dealt), 0)); break;
          case 'leastDamage': sorted.sort((a, b) => toNum((a.statsCount && a.statsCount.dealt), 0) - toNum((b.statsCount && b.statsCount.dealt), 0)); break;
          default: break;
        }
        return sorted.slice(0, count);
      }
      if (spec.mode === 'single') return this.applyTargetRedirect(unit, [pool[Math.floor(this.rng() * pool.length)]], spec);
      if (spec.independent) {
        const out = [];
        for (let i = 0; i < count; i++) out.push(pool[Math.floor(this.rng() * pool.length)]);
        return out;
      }
      return this.applyTargetRedirect(unit, sample(pool, count, this.rng), spec);
    }
    /* 目标概率改选指定站位（如【定军山】：首次攻击有几率选中敌军大营） */
    applyTargetRedirect(unit, targets, spec) {
      if (!unit || !unit.targetRedirects || !unit.targetRedirects.length || !targets || !targets.length) return targets;
      if (spec && spec.side && spec.side !== 'enemy' && spec.side !== 'damagedEnemy') return targets;
      const live = unit.targetRedirects.filter(r => r.remaining == null || r.remaining > 0);
      if (!live.length) return targets;
      const r = live[0];
      const foe = this.teams[unit.side === 'A' ? 'B' : 'A'];
      const cand = foe ? foe.heroes.filter(x => this.isAlive(x) && x.posKey === r.pos && !this.hasState(x, 'untargetable')) : [];
      const consume = () => { if (r.remaining != null) { r.remaining -= 1; unit.targetRedirects = unit.targetRedirects.filter(x => x.remaining == null || x.remaining > 0); } };
      if (!cand.length) { consume(); return targets; }
      if (!this.roll(r.chance)) { consume(); return targets; }
      const out = targets.slice();
      out[0] = cand[0];
      consume();
      this.entry('trigger', `${this.unitName(unit)}的【${r.sourceName || ''}】使本次目标选中${this.unitName(cand[0])}`, { side: unit.side, uid: unit.uid });
      return out;
    }
    attackDistance(u) { return Math.max(0, u.distance); }
    selectNormalTarget(u) {
      const taunts = u.controls.filter(c => c.control === 'taunt').map(c => this.byUid[c.sourceUid]).filter(x => x && this.isAlive(x) && !this.hasState(x, 'untargetable'));
      let target = null;
      if (taunts.length) target = this.pick(taunts);
      else if (this.hasControl(u, 'berserk')) {
        const pool = this.livingAll().filter(x => x !== u && !this.hasState(x, 'untargetable'));
        target = this.pick(pool);
      } else {
        const cand = this.livingEnemies(u.side).filter(x => !this.hasState(x, 'untargetable') && this.distanceBetween(u, x) <= this.attackDistance(u));
        target = this.pick(cand);
      }
      if (target && u.targetRedirects && u.targetRedirects.length) {
        const rr = this.applyTargetRedirect(u, [target], { side: 'enemy' });
        if (rr && rr[0]) target = rr[0];
      }
      if (target) {
        const guards = this.teams[target.side].heroes.filter(x => {
          if (!this.isAlive(x) || x === target) return false;
          return x.states.some(s => s.state === 'guard' && s.duration !== 0 &&
            (!s.protectNames || s.protectNames.indexOf(target.hero.name) >= 0));
        });
        if (guards.length) {
          const g = this.pick(guards);
          if (g) { target = g; }
        }
      }
      return target;
    }

    /* ---------------- 行动流程 ---------------- */
    actionOrder() {
      const all = this.units.filter(u => this.isAlive(u));
      const first = all.filter(u => this.hasState(u, 'first') || this.troopFirst(u));
      const rest = all.filter(u => !first.includes(u));
      const cmp = (a, b) => {
        const sp = b.stats.speed - a.stats.speed;
        if (sp) return sp;
        if (a.side !== b.side) return a.side === 'A' ? -1 : 1;
        return a.posIndex - b.posIndex;
      };
      first.sort(cmp); rest.sort(cmp);
      return first.concat(rest);
    }
    troopFirst(u) {
      if (u.specials.has('longBow') && this.round <= 2) return true;
      if (u.specials.has('whiteDeathSoldier') && this.round <= 2) return true;
      return false;
    }
    run() {
      for (let r = 1; r <= this.maxRounds; r++) {
        if (this.over) break;
        this.round = r;
        this.startBlock('round', '第' + r + '回合', r);
        this.fireRoundStart();
        const order = this.actionOrder();
        this.entry('order', `第${r}回合行动顺序：${order.map(u => this.unitName(u)).join(' → ')}`, { round: r });
        for (const u of order) {
          if (this.over) break;
          if (!this.isAlive(u)) continue;
          this.unitAction(u);
        }
        if (this.over) break;
        this.fireRoundEnd();
        if (this.over) break;
        if (r < this.maxRounds) this.woundedDecay();
        this.expireDurations();
        this.roundSummary(r);
      }
      if (!this.over) {
        const keyA = this.teams.A.rear, keyB = this.teams.B.rear;
        if (keyA && keyA.dead) this.finish('B');
        else if (keyB && keyB.dead) this.finish('A');
        else this.finish('draw');
      }
      return this.result();
    }
    /* 处于会阻断准备战法的硬控（混乱/犹豫）时，先结算「开始准备战法」触发（如【谋定后动】获得洞察），
       使洞察解除这些控制后，再进入混乱中断/行动判定。
       同一回合同一战法已提前触发过的，不再重复触发；其它准备战法仍可正常触发。 */
    firePrepareStartRescue(u) {
      if (this.over || !this.isAlive(u)) return;
      if (!this.hasControl(u, 'chaos') && !this.hasControl(u, 'hesitate')) return;
      const trigs = this.triggers.filter(x => x.on === 'prepareStart' && x.unit === u && (x.left == null || x.left > 0));
      if (!trigs.length) return;
      const due = this.preparing.find(p => p.unit === u && p.round <= this.round);
      const eligible = (t) => t.tactic && t.tactic.kind === 'active' && toNum(t.tactic.prepare, 0) > 0 &&
        !this.preparing.some(p => p.unit === u && p.tactic === t);
      const entry = due ? due.tactic :
        (u.tactics.find(t => t.source === 'main' && eligible(t)) || u.tactics.find(eligible));
      if (!entry) return;
      for (const trig of trigs) {
        if (this.over) return;
        trig._rescueRound = this.round;
        trig._rescueTacticId = entry.tactic.id;
        this.tryTrigger(trig, { owner: u, actionUnit: u, tactic: entry, rescue: true });
      }
    }
    /* 准备战法到期发动：在该武将自己的行动时段结算（而非回合开始的统一阶段），
       保证先于其行动的武将施加的控制 / 解控 / 中断已经生效。
       准备期间每个回合该武将行动时，还会对「跳过N回合准备时间」判定一次（每回合仅一次）：
       判定成功则缩短准备排期，减到当前回合即本回合立即发动（提前1回合）。 */
    resolvePreparedFor(u) {
      if (this.over || !this.isAlive(u)) return;
      this.firePrepareStartRescue(u);
      const mine = this.preparing.filter(p => p.unit === u);
      for (const p of mine) {
        if (this.over) return;
        if (!this.isAlive(u)) return;
        if (p.round > this.round) {
          this.judgePrepareSkip(u, p.tactic, p);
          if (p.round > this.round) continue;
        }
        this.preparing = this.preparing.filter(x => x !== p);
        if (this.hasControl(u, 'chaos')) {
          this.entry('tactic', `${this.unitName(u)}处于混乱状态，${this.tacticName(p.tactic.tactic)}准备中断`, { side: u.side, uid: u.uid });
          continue;
        }
        if (!this.tacticReachOk(u, p.tactic.tactic, { prepared: true })) {
          this.entry('tactic', `${this.unitName(u)}的有效距离内没有目标，准备好的${this.tacticName(p.tactic.tactic)}未能生效`, { side: u.side, uid: u.uid, fail: true });
          continue;
        }
        this.entry('tactic', `${this.unitName(u)}准备好的${this.tacticName(p.tactic.tactic)}发动！`, { side: u.side, uid: u.uid });
        this.actionSeq += 1;
        this.castTacticWithTriggers(u, p.tactic, 'active', { prepared: true }, !!p.repeatCast);
      }
    }
    /* 混乱打断准备：清空该武将的全部准备条目（含尚未到期的），之后需要重新准备 */
    interruptPrepared(u) {
      const mine = this.preparing.filter(p => p.unit === u);
      if (!mine.length) return;
      this.preparing = this.preparing.filter(p => p.unit !== u);
      for (const p of mine) {
        this.entry('tactic', `${this.unitName(u)}处于混乱状态，${this.tacticName(p.tactic.tactic)}准备中断`, { side: u.side, uid: u.uid });
      }
    }
    /* 指挥战法「预施加」：首回合前阶段，施法者执行一次，并把战法效果挂到每名受术者身上（整场仅一次） */
    announceCommandPreApply() {
      for (const u of this.prepSideOrder()) {
        for (const t of u.tactics) {
          if (t.tactic.kind !== 'command') continue;
          const targets = this.commandPreApplyTargets(u, t.tactic);
          if (!targets.length) continue;
          this.entry('trigger', `${this.unitName(u)}执行来自${this.unitName(u)}的${this.tacticName(t.tactic)}效果！`, { side: u.side, uid: u.uid, targetUid: u.uid });
          for (const x of targets) {
            this.entry('command', `${this.unitName(x)}的${this.tacticName(t.tactic)}效果已施加`, { side: x.side, uid: x.uid });
          }
        }
      }
    }
    commandPreApplyTargets(u, tactic) {
      const out = [];
      const add = (list) => { for (const x of list || []) if (x && this.isAlive(x) && out.indexOf(x) < 0) out.push(x); };
      const phases = (tactic.phases || []).filter(p => p.on !== 'prep' && p.on !== 'activate');
      for (const p of phases) {
        const spec = p.target || {};
        if (spec.side === 'self' || spec.selfOnly) add([u]);
        else if ((spec.side === 'ally' || spec.side === 'lockedAlly') && spec.mode === 'all') add(this.livingTeam(u.side));
        else if ((spec.side === 'enemy' || spec.side === 'lockedEnemy') && spec.mode === 'all') add(this.livingEnemies(u.side));
        else if (spec.side === 'any' || spec.side === 'allUnits' || spec.side === 'all') add(this.livingAll());
        else if (spec.side === 'ally' && spec.mode === 'single' && spec.selfOnly) add([u]);
      }
      if (!out.length) add([u]);
      return out;
    }
    fireRoundStart() {
      if (this.round === 1) this.announceCommandPreApply();
      /* 回合开始先结算由「回合开始」类指挥施加的持续伤害（匠心不竭等「每回合开始时损失兵力」） */
      this.tickRoundStartDots();
      /* 一类指挥携带者阵亡后，其已开局的回合开始型效果仍继续结算，因此遍历包含阵亡单位 */
      const aliveOrder = this.actionOrder();
      const deadUnits = this.units.filter(u => !this.isAlive(u));
      for (const u of aliveOrder.concat(deadUnits)) {
        if (this.over) break;
        if (this.isAlive(u)) this.applyRoundTrait(u);
        /* 仅结算真正属于「回合开始」的一类指挥（匠心不竭、疲兵沮意、守静却敌等） */
        const starts = this.triggers.filter(x => x.on === 'roundStart' && x.route === 'roundStart' && x.unit === u);
        for (const trig of starts) {
          if (this.over) break;
          this.tryTrigger(trig, { owner: u, roundRoute: 'roundStart' });
        }
        const armed = this.isAlive(u) ? this.triggers.filter(x => x.on === 'countArmed' && x.unit === u) : [];
        for (const trig of armed) {
          const key = trig.phase.armKey || (trig.tactic.tactic.id + ':armed');
          if (u._armed && u._armed[key] === this.round) {
            delete u._armed[key];
            this.tryTrigger(trig, { owner: u });
          }
        }
      }
      if (this.over) return;
      this.tickRoundStartDots(true);
    }
    /* 原 roundStart 阶段中不属于「回合开始」的部分，改为在该武将自己的行动前（准备流程）结算：
       1) 被动/主动的「每回合…」效果 → 拥有者自己行动前（selfAction）；
       2) 一类指挥的「每回合有X%几率…」判定 → 效果适用对象各自行动前逐人判定（targetAction）。 */
    fireUnitRoundPhases(u) {
      if (this.over || !this.isAlive(u)) return;
      for (const trig of this.triggers) {
        if (this.over) break;
        if (trig.on !== 'roundStart' || trig.route !== 'selfAction' || trig.unit !== u) continue;
        this.tryTrigger(trig, { owner: u, actionUnit: u });
      }
      const targeted = this.triggers.filter(x => x.on === 'roundStart' && x.route === 'targetAction');
      for (const trig of targeted) {
        if (this.over) break;
        if (!trig.unit || (!this.isAlive(trig.unit) && !trig.allowDeadOwner)) continue;
        if (!this.roundPhaseCoversUnit(trig, u)) continue;
        this.tryTrigger(trig, { owner: trig.unit, actionUnit: u, forceTargets: [u] });
      }
    }
    roundPhaseCoversUnit(trig, u) {
      const phase = trig.phase;
      const spec = phase.target || {};
      const owner = trig.unit;
      const side = spec.side || 'enemy';
      if (!this.isAlive(u)) return false;
      if (spec.selfOnly || side === 'self') return u === owner;
      if (side === 'ally') { if (u.side !== owner.side) return false; }
      else if (side === 'enemy') {
        if (u.side === owner.side) return false;
        if (this.hasState(u, 'untargetable')) return false;
      } else if (side !== 'any' && side !== 'allUnits') return false;
      if (spec.heroNames && spec.heroNames.indexOf(u.hero.name) < 0) return false;
      if (spec.starMin != null && heroStar(u.hero) < spec.starMin) return false;
      if (spec.pos && u.posKey !== spec.pos) return false;
      if (spec.posIn && spec.posIn.indexOf(u.posKey) < 0) return false;
      if (spec.system && u.system !== spec.system) return false;
      const distLimit = spec.distance != null ? spec.distance : this.tacticDistance(owner, trig.tactic.tactic);
      if (distLimit != null && distLimit > 0 && this.distanceBetween(owner, u) > distLimit) return false;
      return true;
    }
    /* 回合开始时统一结算「回合开始」类指挥施加的持续伤害（每回合开始时损失一定兵力）。
       onlyNew=true 时只结算本轮回合开始新施加的，保证第 1 回合也能出伤。 */
    tickRoundStartDots(onlyNew) {
      for (const u of this.actionOrder()) {
        if (this.over) break;
        if (!this.isAlive(u) || !u.dots.length) continue;
        for (const d of u.dots.slice()) {
          if (this.over || !this.isAlive(u)) break;
          if (d.cond || !d.roundTick) continue;
          const isNew = d.appliedRound === this.round;
          if (onlyNew ? !isNew : isNew) continue;
          this.resolveDot(d, u);
        }
      }
    }
    applyRoundTrait(u) {
      if (u.traitspecial.has('wenTao') && this.round >= 3) {
        this.addMod(u, { side: 'dealt', dtype: 'strat', value: 0.15, duration: 1, charges: 1, sourceName: '文韬', sourceKind: 'trait' }, { silent: false });
      }
      if (u.specials.has('heavyInfantry')) {
        this.addMod(u, { side: 'taken', dtype: 'all', value: -0.08, duration: 1, sourceName: '重步兵', sourceKind: 'troop' }, { silent: true });
      }
    }
    unitAction(u) {
      if (!this.isAlive(u)) return;
      this.entry('action', `【${u.hero.name}】行动开始`, { side: u.side, uid: u.uid, round: this.round, troops: u.troops });
      this.actionSeq += 1;
      /* 追击标记（如【忠克猛烈】）在施加者下一回合行动时失效 */
      for (const t of this.units) {
        if (t.watch && t.watch.caster === u && this.round >= t.watch.expireRound) {
          this.entry('trigger', `${this.unitName(t)}身上的【${t.watch.sourceName}】追击标记到期消失`, { side: t.side, uid: t.uid });
          t.watch = null;
        }
      }
      this.tickDotsFor(u);
      if (!this.isAlive(u)) { this.entry('action', `【${u.hero.name}】无法再战`, { side: u.side, uid: u.uid, dead: true }); return; }
      for (const t of u.tactics) {
        this.fireTriggers('actionStart', u, { owner: u, tactic: t }, t);
      }
      this.fireAllyActionStart(u);
      this.fireUnitRoundPhases(u);
      this.tickRestHeals(u);
      this.processPendingOnActionStart(u);
      if (u.dead) return;
      this.firePrepareStartRescue(u);
      if (this.hasControl(u, 'chaos')) {
        this.interruptPrepared(u);
        this.entry('control', `${this.unitName(u)}处于混乱状态，无法执行行动`, { side: u.side, uid: u.uid });
        this.fireActionEnd(u);
        this.entry('action', `【${u.hero.name}】行动结束`, { side: u.side, uid: u.uid });
        this.clearNextActionMods(u);
        u.actedRound = this.round;
        return;
      }
      this.resolvePreparedFor(u);
      if (u.dead) { this.entry('action', `【${u.hero.name}】无法再战`, { side: u.side, uid: u.uid, dead: true }); return; }
      const hesitate = this.hasControl(u, 'hesitate');
      if (!hesitate) this.tryActiveTactics(u);
      else this.entry('control', `${this.unitName(u)}处于犹豫状态，无法发动主动战法`, { side: u.side, uid: u.uid });
      if (u.dead) { this.entry('action', `【${u.hero.name}】无法再战`, { side: u.side, uid: u.uid, dead: true }); return; }
      if (this.hasControl(u, 'fear')) {
        this.entry('control', `${this.unitName(u)}处于怯战状态，无法普通攻击，追击战法无法判定`, { side: u.side, uid: u.uid });
      } else {
        this.doNormalAttack(u);
      }
      this.fireActionEnd(u);
      this.clearNextActionMods(u);
      u.actedRound = this.round;
      if (this.isAlive(u)) this.entry('action', `【${u.hero.name}】行动结束`, { side: u.side, uid: u.uid });
      else this.entry('action', `【${u.hero.name}】无法再战`, { side: u.side, uid: u.uid, dead: true });
    }
    clearNextActionMods(u) {
      if (u.mods.some(m => m.untilNextAction)) u.mods = u.mods.filter(m => !m.untilNextAction);
      if (u.activationMods && u.activationMods.some(m => m.untilNextAction)) u.activationMods = u.activationMods.filter(m => !m.untilNextAction);
    }
    processPendingOnActionStart(u) {
      if (!this.isAlive(u)) return;
      if (u.pendingControls && u.pendingControls.length) {
        const remain = [];
        for (const p of u.pendingControls) {
          if (p.round != null && this.round < p.round) { remain.push(p); continue; }
          if (p.chance != null && p.chance < 1 && !this.roll(p.chance)) continue;
          let ctl = p.control;
          if (!ctl && p.controls && p.controls.length) ctl = p.controls[Math.floor(this.rng() * p.controls.length)];
          if (ctl) {
            this.entry('trigger', `${this.unitName(u)}的延迟效果（${p.sourceName || ''}）发动`, { side: u.side, uid: u.uid });
            this.addControl(u, ctl, p.duration == null ? 1 : p.duration, { sourceName: p.sourceName || '', sourceKind: p.sourceKind || '', sourceUid: p.sourceUid || null });
          }
        }
        u.pendingControls = remain;
      }
      if (u.pendingActions && u.pendingActions.length) {
        const remain = [];
        for (const p of u.pendingActions) {
          if (p.round != null && this.round < p.round) { remain.push(p); continue; }
          const caster = p.casterTarget ? u : (this.byUid[p.casterUid] || null);
          if (caster && p.phase && (this.isAlive(caster) || (p.tacticEntry && p.tacticEntry.tactic && this.cmdClassOf(p.tacticEntry.tactic) === 1))) {
            this.entry('trigger', `${this.unitName(u)}的${p.label || '延迟效果'}发动`, { side: u.side, uid: u.uid });
            this.executePhase(caster, p.tacticEntry, p.phase, { actionUnit: u, trigger: 'pending', tacticOwner: caster, allowDeadOwner: true });
          }
        }
        u.pendingActions = remain;
      }
    }
    fireActionEnd(u) {
      const list = this.triggers.filter(x => x.on === 'actionEnd' && x.unit === u && this.isAlive(x.unit));
      for (const trig of list) {
        if (this.over) return;
        this.tryTrigger(trig, { owner: u, actionUnit: u });
      }
    }
    tryActiveTactics(u) {
      if (this.hasState(u, 'noActive')) {
        this.entry('control', `${this.unitName(u)}无法发动主动战法`, { side: u.side, uid: u.uid });
        return;
      }
      for (const t of u.tactics) {
        if (t.tactic.kind !== 'active') continue;
        if (this.over) return;
        /* 正在准备中的战法不能重复进入准备队列 */
        if (this.preparing.some(p => p.unit === u && p.tactic === t)) continue;
        const base = t.tactic.probability ? t.tactic.probability.max : 0;
        this.fireAttemptTriggers(u, t);
        const probInfo = { unit: u.hero.name, tactic: t.tactic.name, kind: '主动', base };
        const chance = this.activationChance(u, base, t, probInfo);
        const cText = pct(chance);
        if (!this.tacticReachOk(u, t.tactic, {})) {
          this.entry('tactic', `${this.unitName(u)}的有效距离内没有目标，${this.tacticName(t.tactic)}无法发动`, { side: u.side, uid: u.uid, fail: true });
          continue;
        }
        this.entry('tactic', `${this.unitName(u)}的${this.tacticName(t.tactic)}当前发动率为${cText}`, { side: u.side, uid: u.uid, probInfo });
        if (!this.roll(chance)) {
          this.entry('tactic', `${this.unitName(u)}未发动${this.tacticName(t.tactic)}`, { side: u.side, uid: u.uid, fail: true });
          continue;
        }
        let repeatCast = false;
        if (this.hasState(u, 'repeatCast')) {
          repeatCast = true;
          const st = this.getState(u, 'repeatCast');
          if (st) { st.duration = 0; }
          u.states = u.states.filter(x => x !== st);
        }
        if (t.tactic.prepare > 0) {
          /* 「开始准备战法时」：进入准备前触发（如【谋定后动】获得洞察、【胜兵求战】跳过准备）。
             注意这与「准备回合 prep」是两个概念：prep 是战斗开始前的部署阶段，prepareStart 是每次发动准备战法这一动作的起点。 */
          this.fireTriggers('prepareStart', u, { owner: u, actionUnit: u, tactic: t });
          const need = Math.max(1, Math.floor(toNum(t.tactic.prepare, 1)));
          const entry = { unit: u, tactic: t, round: this.round + need, repeatCast, skipMod: null, lastJudgeRound: null };
          entry.skipMod = this.pickPrepareSkipMod(u, t);
          /* 开始准备的当回合判定一次「跳过准备」（每回合仅判定一次） */
          this.judgePrepareSkip(u, t, entry);
          if (entry.round > this.round) {
            this.preparing.push(entry);
            this.entry('tactic', `${this.unitName(u)}开始准备${this.tacticName(t.tactic)}，将于第${entry.round}回合发动`, { side: u.side, uid: u.uid });
            continue;
          }
          this.entry('tactic', `${this.unitName(u)}的${this.tacticName(t.tactic)}跳过准备回合，直接发动！`, { side: u.side, uid: u.uid });
          this.castTacticWithTriggers(u, t, 'active', {}, repeatCast);
          continue;
        }
        this.entry('tactic', `${this.unitName(u)}发动${this.tacticName(t.tactic)}！`, { side: u.side, uid: u.uid });
        this.castTacticWithTriggers(u, t, 'active', {}, repeatCast);
      }
    }
    /* 成功发动一个主动/追击战法后的统一流程（时点划分）：
       ① attemptTactic = 试图发动（掷骰前，成功与否都触发）；
       ② beforeCast    = 成功发动、效果结算前（「发动前/发动时」类效果，如洞察、增伤、目标变更）；
       ③ afterTactic   = 效果结算后（「发动后」类效果，含友军 allyAura / 敌方 auraOpponent 光环）；
       ④ repeatCast    = 连发（再次发动，跳过准备）。 */
    castTacticWithTriggers(u, t, kind, ctx, repeatCast) {
      if (!u || this.over) return;
      const base = Object.assign({ kind }, ctx || {});
      this.fireBeforeCast(u, t, base);
      if (this.over || !this.isAlive(u)) return;
      this.executeTactic(u, t, kind, base);
      this.fireAfterCastAll(u, t);
      if (repeatCast && this.isAlive(u)) {
        this.entry('tactic', `${this.unitName(u)}的${this.tacticName(t.tactic)}再次发动（跳过准备）！`, { side: u.side, uid: u.uid });
        const again = Object.assign({}, base, { noRepeat: true, noRecast: true });
        this.fireBeforeCast(u, t, again);
        if (this.isAlive(u)) this.executeTactic(u, t, kind, again);
        this.fireAfterCastAll(u, t);
      } else if (!base.noRecast && !base.recast && !base.extraCast && this.isAlive(u)) {
        /* 「再次发动（跳过准备）」类增益（【赐剑长驱】【未雨绸缪】等）：
           本次战法成功发动并结算后，有几率/必定再发动一次，伤害与恢复按比例折算 */
        this.tryRecastMods(u, t, kind, base);
      }
    }
    /* 再次发动（跳过准备）：检查并消耗目标身上的再次发动修饰。
       m: { chance, growth, statScale, recastScale, scope:'active'|'chase'|'any', tacticDmg, firstPerRound, charges, duration, ignoreResPct, ownerUid } */
    tryRecastMods(u, t, kind, ctx) {
      if (this.over || !this.isAlive(u)) return;
      const mods = u.recastMods;
      if (!mods || !mods.length) return;
      const tactic = t.tactic || t;
      for (const m of mods.slice()) {
        if (this.over) return;
        if (m.duration === 0) continue;
        if (m.charges != null && m.charges <= 0) continue;
        const scope = m.scope || 'active';
        if (scope !== 'any' && scope !== kind) continue;
        if (m.tacticDmg && tacticDamageKind(tactic) !== m.tacticDmg) continue;
        /* 「每回合首次成功发动」：同一回合只在第一次成功发动后判定一次 */
        if (m.firstPerRound) {
          u._recastRound = u._recastRound || {};
          const k = (m.tacticId != null ? 't' + m.tacticId : 's' + (m.sourceName || '')) + ':' + kind;
          if (u._recastRound[k] === this.round) continue;
          u._recastRound[k] = this.round;
        }
        /* 受谋略影响的几率：以施加该修饰的施法者（即战法携带者）的谋略计算 */
        const ownerUnit = (m.ownerUid && this.byUid[m.ownerUid]) || u;
        let chance = toNum(m.chance, 1);
        if (m.growth) chance += m.growth * ((ownerUnit.stats[m.statScale || 'ruse'] || 0) - 80);
        chance = clamp(chance, 0, 1);
        if (chance < 1) {
          const probInfo = { unit: u.hero.name, tactic: tactic.name, kind: '再次发动', base: chance };
          this.entry('trigger', `${this.unitName(u)}的【${m.sourceName || '再次发动'}】使${this.tacticName(tactic)}再次发动几率为${pct(chance)}`, { side: u.side, uid: u.uid, probInfo });
        }
        if (!this.roll(chance)) continue;
        if (m.charges != null) {
          m.charges -= 1;
          if (m.charges <= 0) m.duration = 0;
        }
        this.entry('tactic', `${this.unitName(u)}的${this.tacticName(tactic)}再次发动（跳过准备）！`, { side: u.side, uid: u.uid });
        const rctx = Object.assign({}, ctx, {
          recast: true, noRecast: true, noRepeat: true,
          recastScale: m.recastScale == null ? 1 : toNum(m.recastScale, 1),
          recastIgnoreResPct: toNum(m.ignoreResPct, 0)
        });
        this.fireBeforeCast(u, t, rctx);
        if (this.isAlive(u)) this.executeTactic(u, t, kind, rctx);
        this.fireAfterCastAll(u, t);
        break;
      }
    }
    fireAfterCastAll(u, t) {
      if (this.over || !this.isAlive(u)) return;
      this.fireTriggers('afterTactic', u, { owner: u, actionUnit: u, tactic: t });
      this.fireAllyAfterTactic(u, t);
      this.fireOpponentAfterTactic(u, t);
    }
    fireBeforeCast(u, tacticEntry, ctx) {
      if (this.over) return;
      const c = Object.assign({ owner: u, actionUnit: u, tactic: tacticEntry }, ctx || {});
      const list = this.triggers.filter(x => x.on === 'beforeCast' && (
        (x.unit === u && !x.phase.allyAura && !x.phase.auraOpponent) ||
        (x.phase.allyAura && this.isAlive(x.unit) && x.unit.side === u.side) ||
        (x.phase.auraOpponent && this.isAlive(x.unit) && x.unit.side !== u.side)));
      for (const trig of list) {
        if (this.over) return;
        this.tryTrigger(trig, c);
      }
    }
    /* 敌方「发动主动/追击战法后」的光环触发（如【俭仪蹈和】：敌军每次发动主动战法后…） */
    fireOpponentAfterTactic(actorUnit, tacticEntry) {
      const list = this.triggers.filter(x => x.on === 'afterTactic' && x.phase.auraOpponent && this.isAlive(x.unit) && x.unit.side !== actorUnit.side);
      for (const trig of list) {
        if (this.over) return;
        this.tryTrigger(trig, { actionUnit: actorUnit, tactic: tacticEntry, owner: actorUnit });
      }
    }
    /* 跳过准备回合：判断某条「跳过准备」修饰是否适用于本次要准备发动的战法 */
    prepareSkipApplies(m, tacticEntry) {
      if (!tacticEntry || !tacticEntry.tactic) return false;
      const t = tacticEntry.tactic;
      if (!(toNum(t.prepare, 0) > 0)) return false;
      const scope = m.scope || 'main';
      if (scope === 'main' || scope === 'mainActive' || scope === 'mainActiveChase') {
        if (tacticEntry.source !== 'main') return false;
      }
      if (scope === 'mainActive' || scope === 'mainActiveChase' || scope === 'active') {
        if (t.kind !== 'active') return false;
      }
      return true;
    }
    /* 多个「跳过准备」来源不可叠加：先到先得，锁定一个来源用于本次准备 */
    pickPrepareSkipMod(u, tacticEntry) {
      if (!u || !u.prepareMods || !u.prepareMods.length) return null;
      for (const m of u.prepareMods) {
        if (m.duration === 0) continue;
        if (m.charges != null && m.charges <= 0) continue;
        if (!this.prepareSkipApplies(m, tacticEntry)) continue;
        return m;
      }
      return null;
    }
    /* 「跳过N回合准备时间」判定：每个回合仅判定一次；判定成功后缩短准备排期（entry.round），
       减至当前回合即本次行动立即发动（提前1回合），否则进入后续回合再判定（长坂之吼 2 回合准备：两回合各判一次，总几率 1-(1-p)^2）。 */
    judgePrepareSkip(u, tacticEntry, entry) {
      if (!entry || entry.round <= this.round) return false;
      if (entry.lastJudgeRound === this.round) return false;
      entry.lastJudgeRound = this.round;
      let m = entry.skipMod;
      if (m && (m.duration === 0 || (m.charges != null && m.charges <= 0))) m = null;
      if (!m) m = this.pickPrepareSkipMod(u, tacticEntry);
      entry.skipMod = m;
      if (!m) return false;
      const chance = clamp(toNum(m.chance, 1), 0, 1);
      if (chance < 1) {
        const probInfo = { unit: u.hero.name, tactic: m.sourceName || '跳过准备', kind: '跳过准备', base: chance };
        this.entry('trigger', `${this.unitName(u)}的【${m.sourceName || '跳过准备'}】生效几率为${pct(chance)}`, { side: u.side, uid: u.uid, probInfo });
      }
      if (!this.roll(chance)) return false;
      const left = Math.max(0, entry.round - this.round);
      const skip = Math.min(left, Math.max(1, Math.floor(toNum(m.rounds, 1))));
      if (skip <= 0) return false;
      entry.round = Math.max(this.round, entry.round - skip);
      this.entry('tactic', `${this.unitName(u)}的【${m.sourceName || '跳过准备'}】生效，${this.tacticName(tacticEntry.tactic)}跳过${skip}回合准备时间`, { side: u.side, uid: u.uid });
      if (m.charges != null) {
        m.charges -= 1;
        if (m.charges <= 0) m.duration = 0;
      }
      return true;
    }
    /* 「下一个主动/追击战法」类增伤：战法结算完毕后消耗对应修饰 */
    consumeCastMods(u, kind) {
      if (!u || !u.mods || !u.mods.length) return;
      const hit = [];
      u.mods = u.mods.filter(m => {
        if (!m.consumeOnCast) return true;
        const match = m.consumeOnCast === kind || (m.consumeOnCast === 'activeChase' && (kind === 'active' || kind === 'chase'));
        if (match) { hit.push(m); return false; }
        return true;
      });
      if (hit.length) {
        this.entry('buff', `${this.unitName(u)}的【${hit[0].sourceName || '战法'}】增伤效果已随本次${kind === 'chase' ? '追击' : '主动'}战法消耗`, { side: u.side, uid: u.uid });
      }
    }
    activationChance(u, base, tacticEntry, out) {
      if (u.morale <= 0) {
        if (out) Object.assign(out, { morale: u.morale, moraleMult: 0, afterMorale: 0, bonus: 0, items: [], final: 0, zeroMorale: true });
        return 0;
      }
      const moraleMult = moraleMultOf(u.morale);
      const afterMorale = clamp(base * moraleMult, 0, 1);
      if (out) Object.assign(out, { morale: u.morale, moraleMult, afterMorale, bonus: 0, items: [] });
      let bonus = 0, setTo = 0;
      const used = [];
      for (const m of u.activationMods) {
        if ((!m.value && m.setTo == null) || m.duration === 0) continue;
        if (m.dmg && m.dmg !== u.mainDamageType) continue;
        /* 限定「战法本身」的伤害类型：如「攻击类主动战法发动率提升」只吃物理攻击类战法 */
        if (m.tacticDmg && (!tacticEntry || !tacticEntry.tactic || tacticDamageKind(tacticEntry.tactic) !== m.tacticDmg)) continue;
        if (m.rounds && m.rounds.indexOf(this.round) < 0) continue;
        if (m.names && (!tacticEntry || !tacticEntry.tactic || m.names.indexOf(tacticEntry.tactic.name) < 0)) continue;
        if (m.scope === 'main') {
          if (!tacticEntry || tacticEntry.source !== 'main') continue;
        } else if (m.scope === 'prepare') {
          if (!tacticEntry || !(tacticEntry.tactic && tacticEntry.tactic.prepare > 0)) continue;
        } else if (m.scope === 'mainActiveChase') {
          if (!tacticEntry || tacticEntry.source !== 'main') continue;
          if (!tacticEntry.tactic || (tacticEntry.tactic.kind !== 'active' && tacticEntry.tactic.kind !== 'chase')) continue;
        } else if (m.scope === 'active') {
          if (tacticEntry && tacticEntry.tactic && tacticEntry.tactic.kind !== 'active') continue;
        } else if (m.scope === 'chase') {
          if (tacticEntry && tacticEntry.tactic && tacticEntry.tactic.kind !== 'chase') continue;
        }
        bonus += m.value;
        if (m.setTo != null) setTo = Math.max(setTo, toNum(m.setTo, 0));
        if (out) out.items.push({ source: m.sourceName || '发动率加成', value: m.value, scope: m.scope || 'all' });
        if (m.charges != null) used.push(m);
      }
      for (const m of used) {
        m.charges -= 1;
        if (m.charges <= 0) m.duration = 0;
      }
      let final = clamp(base * moraleMultOf(u.morale) + bonus, 0, 1);
      if (setTo > 0) final = Math.max(final, clamp(setTo, 0, 1));
      if (out) Object.assign(out, { bonus, final });
      return final;
    }
    chanceWithMorale(u, base, out) {
      if (base == null) return 1;
      if (u.morale <= 0) {
        if (out) Object.assign(out, { base, morale: u.morale, moraleMult: 0, final: 0, zeroMorale: true });
        return 0;
      }
      const moraleMult = moraleMultOf(u.morale);
      const final = clamp(base * moraleMult, 0, 1);
      if (out) Object.assign(out, { base, morale: u.morale, moraleMult, final });
      return final;
    }
    roll(chance) { return this.rng() < chance; }
    doNormalAttack(u) {
      if (this.hasState(u, 'noNormalAttack')) {
        this.entry('attack', `${this.unitName(u)}受【不攻】效果影响，无法进行普通攻击`, { side: u.side, uid: u.uid });
        return;
      }
      const combo = this.hasState(u, 'combo');
      const times = combo ? 2 : 1;
      for (let i = 0; i < times; i++) {
        if (!this.isAlive(u) || this.over) return;
        const target = this.selectNormalTarget(u);
        if (!target) {
          this.entry('attack', `${this.unitName(u)}由于射程不足，无法进行普通攻击`, { side: u.side, uid: u.uid });
          return;
        }
        if (i > 0) this.entry('attack', `${this.unitName(u)}【连击】再次发动普通攻击`, { side: u.side, uid: u.uid });
        this.performNormalHit(u, target, i);
      }
    }
    performNormalHit(u, target, idx) {
      u.statsCount.normalAttacks++;
      this.tacticStatOf(u, 'normal').casts++;
      this.entry('attack', `${this.unitName(u)}对${this.unitName(target)}发动普通攻击`, { side: u.side, uid: u.uid, targetUid: target.uid });
      const res = this.dealDamage(u, target, {
        kind: 'normal', dmgType: 'phys', rate: 1, random: true,
        tacticName: '普通攻击', main: true, tacticId: 'normal', tacticOwnerUid: u.uid
      });
      /* 规避（或目标已失效）时本次攻击无效：不触发追击、反击、分兵、散射等一切依赖命中/造成伤害的后续效果 */
      if (res.hit) {
        this.fireAfterNormal(u, target);
        this.triggerCondDots(u, 'normal');
        this.triggerCondDots(target, 'normal');
        this.fireChase(u, target);
        if (this.isAlive(target)) this.tryCounter(target, u);
        this.triggerSplit(u, target);
        if (u.scatterTrait && !u.scatterUsed) {
          u.scatterUsed = true;
          const pool = this.livingEnemies(u.side).filter(x => x !== target);
          const extra = sample(pool, 2, this.rng);
          for (const ex of extra) {
            this.entry('attack', `${this.unitName(u)}【散射】波及${this.unitName(ex)}`, { side: u.side, uid: u.uid, targetUid: ex.uid });
            this.dealDamage(u, ex, { kind: 'split', dmgType: 'phys', rate: 0.4, tacticName: '散射', noEvadeCounter: true, tacticId: 'normal', tacticOwnerUid: u.uid });
          }
        }
      }
    }
    fireChase(u, target) {
      for (const t of u.tactics) {
        if (t.tactic.kind !== 'chase') continue;
        if (this.over) return;
        if (!this.isAlive(target)) return;
        const base = t.tactic.probability ? t.tactic.probability.max : 0;
        this.fireAttemptTriggers(u, t);
        const probInfo = { unit: u.hero.name, tactic: t.tactic.name, kind: '追击', base };
        const chance = this.activationChance(u, base, t, probInfo);
        this.entry('chase', `${this.unitName(u)}的${this.tacticName(t.tactic)}发动率为${pct(chance)}`, { side: u.side, uid: u.uid, probInfo });
        if (this.roll(chance)) {
          if (!this.tacticReachOk(u, t.tactic, { attackTarget: target })) {
            this.entry('chase', `${this.unitName(u)}的有效距离内没有目标，${this.tacticName(t.tactic)}未能生效`, { side: u.side, uid: u.uid, fail: true });
            continue;
          }
          this.entry('chase', `${this.unitName(u)}发动${this.tacticName(t.tactic)}！`, { side: u.side, uid: u.uid });
          let chRe = false;
          if (this.hasState(u, 'repeatCast')) {
            chRe = true;
            const rst = this.getState(u, 'repeatCast');
            if (rst) rst.duration = 0;
            u.states = u.states.filter(x => x !== rst);
          }
          this.castTacticWithTriggers(u, t, 'chase', { attackTarget: target }, chRe);
        } else {
          this.entry('chase', `${this.unitName(u)}未发动${this.tacticName(t.tactic)}`, { side: u.side, uid: u.uid, fail: true });
        }
      }
    }
    tryCounter(target, attacker) {
      if (!this.isAlive(target) || !this.isAlive(attacker)) return;
      const st = this.getState(target, 'counter');
      if (!st) return;
      this.entry('counter', `${this.unitName(target)}反击${this.unitName(attacker)}`, { side: target.side, uid: target.uid, targetUid: attacker.uid });
      this.dealDamage(target, attacker, {
        kind: 'counter', dmgType: 'phys', rate: st.rate || 1, tacticName: '反击', ignoreDistance: true, noChase: true,
        tacticId: st.tacticId == null ? 'normal' : st.tacticId,
        tacticOwnerUid: st.tacticOwnerUid || target.uid
      });
    }
    triggerSplit(u, target) {
      const st = this.getState(u, 'split');
      if (!st) return;
      const enemies = this.livingEnemies(u.side).filter(x => Math.abs(x.posIndex - target.posIndex) === 1);
      for (const ex of enemies) {
        this.entry('split', `${this.unitName(u)}【分兵】波及${this.unitName(ex)}`, { side: u.side, uid: u.uid, targetUid: ex.uid });
        this.dealDamage(u, ex, {
          kind: 'split', dmgType: 'phys', rate: st.rate || 0.4, tacticName: '分兵', noEvadeCounter: true,
          tacticId: st.tacticId == null ? 'normal' : st.tacticId,
          tacticOwnerUid: st.tacticOwnerUid || u.uid
        });
      }
    }
    tickRestHeals(u) {
      if (!u.restHeals.length && !u.hotHeals.length) return;
      for (const h of u.restHeals.slice()) {
        const src = this.byUid[h.sourceUid] || h.sourceUnit;
        this.doHeal(src, u, h.rate, { sourceName: h.sourceName, mode: 'rest', tacticId: h.tacticId, tacticOwnerUid: h.tacticOwnerUid });
      }
      for (const h of u.hotHeals.slice()) {
        if (h.duration === 0) continue;
        const src = this.byUid[h.sourceUid] || h.sourceUnit;
        this.doHeal(src, u, h.rate, { sourceName: h.sourceName, mode: 'hot', tacticId: h.tacticId, tacticOwnerUid: h.tacticOwnerUid });
      }
    }

    /* ---------------- 战法触发 ---------------- */
    fireTriggers(on, unit, ctx, onlyTactic) {
      if (this.over) return;
      const list = this.triggers.filter(x => x.on === on && x.unit === unit &&
        !(x.phase.allyAura && (on === 'actionStart' || on === 'afterTactic')) &&
        /* 敌方光环（auraOpponent）只在「敌方」发动时由 fireOpponentAfterTactic 派发，不能算作自身发动 */
        !(x.phase.auraOpponent && (on === 'afterTactic' || on === 'beforeCast')) &&
        (!onlyTactic || x.tactic === onlyTactic));
      for (const trig of list) this.tryTrigger(trig, ctx);
    }
    /* 友军（含自己）行动开始时触发的「己方全体光环」阶段，按实际行动者传入 actionUnit 供位置筛选 */
    fireAllyActionStart(actionUnit) {
      const list = this.triggers.filter(x => x.on === 'actionStart' && x.phase.allyAura && this.isAlive(x.unit) && x.unit.side === actionUnit.side);
      for (const trig of list) {
        if (this.over) return;
        this.tryTrigger(trig, { actionUnit });
      }
    }
    /* 友军（含自己）成功发动主动/追击战法后触发的「己方全体光环」阶段（如【勠力同心】按大营发动触发） */
    fireAllyAfterTactic(actorUnit, tacticEntry) {
      const list = this.triggers.filter(x => x.on === 'afterTactic' && x.phase.allyAura && this.isAlive(x.unit) && x.unit.side === actorUnit.side);
      for (const trig of list) {
        if (this.over) return;
        this.tryTrigger(trig, { actionUnit: actorUnit, tactic: tacticEntry, owner: actorUnit });
      }
    }
    phaseChanceBase(u, phase, trig) {
      let base = phase.chance;
      if (base == null) return null;
      if (phase.chanceGrowth && phase.chanceScale) {
        const ref = phase.chanceBaseAttr == null ? 80 : toNum(phase.chanceBaseAttr, 80);
        base += phase.chanceGrowth * ((u.stats[phase.chanceScale] || 0) - ref);
      }
      if (phase.chancePerRound) base += phase.chancePerRound * Math.max(0, this.round - 1);
      /* 几率随累计生效次数递增（如【皇裔流离】：每生效3次后几率提升5%，可叠加） */
      if (phase.chanceRamp && trig) {
        const rp = phase.chanceRamp;
        const n = toNum(trig._rampCount, 0);
        base += toNum(rp.add, 0.05) * Math.floor(n / Math.max(1, toNum(rp.every, 3)));
      }
      return Math.max(0, Math.min(1, base));
    }
    tryTrigger(trig, ctx) {
      if (this.over) return;
      if (!this.isAlive(trig.unit) && !trig.allowDeadOwner) return;
      ctx = ctx || {};
      const phase = trig.phase;
      if (trig.left != null && trig.left <= 0) return;
      if (!this.inWindow(phase)) return;
      if (phase.on === 'prepareStart' && !ctx.rescue && trig._rescueRound === this.round &&
        (trig._rescueTacticId == null || (ctx.tactic && ctx.tactic.tactic && String(ctx.tactic.tactic.id) === String(trig._rescueTacticId)))) return;
      /* 同一次伤害连锁中同一触发条目只触发一次：防止两个「受击反击」战法互相触发无限对轰。
         新的顶层伤害事件（每次结算伤害）都会开启新的连锁编号，因此正常的逐次反伤不受影响。 */
      if (this.dmgDepth > 0 && trig._chainId === this.dmgChainId) return;
      if (phase.require && !this.requireOk(phase.require, trig.unit)) return;
      if (phase.posOnly || phase.posIn) {
        const posUnit = ctx.actionUnit || ctx.damaged || ctx.owner || trig.unit;
        if (!posUnit) return;
        if (phase.posOnly && posUnit.posKey !== phase.posOnly) return;
        if (phase.posIn && phase.posIn.indexOf(posUnit.posKey) < 0) return;
      }
      if (phase.ifTacticKinds) {
        const tk = ctx.tactic && ctx.tactic.tactic ? ctx.tactic.tactic.kind : null;
        if (!tk || phase.ifTacticKinds.indexOf(tk) < 0) return;
      }
      /* 限定实际行动者身上仍带有本战法施加的增益（如【尽言直谏】：持续时间内任一战法发动） */
      if (phase.ifActorHasOwnBuff) {
        const au = ctx.actionUnit || null;
        if (!au) return;
        const tid = trig.tactic.tactic.id;
        const has = (au.activationMods || []).some(m => m.tacticId === tid && m.duration !== 0) ||
          (au.mods || []).some(m => m.tacticId === tid && m.duration !== 0);
        if (!has) return;
      }
      /* 限定受击来源类型（如【垒实迎击】只在受到普通攻击伤害时触发） */
      if (phase.ifDamageKind) {
        const info = ctx.damageInfo;
        const dk = info && info.opts && info.opts.kind;
        if (dk !== phase.ifDamageKind) return;
      }
      if (phase.ifMainTactic && (!ctx.tactic || ctx.tactic.source !== 'main')) return;
      if (phase.ifPrepared) {
        const pt = ctx.tactic && ctx.tactic.tactic ? toNum(ctx.tactic.tactic.prepare, 0) : 0;
        if (!(pt > 0)) return;
      }
      if (phase.ifHpBelow != null) {
        /* 按受触发对象（受击者/行动者/施法者）当前兵力占初始比例判定 */
        const hu = ctx.damaged || ctx.actionUnit || ctx.caster || ctx.owner || trig.unit;
        const ratio = hu && hu.initialTroops ? hu.troops / hu.initialTroops : 1;
        if (ratio >= toNum(phase.ifHpBelow, 1)) return;
      }
      if (phase.ifActorNames) {
        const au = ctx.actionUnit || ctx.caster || ctx.owner || null;
        if (!au) return;
        const okStar = phase.ifActorStarMin == null || heroStar(au.hero) >= phase.ifActorStarMin;
        const okName = phase.ifActorNames.indexOf(au.hero.name) >= 0 && okStar;
        if (!okName && !(phase.ifActorSelf && au === trig.unit)) return;
      }
      if (phase.requireSameTroop != null && this.teamSameTroop(trig.unit) !== !!phase.requireSameTroop) return;
      if (phase.requireOwnMod && !trig.unit.mods.some(m => m.tacticId === trig.tactic.tactic.id && m.duration !== 0)) return;
      if (phase.damagedPos && ctx.damaged && ctx.damaged.posKey !== phase.damagedPos) return;
      if (phase.onlyEnemySource && (!ctx.source || ctx.source.side === trig.unit.side)) return;
      if (phase.ifAttemptKind || phase.ifAttemptKinds) {
        const at = ctx.attemptedTactic;
        const ak = at && at.tactic ? at.tactic.kind : null;
        const need = phase.ifAttemptKinds || [phase.ifAttemptKind];
        if (need.indexOf(ak) < 0) return;
      }
      if (phase.everyAttempts) {
        const step = Math.max(1, Math.floor(toNum(phase.everyAttempts, 1)));
        trig.unit._attemptCnt = trig.unit._attemptCnt || {};
        const n = (trig.unit._attemptCnt[trig.key] || 0) + 1;
        trig.unit._attemptCnt[trig.key] = n;
        if (n % step !== 0) return;
      }
      let countHit = false;
      if (phase.countKey) {
        trig.unit._teamCnt = trig.unit._teamCnt || {};
        const n = (trig.unit._teamCnt[phase.countKey] || 0) + 1;
        trig.unit._teamCnt[phase.countKey] = n;
        if (phase.everyN) {
          const step = Math.max(1, Math.floor(toNum(phase.everyN, 1)));
          if (n % step === 0) countHit = true;
        }
        /* 仅指定「每 N 次触发」而未单独配置 everyEffects 的阶段（如【正始之变】【蛮王御众】）：
           未到 Nth 次时整段不结算，避免变成每次伤害都触发 */
        if (phase.everyN && !phase.everyEffects && !countHit) return;
      }
      if (phase.everyTimes) {
        trig.unit._timesCnt = trig.unit._timesCnt || {};
        const n = (trig.unit._timesCnt[trig.key] || 0) + 1;
        trig.unit._timesCnt[trig.key] = n;
        const step = Math.max(1, Math.floor(toNum(phase.everyTimes, 1)));
        if (n % step !== 0) return;
        if (phase.armNextRound) {
          trig.unit._armed = trig.unit._armed || {};
          trig.unit._armed[phase.armKey || (trig.tactic.tactic.id + ':armed')] = this.round + 1;
          return;
        }
      }
      if (phase.ifDmgType) {
        const info = ctx.damageInfo;
        const dt = info && (info.dmgType || (info.opts && info.opts.dmgType) || (info.detail && info.detail.dmgType));
        if (dt !== phase.ifDmgType) return;
      }
      if (phase.ifTacticNames) {
        const info = ctx.damageInfo;
        const tn = info && info.opts && info.opts.tacticName;
        if (!tn || !phase.ifTacticNames.includes(tn)) return;
      }
      if (phase.ifSourceControl) {
        const s = ctx.source;
        if (!s || !this.hasControl(s, phase.ifSourceControl)) return;
      }
      if (phase.firstDotHitPerRound) {
        const info = ctx.damageInfo;
        const t = ctx.damaged;
        if (!t || !info || !info.opts || info.opts.kind !== 'dot') return;
        if (t.dotHitRound === this.round) return;
        t.dotHitRound = this.round;
      }
      const eventTarget = ctx.damaged || ctx.eventTarget || null;
      if (phase.lockTargets) {
        const locked = trig.tactic.lockedTargets;
        if (locked && locked.length && eventTarget && locked.indexOf(eventTarget) < 0) return;
      }
      if (phase.actedOnly) {
        if (!eventTarget || eventTarget.actedRound !== this.round) return;
      }
      if (phase.oncePerRoundPerTarget && eventTarget) {
        eventTarget._trigRound = eventTarget._trigRound || {};
        if (eventTarget._trigRound[trig.key] === this.round) return;
        eventTarget._trigRound[trig.key] = this.round;
      }
      if (phase.oncePerRound) {
        trig.unit._trigRound = trig.unit._trigRound || {};
        if (trig.unit._trigRound[trig.key] === this.round) return;
        trig.unit._trigRound[trig.key] = this.round;
      }
      /* 按本次受击的「净伤害提升幅度」分档判定（如【避锐治气】：每满 50% 一档，每档独立 50% 判定） */
      let dmgTiers = 0;
      if (phase.dmgBoostTiers) {
        const info = ctx.damageInfo;
        const detail = info && info.detail;
        let net = 0;
        if (detail && Array.isArray(detail.mods)) {
          for (const m of detail.mods) {
            if (!m || !m.value) continue;
            if (m.source === '兵种克制' || m.source === '直射' || m.source === 'DOT加成') continue;
            net += m.value;
          }
        }
        const step = toNum(phase.tierStep, 0.5);
        dmgTiers = Math.floor(net / step + 1e-6);
        if (dmgTiers <= 0) return;
        this.entry('trigger', `${this.unitName(trig.unit)}的${this.tacticName(trig.tactic.tactic)}：受击方伤害提升幅度净值为${pct(net)}，每50%一档共${dmgTiers}次判定`, { side: trig.unit.side, uid: trig.unit.uid });
      }
      const actor = phase.actorSource && ctx.source && this.isAlive(ctx.source) ? ctx.source
        : (phase.actorDamaged && ctx.damaged && this.isAlive(ctx.damaged) ? ctx.damaged : trig.unit);
      const runPhase = (chancePassed) => {
        if (this.dmgDepth > 0) trig._chainId = this.dmgChainId;
        const baseCtx = Object.assign({ kind: trig.tactic.tactic.kind, trigger: trig.on, chancePassed, eventTarget, lockedTargets: trig.tactic.lockedTargets, linkedTargets: trig.linkedTargets || null, allowDeadOwner: !!trig.allowDeadOwner }, ctx, { tacticOwner: trig.unit });
        if (phase.perTarget) {
          /* 以每个目标自身为施法者依次结算（如我方群体每人各自恢复并各抽一名敌军降伤） */
          const list = (trig.tactic.lockedTargets && trig.tactic.lockedTargets.length)
            ? trig.tactic.lockedTargets.slice()
            : this.resolveTargets(trig.unit, phase.target || {}, { defaultDistance: this.tacticDistance(trig.unit, trig.tactic.tactic) });
          for (const t of list) {
            if (this.over) break;
            if (!this.isAlive(t)) continue;
            this.executePhase(t, trig.tactic, phase, baseCtx);
          }
        } else {
          this.executePhase(actor, trig.tactic, phase, baseCtx);
          /* 联合作战（如【当阳之威XP】军士自身与指定友军赵云/张飞一同出手）：指定友军在此时各自按其属性发动一次 */
          if (!this.over && phase.jointAllyNames && phase.jointAllyNames.length && actor === trig.unit && this.isAlive(trig.unit)) {
            for (const ally of this.livingTeam(trig.unit.side)) {
              if (this.over) break;
              if (ally === trig.unit) continue;
              if (phase.jointAllyNames.indexOf(ally.hero.name) < 0) continue;
              if (phase.jointAllyStarMin != null && heroStar(ally.hero) < phase.jointAllyStarMin) continue;
              this.entry('trigger', `${this.unitName(ally)}响应${this.unitName(trig.unit)}的${this.tacticName(trig.tactic.tactic)}，一同出手`, { side: ally.side, uid: ally.uid });
              this.executePhase(ally, trig.tactic, phase, Object.assign({}, baseCtx, { jointActor: true }));
            }
          }
        }
        if (countHit && phase.everyEffects && !runPhase._didEvery) {
          runPhase._didEvery = true;
          const evPhase = { target: phase.everyTarget || phase.target, effects: phase.everyEffects, pickOne: !!phase.everyPickOne };
          this.executePhase(trig.unit, trig.tactic, evPhase, baseCtx);
        }
        if (phase.stackBurst && !runPhase._didBurst) {
          const sb = phase.stackBurst;
          const own = trig.unit.mods.filter(m => m.tacticId === trig.tactic.tactic.id && m.duration !== 0 && (!sb.side || m.side === sb.side) && (!sb.dtype || m.dtype === sb.dtype));
          if (own.length >= toNum(sb.count, 3)) {
            runPhase._didBurst = true;
            trig.unit.mods = trig.unit.mods.filter(m => !(m.tacticId === trig.tactic.tactic.id && (!sb.side || m.side === sb.side) && (!sb.dtype || m.dtype === sb.dtype)));
            this.entry('trigger', `${this.unitName(trig.unit)}的${this.tacticName(trig.tactic.tactic)}叠加至${own.length}层，触发额外效果`, { side: trig.unit.side, uid: trig.unit.uid });
            this.executePhase(trig.unit, trig.tactic, { target: sb.target || phase.target, effects: sb.effects || [] }, baseCtx);
          }
        }
        if (trig.left != null) trig.left -= 1;
      };
      let repeat = Math.max(1, Math.floor(toNum(phase.repeat, 1)));
      let independentProb = !!phase.independentProb;
      if (dmgTiers > 0) { repeat = dmgTiers; independentProb = true; }
      const subject = () => eventTarget || ctx.actionUnit || ctx.caster || trig.unit;
      const logChance = () => {
        const base = this.phaseChanceBase(trig.unit, phase, trig);
        const probInfo = { unit: trig.unit.hero.name, tactic: trig.tactic.tactic.name, kind: '指挥/被动生效', base };
        const chance = this.chanceWithMorale(trig.unit, base, probInfo);
        if (phase.chance !== 1) {
          const subj = subject();
          this.entry('trigger', `${this.unitName(subj)}来自${this.unitName(trig.unit)}的${this.tacticName(trig.tactic.tactic)}当前生效几率为${pct(chance)}`, { side: trig.unit.side, uid: trig.unit.uid, targetUid: subj.uid, fail: false, probInfo });
        }
        return { chance, probInfo };
      };
      /* 判定通过：官方输出「【目标】执行来自【施法者】的【战法】效果！」 */
      const logExec = () => {
        const subj = subject();
        this.entry('trigger', `${this.unitName(subj)}执行来自${this.unitName(trig.unit)}的${this.tacticName(trig.tactic.tactic)}效果！`, { side: trig.unit.side, uid: trig.unit.uid, targetUid: subj.uid });
      };
      /* 判定失败：官方格式「XX的【战法】对YY没有生效」 */
      const failTarget = eventTarget || ctx.actionUnit || ctx.caster || null;
      const logFail = () => {
        if (!failTarget) return;
        this.entry('trigger', `${this.unitName(trig.unit)}的${this.tacticName(trig.tactic.tactic)}对${this.unitName(failTarget)}没有生效`, { side: trig.unit.side, uid: trig.unit.uid, targetUid: failTarget.uid, fail: true });
      };
      const bumpRamp = () => {
        if (phase.chanceRamp) trig._rampCount = toNum(trig._rampCount, 0) + 1;
      };
      if (repeat > 1 && independentProb) {
        for (let r = 0; r < repeat; r++) {
          if (this.over) return;
          if (phase.chance != null) {
            const { chance } = logChance();
            if (!this.roll(chance)) { logFail(); continue; }
            bumpRamp();
            logExec();
          }
          runPhase(true);
        }
        return;
      }
      let chancePassed = false;
      if (phase.chance != null && !phase.independent) {
        const { chance } = logChance();
        if (!this.roll(chance)) { logFail(); return; }
        bumpRamp();
        logExec();
        chancePassed = true;
      }
      for (let r = 0; r < repeat; r++) {
        if (this.over) return;
        runPhase(chancePassed);
      }
    }
    fireAttemptTriggers(caster, tactic) {
      // 每次掷发动率都记一次判定，比对时用 casts/tries 反推实际发动率
      this.tacticStatOf(caster, tactic.tactic.id).tries++;
      const list = this.triggers.filter(x => x.on === 'attemptTactic' && this.isAlive(x.unit) &&
        (x.unit === caster || (x.phase.aura && x.unit.side === caster.side)));
      for (const trig of list) this.tryTrigger(trig, { caster, actionUnit: caster, attemptedTactic: tactic });
      /* 敌方「试图发动战法时」的光环触发（如【密谋定蜀】：敌军试图发动追击战法时受妖术诅咒） */
      const enemyList = this.triggers.filter(x => x.on === 'attemptTactic' && this.isAlive(x.unit) &&
        x.phase.auraOpponent && x.unit.side !== caster.side);
      for (const trig of enemyList) {
        if (this.over) return;
        this.tryTrigger(trig, { caster, actionUnit: caster, attemptedTactic: tactic });
      }
    }
    fireBeforeDamaged(target, source, ctx) {
      const list = this.triggers.filter(x => x.on === 'beforeDamaged' && this.isAlive(x.unit) && (x.unit === target || (x.phase.allyAura && x.unit.side === target.side)));
      for (const trig of list) {
        if (this.over) return;
        this.tryTrigger(trig, Object.assign({ damaged: target, source }, ctx || {}));
      }
    }
    fireAfterNormal(attacker, target) {
      const list = this.triggers.filter(x => x.on === 'afterNormal' && this.isAlive(x.unit) && (
        (x.unit === attacker && !x.phase.auraOpponent) ||
        (x.phase.aura && x.unit.side === attacker.side) ||
        (x.phase.auraOpponent && x.unit.side !== attacker.side)));
      for (const trig of list) this.tryTrigger(trig, { normalAttacker: attacker, attackTarget: target, source: attacker, actionUnit: attacker });
    }
    fireDealtDamage(source, target, info) {
      /* aura：己方全体造成伤害时；auraOpponent：敌方造成伤害时；否则只有伤害来源自身 */
      const list = this.triggers.filter(x => x.on === 'dealtDamage' && this.isAlive(x.unit) && (
        (x.phase.aura && x.unit.side === source.side) ||
        (x.phase.auraOpponent && x.unit.side !== source.side) ||
        (!x.phase.aura && !x.phase.auraOpponent && x.unit === source)));
      for (const trig of list) {
        if (this.over) return;
        this.tryTrigger(trig, { source, damaged: target, damageInfo: info });
      }
    }
    fireDamaged(target, source, info) {
      const list = this.triggers.filter(x => x.on === 'damaged' && (x.unit.side === target.side));
      for (const trig of list) {
        if (this.over) return;
        if ((trig.phase.selfDamagedOnly || (trig.phase.target && trig.phase.target.selfOnly)) && trig.unit !== target) continue;
        if (trig.phase.damagedPos && target.posKey !== trig.phase.damagedPos) continue;
        this.tryTrigger(trig, { damaged: target, source, damageInfo: info });
      }
      const enemyList = this.triggers.filter(x => x.on === 'enemyDamaged' && x.unit.side !== target.side && this.isAlive(x.unit));
      for (const trig of enemyList) this.tryTrigger(trig, { damaged: target, source, damageInfo: info });
      this.checkHpThreshold(target);
    }
    /* 负面效果施加前拦截（如【审时定计】）：返回 true 表示抵御/取消本次负面 */
    beforeNegative(target, kind, meta) {
      if (!target || this.over) return false;
      const list = this.triggers.filter(x => x.on === 'beforeNegative' && this.isAlive(x.unit));
      for (const trig of list) {
        const phase = trig.phase;
        const isAllySide = trig.unit.side === target.side;
        const side = phase.interceptSide || 'enemy';
        if (side === 'ally' && !isAllySide) continue;
        if (side === 'enemy' && isAllySide) continue;
        if (phase.interceptTypes && phase.interceptTypes.length) {
          const types = phase.interceptTypes;
          const cat = (meta && meta.category) || '';
          const hit = types.indexOf('anyNegative') >= 0 || types.indexOf(kind) >= 0 || (cat && types.indexOf(cat) >= 0);
          if (!hit) continue;
        }
        if (phase.interceptStats && (!meta || phase.interceptStats.indexOf(meta.stat) < 0)) continue;
        if (phase.window && !this.inWindow(phase)) continue;
        if (phase.chance != null) {
          const ch = this.chanceWithMorale(trig.unit, this.phaseChanceBase(trig.unit, phase));
          if (!this.roll(ch)) continue;
        }
        let cancelled = false;
        if (phase.cancel) {
          cancelled = true;
          this.entry('control', `${this.unitName(target)}的${kind === 'statDown' ? '属性下降' : (meta && meta.name) || '负面效果'}被${this.unitName(trig.unit)}的${this.tacticName(trig.tactic.tactic)}抵御`, { side: target.side, uid: target.uid });
        }
        if ((phase.effects || []).length) {
          const ctx = { eventTarget: target, source: null, kind: trig.tactic.tactic.kind, trigger: 'beforeNegative', tacticOwner: trig.unit };
          this.executePhase(trig.unit, trig.tactic, phase, ctx);
        }
        if (cancelled) return true;
      }
      return false;
    }
    /* 属性提升/下降生效前触发（如【举贤决机】）：每次单属性变化单独判定，不合并四维 */
    fireAttrChange(target, val, opt) {
      if (!target || this.round < 1) return;
      const kind = val > 0 ? 'attrUp' : 'attrDown';
      const list = this.triggers.filter(x => x.on === kind && this.isAlive(x.unit) &&
        (kind === 'attrUp' ? x.unit.side === target.side : x.unit.side !== target.side));
      for (const trig of list) {
        if (this.over) return;
        this.tryTrigger(trig, { eventTarget: target, stat: opt && opt.stat, value: val, sourceName: opt && opt.sourceName });
      }
    }
    checkHpThreshold(u) {
      if (!this.isAlive(u)) return;
      const ratio = u.troops / u.initialTroops;
      for (const trig of this.triggers.filter(x => x.on === 'hpThreshold' && x.unit === u)) {
        const key = trig.tactic.tactic.id;
        u.hpTriggered[key] = u.hpTriggered[key] || {};
        const thresholds = trig.phase.threshold != null ? [toNum(trig.phase.threshold, 0)] : (Array.isArray(RULES.trigger.hpThresholds) ? RULES.trigger.hpThresholds : [0.9, 0.8, 0.7, 0.6]);
        for (const th of thresholds) {
          if (ratio <= th && !u.hpTriggered[key][th] && this.inWindow(trig.phase)) {
            u.hpTriggered[key][th] = true;
            this.entry('trigger', `${this.unitName(u)}兵力首次低于${pct(th)}，${this.tacticName(trig.tactic.tactic)}触发`, { side: u.side, uid: u.uid });
            this.tryTrigger(trig, { damaged: u, source: null, trigger: 'hpThreshold' });
          }
        }
      }
    }
    inWindow(phase) {
      const w = phase && phase.window;
      if (!w) return true;
      if (w.maxRound && this.round > w.maxRound) return false;
      if (w.minRound && this.round < w.minRound) return false;
      if (Array.isArray(w.rounds) && !w.rounds.includes(this.round)) return false;
      if (w.every && this.round % w.every !== 0) return false;
      return true;
    }
    requireOk(req, u, ctx) {
      if (!req) return true;
      const list = Array.isArray(req) ? req : String(req).split(/[,+]/);
      return list.every(raw => {
        const r = String(raw).trim();
        if (!r) return true;
        if (r === 'systemsDiffer') return new Set(u.team.heroes.map(h => h.system)).size === 3;
        if (r === 'baseDistancesDiffer') return new Set(u.team.heroes.map(h => h.baseDistance)).size === 3;
        if (r === 'posFront') return u.posKey === 'front';
        if (r === 'posMid') return u.posKey === 'mid';
        if (r === 'posRear') return u.posKey === 'rear';
        if (r === 'allFemale') return u.team.heroes.every(h => ((h.hero || {}).sex || '') === '女');
        if (r === 'moraleHigh') return toNum(u.morale, 100) >= 100;
        if (r === 'onlyBowAndCavalry') return u.team.heroes.every(h => h.system === '弓' || h.system === '骑');
        if (r === 'enemyMoraleLower' || r === 'enemyMoraleNotLower') {
          const enemies = ((ctx && ctx.enemies) || this.livingEnemies(u.side)).filter(x => this.isAlive(x));
          if (!enemies.length) return false;
          const anyLower = enemies.some(x => toNum(x.morale, 100) < toNum(u.morale, 100));
          return r === 'enemyMoraleLower' ? anyLower : !anyLower;
        }
        return true;
      });
    }
    /* 该战法此刻是否有可作用的目标（不做随机取样，避免扰动 rng 序列）。
       只看「对敌」类效果：有效距离内没有存活敌军 → 返回 false。 */
    tacticReachOk(u, tactic, ctx) {
      if (!tactic || !tactic.phases) return true;
      const cd = ctx && ctx.tacticDistance != null ? toNum(ctx.tacticDistance, 0) : this.tacticDistance(u, tactic);
      let sawEnemySpec = false;
      let enemyInRange = null;
      const hasEnemyInRange = () => {
        if (enemyInRange == null) {
          enemyInRange = this.livingEnemies(u.side)
            .filter(x => !this.hasState(x, 'untargetable') && this.distanceBetween(u, x) <= cd).length > 0;
        }
        return enemyInRange;
      };
      for (const p of tactic.phases) {
        if (p.on !== 'activate') continue;
        if (p.require && !this.requireOk(p.require, u)) continue;
        for (const eff of (p.effects || [])) {
          const spec = eff.target || p.target || {};
          const side = spec.side;
          if (side === 'attackTarget') {
            if (ctx && ctx.attackTarget) return true;
            sawEnemySpec = true;
            continue;
          }
          if (side === 'enemy' || side === 'any' || side === 'sourceEnemy' || side === 'damagedEnemy') {
            sawEnemySpec = true;
            if (hasEnemyInRange()) return true;
            continue;
          }
          /* 自身/友军/阶段共享目标等，不受射程限制 */
          return true;
        }
      }
      return !sawEnemySpec;
    }
    executeTactic(u, tacticEntry, trigger, ctx) {
      const tactic = tacticEntry.tactic || tacticEntry;
      if (!u || !this.isAlive(u)) return;
      /* 射程校验：有效距离内没有任何敌方可选时，战法不算发动、也不应记一次 casts，
         否则战报里会出现「发动了但什么都没发生」的假发动。 */
      if (!this.tacticReachOk(u, tactic, ctx)) {
        this.entry('tactic', `${this.unitName(u)}的有效距离内没有目标，${this.tacticName(tactic)}未能生效`, { side: u.side, uid: u.uid, fail: true });
        return;
      }
      u.statsCount.tactics++;
      this.tacticStatOf(u, tactic.id).casts++;
      const phases = tactic.phases.filter(p => p.on === (trigger === 'chase' ? 'activate' : 'activate'));
      const defaultDistance = ctx && ctx.tacticDistance != null ? toNum(ctx.tacticDistance, 0) : this.tacticDistance(u, tactic);
      /* 同一战法若含「沿用本次发动目标」的后续阶段（windowFromActivation + sameTarget），记录 activate 阶段锁定的目标 */
      const castCtx = Object.assign({ kind: tactic.kind, tacticDistance: defaultDistance }, ctx || {});
      if (tactic.phases.some(p => p.windowFromActivation && p.sameTarget)) castCtx.__capturePhaseTargets = [];
      for (const p of phases) {
        /* 主动/追击阶段按回合窗口判定生效（如【宣威再战】前3回合 / 第4回合起两段互斥） */
        if (p.window && !this.inWindow(p)) continue;
        /* 相对延迟生效（如【当阳桥】1回合后 / 2回合后，【羌帅衅敌】2回合后）：到指定回合目标行动时再结算 */
        if (p.delayRounds != null && toNum(p.delayRounds, 0) > 0) {
          this.scheduleDelayedPhase(u, tacticEntry, p);
          continue;
        }
        this.executePhase(u, tacticEntry, p, castCtx);
        if (this.over) return;
      }
      const sup = this.tacticSupportFor(u, tactic);
      if (sup && sup.castHeal) {
        const ch = sup.castHeal;
        let rate = toNum(ch.rate, 1);
        if (ch.growth) rate += ch.growth * ((sup.owner.stats[ch.scale || 'ruse'] || 0) - 80);
        if (this.isAlive(sup.owner)) this.doHeal(sup.owner, sup.owner, Math.max(0, rate), { sourceName: sup.sourceName, mode: 'instant', tacticId: sup.tacticId, tacticOwnerUid: sup.ownerUid, silent: false });
      }
      /* 「下一个主动/追击战法」类增伤在此次战法全部伤害结算完毕后消耗 */
      this.consumeCastMods(u, tactic.kind);
      /* 「发动后每回合有X%几率……」的后续效果：按本次发动所在回合推算生效窗口 */
      for (let i = 0; i < tactic.phases.length; i++) {
        const p = tactic.phases[i];
        if (!p.windowFromActivation || p.on === 'activate' || p.on === 'prep') continue;
        const dur = Math.max(1, toNum(p.duration, 1));
        const win = Object.assign({}, p.window || {}, { minRound: this.round, maxRound: this.round + dur - 1 });
        const linkId = tactic.id + ':' + i;
        this.triggers = this.triggers.filter(x => !(x.unit === u && x.phase && x.phase.linkActivateId === linkId));
        const linkedTargets = p.sameTarget && castCtx.__capturePhaseTargets && castCtx.__capturePhaseTargets.length
          ? castCtx.__capturePhaseTargets.slice() : null;
        this.triggers.push({ unit: u, tactic: tacticEntry, phase: Object.assign({}, p, { window: win, linkActivateId: linkId }), on: p.on, route: p.on === 'roundStart' ? 'roundStart' : undefined, linkedTargets, left: p.charges == null ? null : toNum(p.charges, 1) });
      }
    }
    /* 相对延迟生效：按当前回合 + delayRounds 排期，在目标该回合行动开始时对其结算 */
    scheduleDelayedPhase(u, tacticEntry, phase) {
      const tactic = tacticEntry.tactic || tacticEntry;
      const delay = Math.max(1, Math.floor(toNum(phase.delayRounds, 1)));
      const round = this.round + delay;
      const dist = this.tacticDistance(u, tactic);
      const targets = this.resolveTargets(u, phase.target || {}, { defaultDistance: dist }).filter(t => t && this.isAlive(t));
      if (!targets.length) return;
      for (const t of targets) {
        const inner = {
          target: { side: 'actionUnit', mode: 'single' },
          effects: (phase.effects || []).map(e => Object.assign({}, e, { target: { side: 'actionUnit', mode: 'single' } })),
          pickOne: !!phase.pickOne, chance: phase.chance, independent: phase.independent,
          duration: phase.duration, durationMin: phase.durationMin
        };
        t.pendingActions = t.pendingActions || [];
        t.pendingActions.push({ round, casterUid: u.uid, casterTarget: false, tacticEntry, label: `${this.tacticName(tactic)}·延迟效果`, phase: inner });
      }
      this.entry('trigger', `${this.unitName(u)}的${this.tacticName(tactic)}：延迟效果将于第${round}回合对${targets.map(x => this.unitName(x)).join('、')}生效`, { side: u.side, uid: u.uid });
    }
    /* 随机命中次数：hitsMin~hitsMax（含两端随机），否则取固定 hits */
    rollHits(eff) {
      if (eff && eff.hitsMin != null && eff.hitsMax != null) {
        const lo = Math.max(1, Math.floor(toNum(eff.hitsMin, 1)));
        const hi = Math.max(lo, Math.floor(toNum(eff.hitsMax, lo)));
        return lo + Math.floor(this.rng() * (hi - lo + 1));
      }
      return Math.max(1, Math.floor(toNum(eff && eff.hits, 1)));
    }
    /* 由某战法效果随机发动的子战法（跳过准备）：如【光武中兴】随机发动落雷/落石/绝水遏敌 */
    performExtraTactic(u, name, parentTactic, owner, ctx) {
      if (this.over || !this.isAlive(u)) return false;
      const raw = findTactic(name);
      if (!raw) return false;
      const dist = ctx && ctx.tacticDistance != null ? toNum(ctx.tacticDistance, 5) : 5;
      const hasTarget = !raw.phases.some(p => p.on === 'activate' && (p.effects || []).some(e => {
        const sd = (e.target || p.target || {}).side;
        return sd === 'enemy' || sd === 'sourceEnemy';
      })) || this.livingEnemies(u.side).some(x => !this.hasState(x, 'untargetable') && this.distanceBetween(u, x) <= dist);
      if (!hasTarget) return false;
      const entry = { tactic: raw, source: 'extra', lvl: 10 };
      this.entry('tactic', `${this.unitName(u)}的${this.tacticName(parentTactic)}随机发动${this.tacticName(raw)}（跳过准备回合）！`, { side: u.side, uid: u.uid });
      const subCtx = { tacticDistance: dist, extraCast: true };
      if (ctx && ctx.recastScale != null) subCtx.recastScale = ctx.recastScale;
      if (ctx && ctx.recastIgnoreResPct != null) subCtx.recastIgnoreResPct = ctx.recastIgnoreResPct;
      this.castTacticWithTriggers(u, entry, raw.kind === 'chase' ? 'chase' : 'active', subCtx, false);
      return true;
    }
    /* 记录「同一回合内指定子战法是否均已发动」，集齐后触发额外效果（如【光武中兴】三战法齐发降士气） */
    trackExtraCast(u, parentTactic, cfg, castName, ctx) {
      const key = (u.uid || 'u') + ':' + parentTactic.id + ':' + (cfg.trackKey || 'track');
      u._extraTrack = u._extraTrack || {};
      let st = u._extraTrack[key];
      if (!st || st.round !== this.round) { st = { round: this.round, types: {}, done: false }; u._extraTrack[key] = st; }
      st.types[castName] = true;
      const need = cfg.trackAll || cfg.names || [];
      if (!st.done && need.length && need.every(n => st.types[n])) {
        st.done = true;
        this.entry('trigger', `${this.unitName(u)}的${this.tacticName(parentTactic)}：本回合内${need.map(n => '【' + n + '】').join('')}均已发动，触发额外效果`, { side: u.side, uid: u.uid });
        const phase = { target: cfg.trackTarget || { side: 'enemy', mode: 'all' }, effects: cfg.trackCompleteEffects || [] };
        this.executePhase(u, { tactic: parentTactic, source: 'extra' }, phase, Object.assign({}, ctx || {}, { chancePassed: true }));
      }
    }
    /* 恢复效果触发额外随机战法（如【光武中兴】每次恢复后 30% 受谋略影响追加随机战法） */
    applyHealCastProc(u, tactic, owner, cfg, parentCtx) {
      if (this.over || !this.isAlive(u)) return;
      let chance = toNum(cfg.chance, 0);
      if (cfg.growth) chance += cfg.growth * ((u.stats[cfg.scale || 'ruse'] || 0) - 80);
      chance = clamp(chance, 0, 1);
      if (chance <= 0) return;
      const ch = this.chanceWithMorale(u, chance);
      const probInfo = { unit: u.hero.name, tactic: tactic.name, kind: '恢复触发', base: chance };
      this.entry('trigger', `${this.unitName(u)}的${this.tacticName(tactic)}：造成恢复效果后额外发动战法的几率为${pct(ch)}`, { side: u.side, uid: u.uid, probInfo });
      if (!this.roll(ch)) return;
      const names = cfg.names || [];
      if (!names.length) return;
      const name = names[Math.floor(this.rng() * names.length)];
      const dist = cfg.castDistance != null ? toNum(cfg.castDistance, 5) : 5;
      const subCtx = { tacticDistance: dist, extraCast: true };
      if (parentCtx && parentCtx.recastScale != null) subCtx.recastScale = parentCtx.recastScale;
      if (parentCtx && parentCtx.recastIgnoreResPct != null) subCtx.recastIgnoreResPct = parentCtx.recastIgnoreResPct;
      if (this.performExtraTactic(u, name, tactic, owner, subCtx)) {
        if (cfg.trackKey) this.trackExtraCast(u, tactic, cfg, name, {});
      }
    }
    executePhase(u, tacticEntry, phase, ctx) {
      if (!u || (!this.isAlive(u) && !(ctx && ctx.allowDeadOwner)) || this.over) return false;
      if (phase.posIn && u.posKey && phase.posIn.indexOf(u.posKey) < 0) return false;
      if (phase.posOnly && u.posKey && u.posKey !== phase.posOnly) return false;
      const tactic = tacticEntry.tactic || tacticEntry;
      if (phase.window && !this.inWindow(phase)) return false;
      const pCtx = Object.assign({ tacticDistance: this.tacticDistance(u, tactic) }, ctx || {});
      pCtx.tacticOwner = pCtx.tacticOwner || u;
      /* 持续时间浮动（如【当阳桥】混乱持续1~2回合）：本次结算内固定一个随机持续时间 */
      if (phase.durationMin != null) {
        const lo = Math.max(1, Math.floor(toNum(phase.durationMin, 1)));
        const hi = Math.max(lo, Math.floor(toNum(phase.duration, lo)));
        pCtx.rolledDuration = lo + Math.floor(this.rng() * (hi - lo + 1));
      }
      if (phase.require && !this.requireOk(phase.require, u, pCtx)) return false;
      /* 需要指定友军在场才生效（如【当阳之威XP】需友军五星刘备 / 五星赵云 / 五星张飞） */
      if (phase.requireAllyNames && phase.requireAllyNames.length) {
        const okAlly = this.livingTeam(u.side).some(x => x !== u && phase.requireAllyNames.indexOf(x.hero.name) >= 0 &&
          (phase.requireAllyStarMin == null || heroStar(x.hero) >= phase.requireAllyStarMin));
        if (!okAlly) return false;
      }
      if (phase.sharedTarget && phase.target) {
        if (pCtx.forceTargets && pCtx.forceTargets.length) pCtx.phaseTargets = pCtx.forceTargets.filter(t => this.isAlive(t));
        else pCtx.phaseTargets = this.resolveTargets(u, phase.target, Object.assign({ defaultDistance: pCtx.tacticDistance }, pCtx));
        /* 记录本次发动锁定的目标，供同战法后续「沿用本次目标」阶段（linkedTargets）使用 */
        if (pCtx.__capturePhaseTargets && pCtx.phaseTargets) {
          for (const t of pCtx.phaseTargets) if (pCtx.__capturePhaseTargets.indexOf(t) < 0) pCtx.__capturePhaseTargets.push(t);
        }
      }
      if (phase.ifDmgType) {
        const info = pCtx.damageInfo;
        const dt = info && (info.dmgType || (info.opts && info.opts.dmgType) || (info.detail && info.detail.dmgType));
        if (dt !== phase.ifDmgType) return false;
      }
      if (phase.chance != null && !phase.independent && !pCtx.chancePassed) {
        // 指挥/被动等按阶段判定的几率，同样要吃「发动率提高/降低」加成
        const ch = this.activationChance(u, phase.chance, tacticEntry);
        if (!this.roll(ch)) {
          const ft = pCtx.eventTarget || (pCtx.phaseTargets || [])[0] || null;
          if (ft) this.entry('trigger', `${this.unitName(u)}的${this.tacticName(tactic)}对${this.unitName(ft)}没有生效`, { side: u.side, uid: u.uid, targetUid: ft.uid, fail: true });
          return false;
        }
      }
      const phaseEffects = phase.effects || [];
      let chosen = phaseEffects;
      if (phase.pickOne && phaseEffects.length) {
        // 有 branch 标记的按分支整组抽取（如「暴走 + 攻击距离/战法距离-2」属于同一分支）
        if (phaseEffects.some(e => e.branch != null)) {
          const groups = new Map();
          for (const e of phaseEffects) {
            const k = e.branch == null ? 'solo:' + phaseEffects.indexOf(e) : 'b:' + e.branch;
            if (!groups.has(k)) groups.set(k, []);
            groups.get(k).push(e);
          }
          const keys = Array.from(groups.keys());
          chosen = groups.get(keys[Math.floor(this.rng() * keys.length)]);
        } else {
          chosen = [phaseEffects[Math.floor(this.rng() * phaseEffects.length)]];
        }
      }
      for (const eff of chosen) {
        if (this.over) break;
        if (eff.requireSameTroop != null && this.teamSameTroop(u) !== !!eff.requireSameTroop) continue;
        if (eff.ifHeroNames && eff.ifHeroNames.indexOf(u.hero.name) < 0) continue;
        /* 仅当发动者为指定阵营时生效（如【七擒七纵】追加效果：蜀阵营武将发动时） */
        if (eff.ifOwnerCountry && ((u.hero && u.hero.country) || '') !== eff.ifOwnerCountry) continue;
        if (eff.chance != null && !eff.chanceByTroop) {
          const ch = this.chanceWithMorale(u, eff.chance);
          if (!this.roll(ch)) continue;
        }
        if (phase.independent && phase.chance != null) {
          const ch = this.chanceWithMorale(u, phase.chance);
          if (!this.roll(ch)) continue;
        }
        this.executeEffect(u, tacticEntry, phase, eff, pCtx);
      }
      /* 战斗中实际生效的指挥/被动战法按「生效次数」累计（如【举贤决机】每次成功恢复/伤害算一次）；
         准备回合 prep 阶段执行（ctx.prepOnly）由准备流程统一记 1 次，不在此重复计数；
         主动/追击战法的发动次数在 executeTactic 中统计，这里也不重复计数。 */
      if (pCtx._applied && (tactic.kind === 'command' || tactic.kind === 'passive') && !(ctx && ctx.prepOnly)) {
        this.tacticStatOf(u, tactic.id).casts++;
      }
      return !!pCtx._applied;
    }
    tacticSupportFor(u, tactic) {
      if (!this.tacticSupports || !tactic) return null;
      return this.tacticSupports.find(s => s.side === u.side && s.names && s.names.indexOf(tactic.name) >= 0) || null;
    }
    executeEffect(u, tacticEntry, phase, eff, ctx) {
      // on:'prep' 是静态效果容器，里面混有「每发动X次后造成伤害」「首回合起有X%几率恢复」等
      // 条件触发描述；准备阶段只应施加属性/增减伤/状态/射程等增益，不结算直接兵力变动。
      if (ctx.prepOnly && (eff.t === 'damage' || eff.t === 'heal' || eff.t === 'dot' || eff.t === 'dotNow' || eff.t === 'steal')) return;
      const tactic = tacticEntry.tactic || tacticEntry;
      if (eff.treasureType && (!u.treasure || u.treasure.type !== eff.treasureType)) return;
      if (eff.excludeTreasureTypes && u.treasure && eff.excludeTreasureTypes.includes(u.treasure.type)) return;
      let spec = eff.target || phase.target || {};
      const support = this.tacticSupportFor(u, tactic);
      if (support && support.extraTargets && spec.mode === 'group') {
        spec = Object.assign({}, spec, { count: toNum(spec.count, 2) + support.extraTargets });
      }
      let targets;
      if (spec.side === 'phaseTarget') targets = (ctx.phaseTargets || []).slice();
      else if (ctx.forceTargets && ctx.forceTargets.length && (!eff.target || eff.target === phase.target || JSON.stringify(eff.target) === JSON.stringify(phase.target || {}))) {
        /* 按对象逐人判定（每回合判定型指挥）：本次只作用于当前对象 */
        targets = ctx.forceTargets.filter(t => this.isAlive(t));
      }
      else targets = this.resolveTargets(u, spec, Object.assign({ defaultDistance: ctx.tacticDistance }, ctx));
      if (phase.excludeCasterSource && ctx.source) targets = targets.filter(t => t !== ctx.source);
      if (!targets.length) return;
      /* 条件：只作用于「与发动者阵营不同」的目标（如【合纵连横】对非自身阵营武将围困） */
      if (eff.ifOtherSystemThanSource != null) {
        const srcUnit = ctx.actionUnit || u;
        targets = targets.filter(t => ((t.system !== srcUnit.system)) === !!eff.ifOtherSystemThanSource);
        if (!targets.length) return;
      }
      /* 标记本阶段至少有一个效果落到有效目标上（供「按生效次数统计」判断） */
      ctx._applied = true;
      const sourceName = tactic ? tactic.name : '';
      const owner = ctx.tacticOwner || u;
      const harmfulTo = (t) => t.side !== u.side;
      const elephantBlock = (t) => harmfulTo(t) && tactic && tactic.kind === 'command' && t.specials.has('elephant');
      if (eff.extraTargetTreasureType && u.treasure && u.treasure.type === eff.extraTargetTreasureType) {
        const chance = eff.extraTargetChance == null ? 1 : eff.extraTargetChance;
        if (this.roll(this.chanceWithMorale(u, chance))) {
          const extraSpec = Object.assign({}, spec, { count: (toNum(spec.count, 2)) + toNum(eff.extraTargetCount, 1) });
          targets = this.resolveTargets(u, extraSpec, Object.assign({ defaultDistance: ctx.tacticDistance }, ctx));
          this.entry('trigger', `${this.unitName(u)}的宝物类型使${this.tacticName(tactic)}目标数增加`, { side: u.side, uid: u.uid });
        }
      }
      switch (eff.t) {
        case 'damage': {
          const isMain = tacticEntry.source === 'main' || tactic.main;
          let total = 0;
          const hits = this.rollHits(eff);
          /* 由指定友军代为出手（如【蛮王御众】由友军攻击最高单体发动攻击） */
          let dmgSrc = u;
          if (eff.by === 'highestAttackAlly') {
            const cands = this.livingTeam(u.side).filter(x => x !== u);
            if (cands.length) dmgSrc = cands.slice().sort((a, b) => b.stats.attack - a.stats.attack)[0];
          }
          /* 兵种加成：指定兵种时必定发动且伤害率提高（如蛮兵/藤甲兵/象兵） */
          let troopRateBonus = 0, troopForced = false;
          if (eff.chanceByTroop) {
            const names = (eff.troopBonus && eff.troopBonus.names) || [];
            if (names.indexOf(dmgSrc.troopName) >= 0) {
              troopForced = true;
              troopRateBonus = toNum(eff.troopBonus.rateBonus, 0);
              this.entry('trigger', `${this.unitName(dmgSrc)}的兵种【${dmgSrc.troopName}】使本次攻击必定发动且伤害率提高${pct(troopRateBonus)}`, { side: dmgSrc.side, uid: dmgSrc.uid });
            } else if (!this.roll(toNum(eff.chance, 0))) {
              break;
            }
          }
          const origRate = (ctx.damageInfo && ctx.damageInfo.opts && ctx.damageInfo.opts.rate) || 1;
          const origType = (ctx.damageInfo && ctx.damageInfo.opts && ctx.damageInfo.opts.dmgType) || 'phys';
          const dmgType = eff.dmg === 'same' ? origType : (eff.dmg === 'phys' ? 'phys' : 'strat');
          /* 条件强化：敌方全员处于指定控制状态 / 敌方存在指定持续伤害时，改用强化伤害率并可无视规避。
             条件按本次战法结算开始时的战场状态一次性判定，同一次战法的全部目标口径一致。 */
          let condAlt = false, condDesc = '';
          if (eff.ifAllEnemiesControl && this.allEnemiesInControl(dmgSrc, eff.ifAllEnemiesControl)) {
            condAlt = true;
            condDesc = `敌军全体3人均处于${CONTROL_NAMES[eff.ifAllEnemiesControl] || eff.ifAllEnemiesControl}状态`;
          } else if (eff.ifAnyEnemyDot && this.anyEnemyHasDot(dmgSrc, eff.ifAnyEnemyDot)) {
            condAlt = true;
            condDesc = `敌军存在${DOT_NAMES[eff.ifAnyEnemyDot] || eff.ifAnyEnemyDot}状态`;
          }
          let condLogged = false;
          /* 伤害不得落到施法者一方：未显式声明 allowAllyDamage 时过滤掉己方单位（含自身），
             防止「受击触发对伤害来源反击」类战法因目标配置错误而自伤并引发递归连锁。 */
          const allowAllyDmg = !!eff.allowAllyDamage;
          if (!allowAllyDmg) targets = targets.filter(t => t.side !== dmgSrc.side);
          if (!targets.length && !spec.independent) break;
          for (let hit = 0; hit < hits; hit++) {
            if (this.over) break;
            let list = targets;
            if (spec.independent) list = this.resolveTargets(u, spec, Object.assign({ defaultDistance: ctx.tacticDistance }, ctx)).filter(t => allowAllyDmg || t.side !== dmgSrc.side);
            for (const t of list) {
              if (!this.isAlive(t) || this.over) continue;
              if (elephantBlock(t)) { this.entry('damage', `${this.unitName(t)}【象兵】不受敌方指挥战法影响`, { side: t.side, uid: t.uid }); continue; }
              if (condAlt && !condLogged) {
                condLogged = true;
                const altRate = eff.rateAlt != null ? eff.rateAlt : eff.rate;
                this.entry('trigger', `${this.unitName(dmgSrc)}的${sourceName}：${condDesc}，${eff.ignoreEvadeAlt ? '本次攻击无视规避，' : ''}伤害率提升至${pct(altRate)}`, { side: dmgSrc.side, uid: dmgSrc.uid });
              }
              const effRate = condAlt && eff.rateAlt != null ? eff.rateAlt : eff.rate;
              let baseRate = eff.rateFromOriginal ? origRate * (toNum(eff.rateMultiplier, 1) + toNum(eff.rateMultiplierGrowth, 0) * Math.max(0, this.round - 1)) : toNum(effRate, 1);
              /* 战法自身伤害率的逐次叠加（如【自擅江表】：每次发动后本战法伤害率提高） */
              for (const rm of dmgSrc.mods) {
                if (rm.side !== 'rateAdd' || rm.duration === 0) continue;
                if (rm.dtype && rm.dtype !== 'all' && rm.dtype !== dmgType) continue;
                if (rm.tacticNames && rm.tacticNames.indexOf(sourceName) < 0) continue;
                baseRate += rm.value || 0;
              }
              let rate = Math.max(0, baseRate - (eff.decay ? eff.decay * hit : 0)) + troopRateBonus;
              /* 「再次发动」按比例折算伤害（如【赐剑长驱】【未雨绸缪】造成原战法 50% 伤害） */
              if (ctx.recastScale != null) rate = rate * toNum(ctx.recastScale, 1);
              const res = this.dealDamage(dmgSrc, t, {
                kind: tactic.kind === 'chase' ? 'chase' : (tactic.kind === 'active' ? 'active' : (tactic.kind || 'active')),
                dmgType,
                rate, growth: (condAlt && eff.growthAlt != null) ? eff.growthAlt : (eff.growth || 0), scale: eff.scale || (dmgType === 'phys' ? 'attack' : 'ruse'),
                tacticName: sourceName, tacticId: tactic.id, tacticOwnerUid: owner.uid, main: isMain,
                ignoreRestraint: !!eff.ignoreRestraint, ignoreEvade: (condAlt && !!eff.ignoreEvadeAlt) || !!eff.ignoreEvade,
                ignoreDefPct: eff.ignoreDefPct || 0, ignoreResPct: toNum(eff.ignoreResPct, 0) + toNum(ctx.recastIgnoreResPct, 0),
                critRate: eff.critRate != null ? eff.critRate : null,
                element: eff.element || null, random: eff.random,
                noDealtAura: ctx.trigger === 'dealtDamage'
              });
              total += res.applied || 0;
            }
          }
          if (eff.leech || (phase.effects || []).some(x => x.t === 'heal' && x.mode === 'leech')) {
            const leech = (phase.effects || []).find(x => x.t === 'heal' && x.mode === 'leech');
            if (leech && total > 0) this.doHeal(u, u, (leech.rate || 0) * total, { sourceName, mode: 'leech', tacticId: tactic.id, tacticOwnerUid: owner.uid });
          }
          break;
        }
        case 'dot':
          for (const t of targets) {
            if (!this.isAlive(t)) continue;
            if (elephantBlock(t)) continue;
            this.addDot(t, eff, u, tactic, owner, { roundTick: ctx.roundRoute === 'roundStart' });
          }
          break;
        case 'dotNow': {
          for (const t of targets) {
            if (!this.isAlive(t)) continue;
            const d = (t.dots || []).find(x => x.type === ctx.dotType);
            if (!d) continue;
            this.entry('dot', `${this.unitName(owner)}的${sourceName}立即引发${this.unitName(t)}的${DOT_NAMES[d.type] || d.type}`, { side: t.side, uid: t.uid });
            this.resolveDot(d, t, { extra: true });
          }
          break;
        }
        case 'heal': {
          if (eff.consumeStacks) {
            const keys = eff.consumeStacks.stackKeys || [];
            let removed = false;
            for (const key of keys) {
              const idx = targets.length && targets[0] ? targets[0].mods.findIndex(m => m.stackKey === key && m.duration !== 0) : -1;
              if (idx >= 0) {
                const holder = targets[0];
                if (eff.consumeStacks.count != null && eff.consumeStacks.count > 1) {
                  let left = toNum(eff.consumeStacks.count, 1);
                  holder.mods = holder.mods.filter(m => !(m.stackKey === key && m.duration !== 0 && left-- > 0));
                } else holder.mods.splice(idx, 1);
                removed = true;
              }
            }
            if (!removed) break;
          }
          const healHits = this.rollHits(eff);
          if (eff.mode === 'rest' || eff.mode === 'hot') {
            for (const t of targets) this.addHealEffect(t, eff, u, tactic, owner);
          } else {
            for (let hh = 0; hh < healHits; hh++) {
              if (this.over) break;
              let hlist = targets;
              /* 多次恢复且「每次目标独立判定」：每一跳重新选取目标（如【三军之众】【佐命晋武】） */
              if (eff.independent && healHits > 1) hlist = this.resolveTargets(u, spec, Object.assign({ defaultDistance: ctx.tacticDistance }, ctx));
              for (const t of hlist) {
                if (this.over) break;
                if (!this.isAlive(t)) continue;
                let amt = 0;
                if (eff.mode === 'leech') {
                  // 「恢复相当于本次伤害 X% 的兵力」：伤害值 × 恢复率
                  const amount = ctx.damageAmount || (ctx.damageInfo && ctx.damageInfo.amount) || u._lastDamage || 0;
                  const rate = Math.max(0, this.effectRate(u, eff));
                  const healOpts = { sourceName, mode: 'leech', tacticId: tactic.id, tacticOwnerUid: owner.uid, rate, amount };
                  if (amount > 0) amt = this.doHeal(u, t, amount, healOpts);
                  else amt = this.doHeal(u, t, Math.max(0, rate), { sourceName, mode: 'instant', tacticId: tactic.id, tacticOwnerUid: owner.uid });
                } else {
                  const recastScale = ctx.recastScale == null ? 1 : toNum(ctx.recastScale, 1);
                  const rate = this.effectRate(u, eff) * recastScale;
                  amt = this.doHeal(u, t, rate, { sourceName, mode: 'instant', ramp: eff.ramp, tacticId: tactic.id, tacticOwnerUid: owner.uid });
                }
                /* 每当本次战法造成恢复效果时，有几率额外随机发动指定战法（如【光武中兴】30% 追加落雷/落石/绝水遏敌） */
                if (amt > 0 && eff.onHealCast) this.applyHealCastProc(u, tactic, owner, eff.onHealCast, ctx);
              }
            }
          }
          break;
        }
        case 'recast': {
          /* 「再次发动（跳过准备）」增益：携带者之后成功发动符合条件的战法时可再次发动一次并按比例折算 */
          let chance = toNum(eff.chance, 1);
          if (eff.growth) chance += eff.growth * ((u.stats[eff.scale || 'ruse'] || 0) - 80);
          chance = clamp(chance, 0, 1);
          const baseChance = toNum(eff.chance, 1);
          const dur = eff.duration == null ? (phase.duration == null ? 99 : phase.duration) : eff.duration;
          for (const t of targets) {
            if (!t || t.dead) continue;
            t.recastMods = t.recastMods || [];
            const mod = {
              chance: baseChance, growth: toNum(eff.growth, 0), statScale: eff.scale || 'ruse',
              recastScale: eff.recastScale == null ? 1 : toNum(eff.recastScale, 1),
              scope: eff.scope || 'active', tacticDmg: eff.tacticDmg || null,
              firstPerRound: !!eff.firstPerRound, charges: eff.charges == null ? null : toNum(eff.charges, 1),
              duration: dur, ignoreResPct: toNum(eff.ignoreResPct, 0),
              sourceName, sourceKind: tactic.kind, tacticId: tactic.id, ownerUid: owner.uid
            };
            const existing = t.recastMods.find(m => m.sourceName === sourceName && m.tacticId === tactic.id && m.duration !== 0);
            if (existing) {
              Object.assign(existing, mod, { charges: eff.charges == null ? existing.charges : Math.max(toNum(existing.charges, 0), mod.charges || 1), duration: Math.max(existing.duration, dur) });
            } else {
              t.recastMods.push(mod);
            }
            this.entry('buff', `${this.unitName(t)}获得【${sourceName}】效果：发动${mod.scope === 'chase' ? '追击' : (mod.scope === 'any' ? '主动/追击' : '主动')}战法后可再次发动（跳过准备，造成${pct(mod.recastScale)}效果${chance < 1 ? '，' + pct(baseChance) + '几率' + (eff.growth ? '（受谋略属性影响）' : '') : ''}）`, { side: t.side, uid: t.uid });
          }
          break;
        }
        case 'castTactic': {
          /* 随机发动指定战法（跳过准备）：如【光武中兴】随机发动落雷/落石/绝水遏敌；
             并可追踪「单回合内多种战法均发动」成就后触发额外效果 */
          const names = eff.names || [];
          if (!names.length) break;
          const name = names[Math.floor(this.rng() * names.length)];
          const dist = eff.castDistance != null ? toNum(eff.castDistance, 5) : 5;
          const extraCtx = { tacticDistance: dist };
          if (ctx.recastScale != null) extraCtx.recastScale = ctx.recastScale;
          if (ctx.recastIgnoreResPct != null) extraCtx.recastIgnoreResPct = ctx.recastIgnoreResPct;
          if (this.performExtraTactic(u, name, tactic, owner, extraCtx)) {
            if (eff.trackKey) this.trackExtraCast(u, tactic, eff, name, ctx);
          }
          break;
        }
        case 'sideBranch': {
          /* 随机选择自身以外的单体：敌军→伤害；友军→恢复；重复若干次，每次独立判定 */
          const times = this.rollHits(eff);
          const recastScale = ctx.recastScale == null ? 1 : toNum(ctx.recastScale, 1);
          for (let i = 0; i < times; i++) {
            if (this.over) break;
            const pool = this.livingAll().filter(x => x !== u);
            if (!pool.length) break;
            const t = pool[Math.floor(this.rng() * pool.length)];
            if (t.side === u.side) {
              const rate = this.effectRate(u, eff) * recastScale;
              this.doHeal(u, t, rate, { sourceName, mode: 'instant', tacticId: tactic.id, tacticOwnerUid: owner.uid });
            } else {
              const rate = toNum(eff.rate, 0) * recastScale;
              this.dealDamage(u, t, {
                kind: tactic.kind === 'chase' ? 'chase' : 'active', dmgType: eff.dmg === 'phys' ? 'phys' : 'strat',
                rate, growth: recastScale === 1 ? (eff.growth || 0) : 0, scale: eff.scale || (eff.dmg === 'phys' ? 'attack' : 'ruse'),
                tacticName: sourceName, tacticId: tactic.id, tacticOwnerUid: owner.uid, main: tacticEntry.source === 'main' || tactic.main
              });
            }
          }
          break;
        }
        case 'armFlag': {
          /* 为拥有者标记一个「下回合/若干回合后生效」的计数标记（如【尽言直谏】下回合可选3个主动战法） */
          const offset = Math.max(1, Math.floor(toNum(eff.roundOffset, 1)));
          for (const t of targets) {
            t._flags = t._flags || {};
            t._flags[eff.key] = this.round + offset;
            this.entry('buff', `${this.unitName(t)}的【${sourceName}】已蓄势，将在第${this.round + offset}回合提升效果`, { side: t.side, uid: t.uid });
          }
          break;
        }
        case 'tacticSupport': {
          this.tacticSupports = this.tacticSupports || [];
          this.tacticSupports.push({
            owner: u, side: u.side, names: eff.names || [], extraTargets: toNum(eff.extraTargets, 1),
            castHeal: eff.castHeal || null, sourceName, tacticId: tactic.id, ownerUid: owner.uid
          });
          this.entry('buff', `${this.unitName(u)}的${sourceName}使${(eff.names || []).join('、')}目标数增加${toNum(eff.extraTargets, 1)}`, { side: u.side, uid: u.uid });
          break;
        }
        case 'watch': {
          for (const t of targets) {
            if (t.side === u.side) continue;
            t.watch = {
              caster: u, tacticEntry, tactic, sourceName, expireRound: this.round + 1, left: toNum(eff.times, 2),
              rate: toNum(eff.rate, 1.2), dmgType: eff.dmg || 'phys', ignoreRestraint: !!eff.ignoreRestraint, ignoreDefPct: eff.ignoreDefPct || 0
            };
            this.entry('trigger', `${this.unitName(u)}对${this.unitName(t)}施加【${sourceName}】追击标记（最多${t.watch.left}次）`, { side: t.side, uid: t.uid });
          }
          break;
        }
        case 'attrDuel': {
          const stats = eff.stats || ['attack', 'def', 'ruse'];
          const stat = stats[Math.floor(this.rng() * stats.length)];
          const dist = ctx.tacticDistance;
          const rawDelta = toNum(eff.value, 20) + toNum(eff.growth, 0) * ((u.stats[eff.scale || 'ruse'] || 0) - 80);
          const delta = Math.abs(rawDelta);
          const enemies = this.livingEnemies(u.side).filter(x => !this.hasState(x, 'untargetable') && (dist == null || this.distanceBetween(u, x) <= dist));
          if (enemies.length) {
            const target = enemies.slice().sort((a, b) => a.stats[stat] - b.stats[stat])[0];
            this.addStatMod(target, {
              stat, mode: 'flat', value: -delta, duration: eff.duration == null ? phase.duration : eff.duration,
              sourceName, sourceKind: tactic.kind, tacticId: tactic.id, ownerUid: owner.uid
            });
            if (eff.enemyChance != null && this.roll(toNum(eff.enemyChance, 0)) && (eff.enemyChoices || []).length) {
              const c = eff.enemyChoices[Math.floor(this.rng() * eff.enemyChoices.length)];
              this.addControl(target, c, eff.enemyDuration == null ? 1 : eff.enemyDuration, { sourceName, sourceKind: tactic.kind, sourceUid: u.uid });
            }
          }
          const allies = this.livingTeam(u.side).filter(x => dist == null || this.distanceBetween(u, x) <= dist || x === u);
          if (allies.length) {
            const at = allies.slice().sort((a, b) => b.stats[stat] - a.stats[stat])[0];
            this.addStatMod(at, {
              stat, mode: 'flat', value: delta, duration: eff.duration == null ? phase.duration : eff.duration,
              sourceName, sourceKind: tactic.kind, tacticId: tactic.id, ownerUid: owner.uid
            });
            if (eff.allyChance != null && this.roll(toNum(eff.allyChance, 0)) && (eff.allyChoices || []).length) {
              const s = eff.allyChoices[Math.floor(this.rng() * eff.allyChoices.length)];
              this.addState(at, s, eff.allyDuration == null ? 1 : eff.allyDuration, { sourceName, tacticId: tactic.id, tacticOwnerUid: owner.uid });
            }
          }
          break;
        }
        case 'stat': {
          const value = this.effectValue(u, eff);
          for (const t of targets) {
            if (elephantBlock(t)) continue;
            this.addStatMod(t, {
              stat: eff.stat, mode: eff.mode, value, duration: eff.duration == null ? phase.duration : eff.duration,
              stacks: eff.stacks, sourceName, sourceKind: tactic.kind, conflict: eff.conflict,
              battleKey: tactic.id + ':' + eff.stat + ':' + (tacticEntry.source || ''),
              tacticId: tactic.id, ownerUid: owner.uid
            }, { allowPctStack: !!eff.pctStack, allowFlatStack: !!eff.flatStack });
          }
          break;
        }
        case 'control': {
          const ctlPick = eff.controls && eff.controls.length ? eff.controls[Math.floor(this.rng() * eff.controls.length)] : eff.control;
          for (const t of targets) {
            if (elephantBlock(t)) continue;
            const ctlDur = eff.duration != null ? eff.duration : (phase.durationMin != null && ctx.rolledDuration != null ? ctx.rolledDuration : phase.duration);
            this.addControl(t, ctlPick, ctlDur, {
              sourceName, sourceKind: tactic.kind, sourceUid: u.uid
            });
          }
          break;
        }
        case 'state': {
          let protectNames = eff.protectNames || null;
          if (eff.protectHeroNames) {
            protectNames = this.livingTeam(u.side).filter(x => x !== u && eff.protectHeroNames.indexOf(x.hero.name) >= 0 &&
              (eff.protectStarMin == null || heroStar(x.hero) >= eff.protectStarMin)).map(x => x.hero.name);
            if (!protectNames.length) break;
          }
          if (eff.protectTroopNames) {
            protectNames = this.livingTeam(u.side).filter(x => x !== u && eff.protectTroopNames.indexOf(x.troopName) >= 0).map(x => x.hero.name);
            if (!protectNames.length) break;
          }
          for (const t of targets) {
            this.addState(t, eff.state, eff.duration == null ? phase.duration : eff.duration, {
              stacks: eff.stacks, rate: eff.rate, sourceName, tacticId: tactic.id, tacticOwnerUid: owner.uid,
              protectNames, evadeChance: eff.evadeChance == null ? null : eff.evadeChance,
              shared: !!eff.shared, evadeControl: !!eff.evadeControl
            });
          }
          break;
        }
        case 'mod': {
          const value = this.effectValue(u, eff);
          for (const t of targets) {
            if (elephantBlock(t)) continue;
            this.addMod(t, {
              side: eff.side, dtype: eff.dtype, value, duration: eff.duration == null ? phase.duration : eff.duration,
              sourceName, sourceKind: tactic.kind, condition: eff.condition,
              charges: eff.charges, stacks: eff.stacks, stackKey: tactic.id + ':' + eff.side + ':' + eff.dtype + ':' + (tacticEntry.source || ''),
              procChance: eff.procChance == null ? null : eff.procChance,
              mainTacticOnly: eff.mainTacticOnly, terrain: eff.terrain, vsSystem: eff.vsSystem,
              fromSystem: eff.fromSystem, fromSystems: eff.fromSystems, vsPos: eff.vsPos, vsMostTroops: eff.vsMostTroops,
              vsOtherSystem: !!eff.vsOtherSystem,
              tacticNames: eff.tacticNames || null,
              minRound: eff.minRound, maxRound: eff.maxRound, exceptFire: eff.exceptFire, perDistance: eff.perDistance,
              decayOnStrat: eff.decayOnStrat || null,
              ignoreCommandGroup: !!eff.ignoreCommandGroup, untilNextAction: !!eff.untilNextAction,
              consumeOnCast: eff.consumeOnCast || null,
              tacticId: tactic.id, ownerUid: owner.uid
            });
          }
          break;
        }
        case 'speedStack': {
          for (const t of targets) {
            if (!t || t.dead) continue;
            let hits = 0;
            for (const o of this.units) {
              if (o === t || !this.isAlive(o)) continue;
              const higher = (t.stats.speed || 0) > (o.stats.speed || 0);
              const p = toNum(higher ? eff.higherChance : eff.lowerChance, 0);
              if (p > 0 && this.roll(p)) hits++;
            }
            for (let i = 0; i < hits; i++) {
              this.addMod(t, { side: eff.side || 'dealt', dtype: eff.dtype || 'all', value: toNum(eff.value, 0.08),
                duration: eff.duration == null ? 99 : eff.duration, stacks: eff.stacks == null ? 9 : eff.stacks,
                scale: eff.scale || 'ruse', sourceName, sourceKind: tactic.kind, tacticId: tactic.id, ownerUid: owner.uid }, { silent: false });
            }
            if (hits) this.entry('buff', `${this.unitName(t)}【${sourceName}】按速度差额外叠加${hits}层`, { side: t.side, uid: t.uid });
          }
          break;
        }
        case 'prepareSkip': {
          const chance = clamp(this.effectValue(u, eff), 0, 1);
          const rounds = Math.max(1, Math.floor(toNum(eff.rounds, 1)));
          const dur = eff.duration == null ? (phase.duration == null ? 99 : phase.duration) : eff.duration;
          for (const t of targets) {
            if (!this.isAlive(t)) continue;
            t.prepareMods = t.prepareMods || [];
            const existing = t.prepareMods.find(m => m.sourceName === sourceName && m.duration !== 0);
            if (existing) {
              existing.chance = Math.max(existing.chance, chance);
              existing.rounds = Math.max(existing.rounds, rounds);
              existing.duration = Math.max(existing.duration, dur);
              existing.charges = eff.charges == null ? existing.charges : Math.max(existing.charges || 0, toNum(eff.charges, 1));
            } else {
              t.prepareMods.push({
                chance, rounds, duration: dur, scope: eff.scope || 'main',
                charges: eff.charges == null ? null : toNum(eff.charges, 1),
                sourceName, sourceKind: tactic.kind, tacticId: tactic.id, ownerUid: owner.uid
              });
            }
            this.entry('buff', `${this.unitName(t)}获得【${sourceName}】效果：准备主战法时有${pct(chance)}几率跳过${rounds}回合准备时间`, { side: t.side, uid: t.uid });
          }
          break;
        }
        case 'range':
          for (const t of targets) this.addRangeMod(t, { key: eff.key, value: eff.value, duration: eff.duration == null ? phase.duration : eff.duration, sourceName });
          break;
        case 'pierce':
          for (const t of targets) this.addPierce(t, { defPct: eff.defPct, resPct: eff.resPct, duration: eff.duration == null ? phase.duration : eff.duration, sourceName });
          break;
        case 'activation': {
          const dur = eff.duration == null ? phase.duration : eff.duration;
          const value = this.effectValue(u, eff);
          for (const t of targets) {
            const mod = {
              value, scope: eff.scope || 'all', duration: dur == null ? 99 : dur, sourceName,
              charges: eff.charges == null ? null : eff.charges,
              rounds: eff.rounds || null, dmg: eff.dmg || null, names: eff.names || null,
              tacticDmg: eff.tacticDmg || null, untilNextAction: !!eff.untilNextAction,
              setTo: eff.setTo == null ? null : toNum(eff.setTo, null),
              tacticId: tactic.id, ownerUid: owner.uid
            };
            let existing = t.activationMods.find(m => m.sourceName === sourceName && m.scope === mod.scope && m.duration !== 0);
            if (existing && eff.stacks) {
              // 可叠加：同源同作用域按层累加
              const cap = toNum(eff.stacks, 99);
              existing.layers = Math.min(cap, (existing.layers || 1) + 1);
              existing.value = value * existing.layers;
              existing.duration = Math.max(existing.duration, mod.duration);
              existing.names = mod.names || existing.names;
            } else if (existing) {
              existing.duration = Math.max(existing.duration, mod.duration);
              existing.value = Math.max(existing.value, value);
              existing.charges = mod.charges;
              if (mod.tacticDmg) existing.tacticDmg = mod.tacticDmg;
            } else {
              if (eff.stacks) mod.layers = 1;
              t.activationMods.push(mod);
            }
            const vtxt = eff.setTo != null ? `提升至${pct(Math.min(1, Math.max(0, toNum(eff.setTo, 0))))}` : `${value >= 0 ? '提高' : '降低'}${pct(Math.abs(value))}`;
            this.entry('buff', `${this.unitName(t)}的战法发动率${vtxt}（${sourceName}${existing && eff.stacks ? '，第' + existing.layers + '层' : ''}）`, { side: t.side, uid: t.uid });
          }
          break;
        }
        case 'noNormal':
          for (const t of targets) {
            this.addState(t, 'noNormalAttack', eff.duration == null ? phase.duration : eff.duration, { sourceName });
          }
          break;
        case 'noActive':
          for (const t of targets) {
            this.addState(t, 'noActive', eff.duration == null ? phase.duration : eff.duration, { sourceName });
          }
          break;
        case 'morale': {
          const val = this.effectValue(u, eff);
          for (const t of targets) {
            /* 条件：目标士气低于阈值才生效（如【悬权而动】友军群体士气低于160时…） */
            if (eff.ifTargetMoraleBelow != null && toNum(t.morale, 100) >= toNum(eff.ifTargetMoraleBelow, 160)) continue;
            const before = toNum(t.morale, 100);
            t.morale = Math.max(0, Math.min(200, before + val));
            this.entry('morale', `${this.unitName(t)}士气${val >= 0 ? '提高' : '降低'}${roundHalf(Math.abs(t.morale - before))}（当前${roundHalf(t.morale)}，${sourceName}）`, { side: t.side, uid: t.uid });
            if (t.morale > before) this.fireMoraleUp(t, before);
          }
          break;
        }
        case 'purge':
          for (const t of targets) this.purgeUnit(t, sourceName);
          break;
        case 'troopCost': {
          /* 「以一定兵力为代价」（如【存嗣流愿】）：直接扣除代价兵力，不走增伤/减伤/规避结算。
             官方描述未给出具体数值，这里按当前兵力比例扣除（默认 5%，可用 effect.ratio 或 effect.amount 调整）。 */
          const ratio = eff.ratio == null ? 0.05 : toNum(eff.ratio, 0.05);
          for (const t of targets) {
            if (!this.isAlive(t)) continue;
            let loss = eff.amount != null ? Math.floor(toNum(eff.amount, 0)) : Math.floor(t.troops * ratio);
            if (eff.amount == null && ratio > 0) loss = Math.max(1, loss);
            if (!(loss > 0)) continue;
            loss = Math.min(loss, t.troops);
            t.troops -= loss;
            t.wounded += Math.floor(loss * 0.95);
            this.entry('damage', `${this.unitName(u)}的【${sourceName}】使${this.unitName(t)}损失了${loss}兵力（${t.troops}）`, {
              side: t.side, uid: t.uid, sourceUid: u.uid, amount: loss, remaining: t.troops,
              detail: { dmgType: 'cost', modSum: 0, crit: false, cost: true, raw: loss, final: loss }
            });
            if (!this.isAlive(t)) this.killUnit(t, null);
            if (this.over) break;
          }
          break;
        }
        case 'steal': {
          const stats = eff.stats || ['attack', 'def', 'ruse', 'speed'];
          const stat = stats[Math.floor(this.rng() * stats.length)];
          const value = this.effectValue(u, eff);
          const dur = eff.duration == null ? phase.duration : eff.duration;
          for (const t of targets) {
            this.addStatMod(t, {
              stat, mode: eff.mode || 'flat', value: -value, duration: dur, sourceName,
              sourceKind: tactic.kind, conflict: 'steal:' + stat, tacticId: tactic.id, ownerUid: owner.uid
            });
            if (eff.toSelf !== false && this.isAlive(u)) {
              this.addStatMod(u, {
                stat, mode: eff.mode || 'flat', value, duration: dur, sourceName,
                sourceKind: tactic.kind, conflict: 'stealGain:' + stat, tacticId: tactic.id, ownerUid: owner.uid
              });
            }
          }
          break;
        }
        case 'targetRedirect': {
          for (const t of targets) {
            if (!t || t.dead) continue;
            t.targetRedirects = t.targetRedirects || [];
            t.targetRedirects.push({ chance: toNum(eff.redirectChance, 0.4), pos: eff.pos || 'rear', remaining: eff.times == null ? 1 : toNum(eff.times, 1), sourceName });
            this.entry('buff', `${this.unitName(t)}获得【${sourceName}】效果：下次攻击有${pct(toNum(eff.redirectChance, 0.4))}几率选中敌军${{ rear: '大营', mid: '中军', front: '前锋' }[eff.pos || 'rear']}`, { side: t.side, uid: t.uid });
          }
          break;
        }
        case 'stackOnBoost': {
          /* 友军进行指定类型攻击时，按本次增伤幅度累计，每达到 per 给拥有者叠 1 层（上限 max） */
          this.boostWatchers = this.boostWatchers || [];
          this.boostWatchers.push({ owner: u, side: u.side, per: toNum(eff.per, 0.4), max: eff.max == null ? 20 : toNum(eff.max, 20), scope: eff.scope || 'normal', key: eff.key || 'boost', acc: 0, sourceName, tacticId: tactic.id });
          break;
        }
        case 'layerComboAttack': {
          /* 普攻后消耗叠层：每消耗 cost 层额外发动一次普通攻击，直至不足 */
          if (u._inLayerCombo) break;
          const key = eff.key; const cost = Math.max(1, Math.floor(toNum(eff.cost, 4)));
          u._layers = u._layers || {}; u._layers[key] = toNum(u._layers[key], 0);
          let guard = 0;
          while (u._layers[key] >= cost && guard++ < 12 && this.isAlive(u)) {
            u._layers[key] -= cost;
            u._inLayerCombo = true;
            const tgt = this.selectNormalTarget(u);
            if (tgt) { this.entry('attack', `${this.unitName(u)}的【${sourceName}】消耗${cost}层，额外发动普通攻击`, { side: u.side, uid: u.uid }); this.performNormalHit(u, tgt, 1); }
            u._inLayerCombo = false;
          }
          break;
        }
        case 'shareLedger': {
          /* 记录「伤害分担」台账：友军受伤时按 share 比例记入拥有者名下 */
          this.shareLedgers = this.shareLedgers || [];
          if (!this.shareLedgers.some(x => x.owner === u)) this.shareLedgers.push({ owner: u, side: u.side, share: toNum(eff.share, 0.32) });
          break;
        }
        case 'ledgerRebate': {
          /* 按台账对拥有者回结伤害：比例随回合上升（每回合 +step） */
          const led = (this.shareLedgers || []).find(x => x.owner === u);
          if (!led) break;
          const total = led.total || 0;
          led.total = 0;
          const startR = eff.startRound == null ? 2 : toNum(eff.startRound, 2);
          if (this.round < startR || total <= 0) break;
          const ratio = Math.min(1, toNum(eff.baseRatio, 0.5) + toNum(eff.step, 0.1) * (this.round - startR));
          const dmg = Math.round(total * ratio);
          if (dmg > 0 && this.isAlive(u)) {
            const real = Math.min(dmg, u.troops);
            u.troops -= real;
            u.wounded += Math.round(real * 0.95);
            this.entry('trigger', `${this.unitName(u)}受到【${sourceName}】反噬，损失了${real}兵力`, { side: u.side, uid: u.uid, amount: real });
          }
          break;
        }
        case 'grantAllyTactics': {
          /* 每回合使自身习得的指定被动战法效果对友军 min~max 名随机目标生效一次 */
          const names = eff.names || [];
          if (!names.length) break;
          const pool = this.livingTeam(u.side).filter(x => x !== u);
          const minT = Math.max(1, Math.floor(toNum(eff.minTargets, 1)));
          const maxT = Math.max(minT, Math.floor(toNum(eff.maxTargets, 2)));
          const k = minT + Math.floor(this.rng() * (maxT - minT + 1));
          const chosen = sample(pool.length ? pool : [u], Math.min(k, Math.max(1, pool.length || 1)), this.rng);
          for (const nm of names) {
            const raw = findTactic(nm);
            if (!raw) continue;
            const entry = { tactic: raw, source: 'extra', lvl: 10 };
            for (const ph of (raw.phases || [])) {
              if (ph.on !== 'roundStart' && ph.on !== 'prep') continue;
              this.executePhase(u, entry, ph, { kind: 'passive', forceTargets: chosen.slice(), tacticDistance: 5 });
            }
          }
          if (chosen.length) this.entry('trigger', `${this.unitName(u)}的【${sourceName}】使${names.map(x => '【' + x + '】').join('')}对${chosen.map(x => this.unitName(x)).join('、')}生效`, { side: u.side, uid: u.uid });
          break;
        }
        case 'pending': {
          for (const t of targets) {
            if (eff.when === 'control' || eff.controls || eff.control) {
              t.pendingControls = t.pendingControls || [];
              t.pendingControls.push({
                controls: eff.controls || (eff.control ? [eff.control] : []), chance: eff.pChance == null ? 1 : toNum(eff.pChance, 1),
                duration: eff.controlDuration == null ? 1 : toNum(eff.controlDuration, 1),
                sourceName: sourceName, sourceKind: tactic.kind, sourceUid: u.uid
              });
              this.entry('trigger', `${this.unitName(t)}将在下一次行动时受到延迟效果（${sourceName}）`, { side: t.side, uid: t.uid });
            } else {
              t.pendingActions = t.pendingActions || [];
              let round = null;
              if (eff.atRound != null) round = toNum(eff.atRound, this.round);
              else if (eff.atRoundOffset != null) round = this.round + toNum(eff.atRoundOffset, 1);
              t.pendingActions.push({
                round, casterTarget: eff.caster !== 'owner', casterUid: u.uid, tacticEntry, label: eff.label || sourceName,
                phase: { target: eff.innerTarget || {}, effects: eff.innerEffects || [], pickOne: !!eff.innerPickOne }
              });
              this.entry('trigger', `${this.unitName(t)}获得延迟效果（${sourceName}${round ? '，第' + round + '回合行动时' : '，下次行动时'}发动）`, { side: t.side, uid: t.uid });
            }
          }
          break;
        }
        default:
          break;
      }
    }
    effectValue(u, eff) {
      let v = toNum(eff.value, 0);
      if (eff.growth) v += eff.growth * ((u.stats[eff.scale || 'ruse'] || 0) - 80);
      return v;
    }
    effectRate(u, eff) {
      let v = toNum(eff.rate, 0);
      if (eff.growth) v += eff.growth * ((u.stats[eff.scale || 'ruse'] || 0) - 80);
      return Math.max(0, v);
    }

    /* ---------------- 伤害与恢复 ---------------- */
    collectMods(source, target, opts) {
      const items = []; let sum = 0; const consume = [];
      const isDot = opts.kind === 'dot';
      const modValue = (m) => {
        let v = m.value || 0;
        if (m.perDistance) v += m.perDistance * Math.max(0, this.distanceBetween(source, target) - 1);
        return v;
      };
      const check = (m) => {
        if (!modValue(m)) return false;
        if (m.charges != null && m.charges <= 0) return false;
        if (m.minRound && this.round < m.minRound) return false;
        if (m.maxRound && this.round > m.maxRound) return false;
        if (m.terrain && m.terrain !== this.terrain) return false;
        if (m.vsSystem && target.system !== m.vsSystem) return false;
        if (m.fromSystem && source.system !== m.fromSystem) return false;
        if (m.fromSystems && !m.fromSystems.includes(source.system)) return false;
        /* 只对「与自身阵营不同」的目标生效（如【合纵连横】对非自身阵营武将增伤） */
        if (m.vsOtherSystem && source.system === target.system) return false;
        if (m.vsPos && (!m.vsPos.includes(target.posKey))) return false;
        if (m.vsMostTroops) {
          const enemies = this.livingEnemies(source.side);
          let best = null;
          for (const e of enemies) if (!best || e.troops > best.troops) best = e;
          if (best !== target) return false;
        }
        if (m.vsLeastTroops) {
          const enemies = this.livingEnemies(source.side);
          let lowest = null;
          for (const e of enemies) if (!lowest || e.troops < lowest.troops) lowest = e;
          if (lowest !== target) return false;
        }
        if (m.dmgType && opts.dmgType !== m.dmgType) return false;
        // 限定只对指定战法生效（如【守静却敌】受恢复时叠层的增伤只作用于本战法伤害）
        if (m.tacticNames && (!opts.tacticName || m.tacticNames.indexOf(opts.tacticName) < 0)) return false;
        // 「敌方（此处指伤害来源）存在妖术等持续伤害效果时」才生效
        if (m.requireSelfDot && !(source.dots || []).some(d => d.type === m.requireSelfDot)) return false;
        if (m.condition === 'controlled' && !this.isControlled(target)) return false;
        if (m.condition === 'combo' && !this.hasState(source, 'combo')) return false;
        if (m.mainTacticOnly) {
          const main = source.tactics.find(t => t.source === 'main');
          if (!opts.tacticId || !main || main.tactic.id !== opts.tacticId) return false;
        }
        if (m.exceptFire && (opts.element === 'fire' || (isDot && opts.dotType === 'burn'))) return false;
        if (isDot) {
          if (m.dtype !== 'dot') return false;
        } else {
          if (m.dtype === 'all') { /* ok */ }
          else if (m.dtype === 'phys' || m.dtype === 'strat') { if (opts.dmgType !== m.dtype) return false; }
          else if (m.dtype === 'normal') { if (opts.kind !== 'normal' && opts.kind !== 'counter' && opts.kind !== 'split') return false; }
          else if (m.dtype === 'activeChase') { if (opts.kind !== 'active' && opts.kind !== 'chase') return false; }
          else if (m.dtype === 'active' || m.dtype === 'chase' || m.dtype === 'command' || m.dtype === 'passive') { if (opts.kind !== m.dtype) return false; }
          else if (m.dtype === 'dot') { return false; }
        }
        return true;
      };
      const cands = [];
      const add = (m, who) => {
        if (!check(m)) return;
        // 「有 X% 几率使本次伤害提高/降低」：每次结算独立判定
        if (m.procChance != null && !this.roll(m.procChance)) return;
        const mv = modValue(m);
        if (!mv) return;
        cands.push({ m, mv, who });
        if (m.charges != null) consume.push(m);
      };
      for (const m of source.mods) if (m.side === 'dealt') add(m, '战法');
      for (const m of target.mods) if (m.side === 'taken') add(m, '战法');
      /* 增减伤冲突规则：同一性质战法（指挥/主动/追击/被动）的同类增减伤只取最强的一份；
         不同性质战法之间可以叠加；明确可叠加（stacks>1）的效果先按层求和再参与比较。 */
      const buckets = new Map();
      for (const c of cands) {
        const m = c.m;
        const kind = this.modKind(m);
        const sign = c.mv >= 0 ? '+' : '-';
        const srcId = (m.tacticId != null ? 't:' + m.tacticId : 's:' + (m.sourceName || '')) + '|' + (m.stackable ? 'S' : 'F');
        const bk = kind + '|' + m.side + '|' + sign;
        const gk = bk + '|' + srcId;
        let b = buckets.get(bk);
        if (!b) { b = new Map(); buckets.set(bk, b); }
        let g = b.get(gk);
        if (!g) { g = { stackable: !!m.stackable, sum: 0, best: null, bestAbs: -1, items: [] }; b.set(gk, g); }
        if (m.stackable) { g.sum += c.mv; g.items.push(c); }
        else if (Math.abs(c.mv) > g.bestAbs) { g.bestAbs = Math.abs(c.mv); g.best = c; }
      }
      const pushItem = (c) => {
        const m = c.m;
        items.push({
          source: m.sourceName || c.who, value: c.mv, side: m.side, charges: m.charges,
          tacticId: m.tacticId == null ? null : m.tacticId, ownerUid: m.ownerUid || null,
          owner: m.ownerUid && this.byUid[m.ownerUid] ? this.byUid[m.ownerUid].hero.name : ''
        });
      };
      for (const b of buckets.values()) {
        let win = null, wAbs = -1;
        for (const g of b.values()) {
          const total = g.stackable ? g.sum : (g.best ? g.best.mv : 0);
          if (Math.abs(total) > wAbs) { wAbs = Math.abs(total); win = g; }
        }
        if (!win) continue;
        if (win.stackable) { for (const c of win.items) pushItem(c); }
        else if (win.best) pushItem(win.best);
        const total = win.stackable ? win.sum : (win.best ? win.best.mv : 0);
        sum += total;
      }
      if (isDot) {
        for (const b of source.dotBoosts) {
          if (b.duration == null || b.duration !== 0) { sum += b.value; items.push({ source: b.sourceName || 'DOT加成', value: b.value, side: 'dealt' }); }
        }
      }
      if (source.straightShot && !isDot) {
        const dist = this.distanceBetween(source, target);
        const v = 0.10 - Math.max(0, dist - 1) * 0.02;
        sum += v; items.push({ source: '直射', value: v, side: 'dealt' });
      }
      const restraintPenalty = this.restraintPenalty(source, target, opts);
      if (restraintPenalty) {
        sum += restraintPenalty;
        items.push({ source: '兵种克制', value: restraintPenalty, side: 'dealt' });
      }
      return { sum, items, consume, restraintPenalty };
    }
    restraintPenalty(source, target, opts) {
      if (opts && opts.ignoreRestraint) return 0;
      if (source.troopDef && source.troopDef.immuneRestraint) return 0;
      const sysS = source.system;
      const baseWeak = DATA.systems[sysS] && DATA.systems[sysS].weak;
      const srcWeak = source.troopDef && source.troopDef.weakOverride;
      const targetOverride = target.troopDef && target.troopDef.restrainOverride;
      // 兵种自带的弱项覆盖基础克制环；目标的克制覆盖可额外命中源兵种
      let countered = target.system === (srcWeak || baseWeak);
      if (targetOverride && targetOverride === sysS) countered = true;
      return countered ? -0.3 : 0;
    }
    calcDamage(source, target, opts) {
      const F = DMG_FORMULA;
      const dmgType = opts.dmgType === 'strat' ? 'strat' : 'phys';
      const isDot = opts.kind === 'dot';
      const dotType = isDot ? (opts.dotType || null) : null;
      // 物理：普通物理 / 动摇（持续伤害）；策略：普通策略(含火攻、策略反噬) / 燃烧·恐慌·妖术（系数减半）
      const isShake = isDot && dmgType === 'phys' && dotType === 'shake';
      const isLightDot = isDot && dmgType === 'strat' && (dotType === 'burn' || dotType === 'panic' || dotType === 'poison');
      const baseAttr = dmgType === 'phys' ? toNum(source.stats.attack, 0) : toNum(source.stats.ruse, 0);
      const level = source.level;
      const srcTroops = Math.max(0, toNum(source.troops, 0));
      // 伤害率 = 基础伤害率 + 伤害率增长率 ×（对应属性 − 80），最终按 1% 取整（八舍九入）
      const rateBase = Math.max(0, toNum(opts.rate, 1));
      let rate = rateBase;
      let rateGrowth = 0, rateAttr = null, rateAttrName = null;
      if (opts.growth) {
        const scale = opts.scale || (dmgType === 'phys' ? 'attack' : 'ruse');
        rateAttrName = scale;
        rateAttr = toNum(source.stats[scale], baseAttr);
        rateGrowth = toNum(opts.growth, 0);
        rate += rateGrowth * (rateAttr - 80);
      }
      rate = roundRate1(Math.max(0, rate));
      // 无视防御 / 无视谋略：相加后按比例扣减目标对应属性
      let defPct = toNum(opts.ignoreDefPct, 0), resPct = toNum(opts.ignoreResPct, 0);
      for (const p of source.pierces || []) {
        if (p.duration === 0) continue;
        if (p.defPct) defPct += toNum(p.defPct, 0);
        if (p.resPct) resPct += toNum(p.resPct, 0);
      }
      defPct = clamp(defPct, 0, 1);
      resPct = clamp(resPct, 0, 1);
      let ignoreRestraint = !!opts.ignoreRestraint;
      if (!isDot && source.ignoreRestraintOnce) { ignoreRestraint = true; source.ignoreRestraintOnce = false; this.entry('buff', `${this.unitName(source)}的首次伤害无视兵种相克`, { side: source.side, uid: source.uid }); }
      const mod = this.collectMods(source, target, Object.assign({}, opts, { dmgType, dotType: opts.dotType, ignoreRestraint }));
      this.consumeMods(mod.consume);
      const modMult = Math.max(0.1, 1 + mod.sum);

      // ---- 三部分伤害 ----
      let troopBase, attrBase, mainBase, mainValue;
      let attrCoef = 0, diff = null, defEff = null, diffFactor = 1, ruseEff = null, intelFactor = 1;
      if (dmgType === 'phys') {
        const rawTroop = F.physTroopK * srcTroops / (F.physTroopBase + srcTroops);
        troopBase = isShake ? rawTroop / F.dotTroopDiv : rawTroop;
        // 攻击基础伤害：随机数 0.30, 0.31, ..., 0.39 十档等概率；动摇固定 0.4
        attrCoef = isShake ? F.shakeAttrCoef : (30 + Math.floor(this.rng() * F.physRandomSteps)) / 100;
        attrBase = baseAttr * attrCoef * rate * modMult;
        defEff = Math.max(0, toNum(target.stats.def, 0) * (1 - defPct));
        diff = baseAttr - defEff;
        diffFactor = diff >= 0 ? 3 - 500 / (250 + diff) : 100 / (100 - diff);
        mainValue = F.mainK * srcTroops / (F.mainBase + srcTroops);
        mainBase = mainValue * rate * modMult * diffFactor;
      } else {
        const rawTroop = F.stratTroopK * srcTroops / (F.stratTroopBase + srcTroops);
        troopBase = isLightDot ? rawTroop / F.dotTroopDiv : rawTroop;
        attrCoef = isLightDot ? F.stratDotAttrCoef : F.stratAttrCoef;
        // 目标谋略' = 目标谋略 × (1 − Σ无视谋略)；≥50 时按曲线降低策略伤害，<50 记 1
        ruseEff = Math.max(0, toNum(target.stats.ruse, 0) * (1 - resPct));
        intelFactor = ruseEff >= F.intelThreshold ? 1 - (75 - 9375 / (75 + ruseEff)) / 100 : 1;
        attrBase = baseAttr * attrCoef * modMult * intelFactor;
        mainValue = F.mainK * srcTroops / (F.mainBase + srcTroops);
        mainBase = mainValue * rate * modMult * intelFactor;
      }
      const beforeCrit = Math.max(0, troopBase + attrBase + mainBase);

      // 暴击：保留原有机制，作为最终总伤害的乘区
      let crit = false;
      const critRate = opts.critRate != null
        ? Math.max(toNum(source.critRate, 0), toNum(opts.critRate, 0))
        : toNum(source.critRate, 0);
      if (!isDot && critRate > 0) {
        crit = this.rng() < Math.min(0.5, critRate);
        if (crit) source.statsCount.crits++;
      }
      const critMult = crit ? (1.5 + toNum(source.critDamageBonus, 0)) : 1;
      const total = beforeCrit * critMult;
      const raw = Math.max(0, Math.floor(total));
      const subKind = dmgType === 'phys' ? (isShake ? 'shake' : 'normal') : (isLightDot ? 'stratDotLight' : 'stratNormal');
      return {
        formula: 'three-part-v2',
        raw, total, beforeCrit,
        dmgType, subKind, isDot, dotType,
        baseAttr, rate, rateBase, rateGrowth, rateAttr, rateAttrName,
        troopBase, attrBase, mainBase, mainValue,
        attrCoef, diff, defEff, diffFactor, ruseEff, intelFactor,
        defPct, resPct,
        modMult, modSum: mod.sum, mods: mod.items, modItems: mod.items,
        restraintPenalty: mod.restraintPenalty || 0,
        crit, critMult, critRate,
        sourceLevel: level, srcTroops, targetTroops: target.troops, modFloor: 1 + mod.sum < 0.1
      };
    }
    consumeMods(list) {
      for (const m of list) {
        if (m.charges == null) continue;
        m.charges -= 1;
        if (m.charges <= 0) m.duration = 0;
      }
    }
    /* 伤害连锁深度保护：任何「受击 → 反击 / 分摊 / 追加伤害 → 再次受击」的递归链
       都会被限制在 RULES.trigger.maxDamageChain 层以内，避免数据异常时无限递归爆栈。 */
    dealDamage(source, target, opts) {
      const depth = this.dmgDepth || 0;
      if (depth === 0) this.dmgChainId = (this.dmgChainId || 0) + 1; // 新的顶层伤害事件：开启一轮伤害连锁
      const cap = Math.max(1, toNum(RULES.trigger.maxDamageChain, 6));
      if (depth >= cap) {
        if (!this._dmgChainAborted) {
          this._dmgChainAborted = true;
          this.entry('system', `伤害连锁已达 ${cap} 层上限，本次连锁伤害中止`, { side: target && target.side, uid: target && target.uid });
        }
        return { hit: false, applied: 0, aborted: true };
      }
      this.dmgDepth = depth + 1;
      try {
        return this._dealDamageInner(source, target, opts);
      } finally {
        this.dmgDepth = depth;
      }
    }
    _dealDamageInner(source, target, opts) {
      if (!this.isAlive(target) || this.over) return { hit: false, applied: 0 };
      opts = opts || {};
      this._pendingLedger = { target, kind: opts.kind };
      if (!opts.noBeforeDamaged) {
        this.fireBeforeDamaged(target, source, { damageOpts: opts });
        if (this.over || !this.isAlive(target)) return { hit: false, applied: 0 };
      }
      const calc = this.calcDamage(source, target, opts);
      /* 伤害分担台账：友军受伤时按 share 把「被承担部分」记到拥有者名下 */
      if (this.shareLedgers && this.shareLedgers.length) {
        for (const led of this.shareLedgers) {
          if (!this.isAlive(led.owner) || target.side !== led.side) continue;
          led.total = toNum(led.total, 0) + Math.max(0, toNum(calc.raw, 0)) * toNum(led.share, 0.32);
        }
      }
      /* 增伤幅度叠层监测：友军普通攻击的增伤合计每达到 per 给拥有者叠 1 层 */
      if (this.boostWatchers && this.boostWatchers.length && (opts.kind || '') === 'normal') {
        for (const bw of this.boostWatchers) {
          if (!this.isAlive(bw.owner) || source.side !== bw.side) continue;
          bw.acc = toNum(bw.acc, 0) + Math.max(0, toNum(calc.modSum, 0));
          while (bw.acc >= bw.per) {
            bw.acc -= bw.per;
            bw.owner._layers = bw.owner._layers || {};
            const cur = toNum(bw.owner._layers[bw.key], 0);
            if (cur >= bw.max) { bw.acc = 0; break; }
            bw.owner._layers[bw.key] = cur + 1;
            this.entry('buff', `${this.unitName(bw.owner)}获得1层【${bw.sourceName}】（${cur + 1}/${bw.max}）`, { side: bw.owner.side, uid: bw.owner.uid });
          }
        }
      }
      let hit = true, evaded = false, absorbed = 0;
      const ignoreEvade = !!opts.ignoreEvade || this.hasState(source, 'ignoreEvade');
      if (!ignoreEvade) {
        const ev = this.getState(target, 'evade');
        if (ev && ev.sharedKey && this.round >= 1) {
          const res = this.consumeSharedEvade(target, 'damage', source);
          if (res && res.hit) {
            evaded = true; hit = false;
            this.entry('dodge', `${this.unitName(target)}触发【${ev.sourceName || '规避'}】规避了${this.unitName(source)}的${opts.tacticName || KIND_NAMES[opts.kind] || '伤害'}（剩余${res.left}次）`, { side: target.side, uid: target.uid, sourceUid: source.uid });
          }
          if (res && res.exhaustKey) this.triggerSharedExhaust(this.sharedCounters[res.exhaustKey]);
        } else if (ev && ev.stacks > 0) {
          const evChance = ev.evadeChance == null ? 1 : ev.evadeChance;
          ev.stacks -= 1;
          if (evChance >= 1 || this.roll(evChance)) {
            evaded = true; hit = false;
            if (ev.stacks <= 0) ev.duration = 0;
            this.entry('dodge', `${this.unitName(target)}处于规避状态，${this.unitName(source)}的伤害无效`, { side: target.side, uid: target.uid, sourceUid: source.uid });
          } else {
            if (ev.stacks <= 0) ev.duration = 0;
            this.entry('dodge', `${this.unitName(target)}的规避未能生效（几率${pct(evChance)}），本次伤害正常结算`, { side: target.side, uid: target.uid, sourceUid: source.uid });
          }
        }
      }
      let damage = evaded ? 0 : calc.raw;
      if (!evaded && target.shields.length) {
        for (const sh of target.shields) {
          if (damage <= 0) break;
          const take = Math.min(sh.value, damage);
          sh.value -= take; damage -= take; absorbed += take;
          if (sh.value <= 0) sh.duration = 0;
        }
        target.shields = target.shields.filter(s => s.duration !== 0 && s.value > 0);
        if (absorbed > 0) this.entry('shield', `${this.unitName(target)}的护盾吸收${absorbed}兵力伤害`, { side: target.side, uid: target.uid });
      }
      const amount = evaded ? 0 : Math.floor(damage);
      /* 最终造成伤害前，单独输出本次伤害的增减幅汇总行（官方 624/625/626）。
         同时挂 dmgModInfo 供前端点击百分比穿透查看本次伤害的增减伤来源明细。 */
      if (!evaded && calc.raw > 0 && (calc.modFloor || Math.abs(calc.modSum) >= 0.0005)) {
        const dmgModInfo = {
          sourceName: source.hero.name, tacticName: opts.tacticName || '', targetName: target.hero.name,
          mods: (calc.mods || []).map(m => ({ owner: m.owner || '', source: m.source || '', value: m.value })),
          modSum: calc.modSum, restraintPenalty: calc.restraintPenalty || 0, modFloor: !!calc.modFloor
        };
        if (calc.modFloor) {
          this.entry('dmgmod', `${this.unitName(source)}该次造成伤害大幅降低`, { side: source.side, uid: source.uid, sourceUid: source.uid, dmgModInfo });
        } else {
          const modPct = pct(Math.abs(calc.modSum));
          this.entry('dmgmod', `${this.unitName(source)}该次造成伤害共计${calc.modSum > 0 ? '提高' : '降低'}${modPct}`, { side: source.side, uid: source.uid, sourceUid: source.uid, modSum: calc.modSum, dmgModInfo });
        }
      }
      const detail = Object.assign({}, calc, {
        type: opts.kind || 'active',
        raw: calc.raw, absorbed, final: amount, evaded,
        sourceName: source.hero.name, targetName: target.hero.name, tacticName: opts.tacticName || ''
      });
      if (!evaded) this.applyLoss(source, target, amount, opts, detail);
      else {
        this.entry('damage', `${this.unitName(target)}规避了${this.unitName(source)}的${opts.tacticName || KIND_NAMES[opts.kind] || '伤害'}（0）`, {
          side: target.side, uid: target.uid, sourceUid: source.uid, amount: 0, remaining: target.troops, detail, evaded: true
        });
      }
      // 规避时本次伤害无效：hit=false，调用方不再触发分兵/追击/反击等造成伤害后效果
      return { hit, evaded, applied: evaded ? 0 : amount, crit: calc.crit, detail };
    }
    creditDamageAttribution(source, opts, detail, loss) {
      if (!(loss > 0)) return;
      const owner = opts.tacticOwnerUid ? (this.byUid[opts.tacticOwnerUid] || source) : source;
      if (opts.tacticId != null) this.creditTactic(owner, opts.tacticId, 'damage', loss);
      const mods = detail && detail.mods;
      if (!mods || !mods.length) return;
      // “增伤”只统计战法为其他队友提供的增益与对敌易伤，拥有者自身造成的伤害不计入
      const positive = mods.filter(m => m.value > 0 && m.tacticId != null && m.ownerUid &&
        m.ownerUid !== source.uid);
      if (!positive.length) return;
      const positiveSum = positive.reduce((a, m) => a + m.value, 0);
      const mult = Math.max(0.1, 1 + detail.modSum);
      const baseMult = Math.max(0.1, 1 + detail.modSum - positiveSum);
      const extra = loss * (mult - baseMult) / mult;
      if (!(extra > 0)) return;
      for (const m of positive) {
        const modOwner = this.byUid[m.ownerUid];
        if (!modOwner) continue;
        this.creditTactic(modOwner, m.tacticId, 'boost', extra * m.value / positiveSum);
      }
    }
    applyLoss(source, target, amount, opts, detail) {
      if (amount > 0) {
        const loss = Math.min(target.troops, amount);
        target.troops -= loss;
        const wounded = Math.floor(loss * 0.95);
        target.wounded += wounded;
        target.statsCount.taken += loss;
        source.statsCount.dealt += loss;
        if (opts.kind === 'dot') source.statsCount.dotDamage += loss;
        this.creditDamageAttribution(source, opts, detail, loss);
        const critTxt = detail.crit ? '（暴击）' : '';
        const restraintTxt = detail.restraintPenalty ? `，其中兵种克制${pct(detail.restraintPenalty)}` : '';
        const sumTxt = `（Σ${signPct(detail.modSum)}${restraintTxt}）`;
        const critTxt2 = detail.crit ? '×暴击' + detail.critMult.toFixed(2) : '';
        let detailTxt;
        if (detail.dmgType === 'strat') {
          const light = detail.subKind === 'stratDotLight';
          const subTxt = light ? '，燃烧/恐慌/妖术×1/3' : '';
          detailTxt = `兵力基础${detail.troopBase.toFixed(1)}（178×兵力${detail.srcTroops}÷(6459+兵力)${subTxt}）+谋略基础${detail.attrBase.toFixed(1)}（谋略${Math.round(detail.baseAttr)}×${light ? '0.25' : '0.5'}×增减伤${detail.modMult.toFixed(2)}${sumTxt}×目标谋略影响${detail.intelFactor.toFixed(3)}）+主要伤害${detail.mainBase.toFixed(1)}（兵力值${detail.mainValue.toFixed(1)}×伤害率${pct(detail.rate)}×增减伤${detail.modMult.toFixed(2)}×目标谋略影响${detail.intelFactor.toFixed(3)}）${critTxt2}`;
        } else {
          const shake = detail.subKind === 'shake';
          const coefTxt = shake ? '0.4（动摇）' : `随机${detail.attrCoef.toFixed(2)}`;
          const subTxt = shake ? '，动摇×1/3' : '';
          detailTxt = `兵力基础${detail.troopBase.toFixed(1)}（373×兵力${detail.srcTroops}÷(7700+兵力)${subTxt}）+攻击基础${detail.attrBase.toFixed(1)}（攻击${Math.round(detail.baseAttr)}×${coefTxt}×伤害率${pct(detail.rate)}×增减伤${detail.modMult.toFixed(2)}${sumTxt}）+主要伤害${detail.mainBase.toFixed(1)}（兵力值${detail.mainValue.toFixed(1)}×伤害率${pct(detail.rate)}×增减伤${detail.modMult.toFixed(2)}×攻防差影响${detail.diffFactor.toFixed(3)}）${critTxt2}`;
        }
        const tacticOwner = opts.tacticName && opts.tacticOwnerUid && opts.tacticOwnerUid !== source.uid
          ? this.byUid[opts.tacticOwnerUid] : null;
        const actor = tacticOwner || source;
        this.entry('damage', `${this.unitName(actor)}的${opts.tacticName ? '【' + opts.tacticName + '】' : KIND_NAMES[opts.kind] || '伤害'}使${this.unitName(target)}损失了${loss}兵力（${target.troops}）${critTxt}`, {
          side: target.side, uid: target.uid, sourceUid: source.uid, amount: loss, remaining: target.troops,
          detail, detailText: detailTxt, crit: detail.crit, damageType: detail.dmgType, kind: opts.kind
        });
        if (detail.crit) this.entry('crit', `${this.unitName(actor)}触发暴击，暴击倍率${detail.critMult.toFixed(2)}`, { side: source.side, uid: source.uid });
      } else if (!detail.evaded) {
        this.entry('damage', `${this.unitName(target)}受到0兵力伤害（${target.troops}）`, { side: target.side, uid: target.uid, sourceUid: source.uid, amount: 0, remaining: target.troops, detail });
      }
      if (target.specials.has('vineArmor') && (opts.element === 'fire' || (opts.kind === 'dot' && opts.dotType === 'burn'))) {
        this.addControl(target, 'berserk', 2, { sourceName: '藤甲兵', silent: false });
      }
      this.afterDamage(source, target, amount, opts, detail);
    }
    afterDamage(source, target, amount, opts, detail) {
      if (!this.isAlive(target)) { this.killUnit(target, source); }
      if (this.over) return;
      if (amount > 0 && !opts.noDealtAura) this.fireDealtDamage(source, target, { amount, opts, detail, dmgType: detail.dmgType });
      if (this.over) return;
      this.fireDamaged(target, source, { amount, opts, detail });
      if (this.over) return;
      /* 策略伤害后的衰减（如【言出必克】每次受策略攻击减伤降 1/8） */
      if (amount > 0 && detail && detail.dmgType === 'strat' && opts.kind !== 'dot' && !opts.fromShare) {
        for (const m of target.mods) {
          if (!m.decayOnStrat || m.duration === 0) continue;
          const step = Math.abs(toNum(m.decayBase, m.value)) * toNum(m.decayOnStrat, 0.125);
          const old = m.value;
          m.value = old < 0 ? Math.min(0, old + step) : Math.max(0, old - step);
          if (Math.abs(m.value - old) > 1e-9) this.entry('buff', `${this.unitName(target)}的${m.sourceName || '减伤'}效果衰减：${pct(Math.abs(old))}→${pct(Math.abs(m.value))}`, { side: target.side, uid: target.uid });
        }
      }
      /* 分摊（如【言出必克】为友军分摊一次 50% 策略伤害） */
      if (amount > 0 && detail && detail.dmgType === 'strat' && opts.kind !== 'dot' && !opts.fromShare) {
        const sharer = this.livingTeam(target.side).find(a => a !== target && this.hasState(a, 'stratShare'));
        if (sharer) {
          const st = this.getState(sharer, 'stratShare');
          if (st) { st.duration = 0; sharer.states = sharer.states.filter(x => x !== st); }
          const share = Math.max(1, Math.floor(amount * 0.5));
          this.entry('trigger', `${this.unitName(sharer)}的${st ? st.sourceName || '' : ''}为${this.unitName(target)}分摊${share}策略伤害`, { side: sharer.side, uid: sharer.uid });
          const d2 = Object.assign({}, detail, { raw: share, final: share });
          this.applyLoss(sharer, sharer, share, Object.assign({}, opts, {
            kind: 'shared', fromShare: true, noDealtAura: true, noBeforeDamaged: true,
            tacticName: '分摊', tacticId: null, tacticOwnerUid: null
          }), d2);
        }
      }
      /* 追击标记（如【忠克猛烈】：目标每受 1 次攻击伤害，陈到对其攻击 1 次） */
      if (amount > 0 && target.watch && this.isAlive(target) && this.isAlive(target.watch.caster) &&
          !opts.noWatch && opts.kind !== 'watch' && !detail.isDot && detail.dmgType === target.watch.dmgType &&
          this.round <= target.watch.expireRound && target.watch.left > 0) {
        const w = target.watch;
        w.left -= 1;
        this.entry('trigger', `${this.unitName(w.caster)}的【${w.sourceName}】触发，对${this.unitName(target)}发动攻击（剩余${w.left}次）`, { side: w.caster.side, uid: w.caster.uid });
        this.dealDamage(w.caster, target, {
          kind: 'watch', dmgType: w.dmgType, rate: w.rate, scale: 'attack', tacticName: w.sourceName,
          tacticId: w.tactic.id, tacticOwnerUid: w.caster.uid, ignoreRestraint: !!w.ignoreRestraint,
          ignoreDefPct: w.ignoreDefPct || 0, noWatch: true
        });
        if (w.left <= 0 || !this.isAlive(target)) target.watch = null;
      }
      if (this.over) return;
      // 马良「同心」：受到伤害的武将若处于同心状态，其余处于同心状态的友军为其分摊伤害。
      // 共享伤害走正常受击流程（fireDamaged），从而触发各自的「受击恢复 / 反击」等效果。
      if (!opts.fromShare && amount > 0 && this.hasState(target, 'together')) {
        this.applyTogetherShare(source, target, amount, detail, opts);
      }
      if (amount > 0 && opts.kind !== 'dot') this.triggerCondDots(target, 'damaged');
      if (!this.isAlive(target)) { this.killUnit(target, source); }
      if (this.over) return;
    }
    applyTogetherShare(source, target, amount, detail, opts) {
      if (this.over || amount <= 0) return;
      const allies = this.livingTeam(target.side).filter(a => a !== target && this.hasState(a, 'together'));
      if (!allies.length) return;
      const share = Math.max(1, Math.floor(amount * RULES.trigger.togetherShareRatio));
      for (const a of allies) {
        if (this.over) break;
        if (!this.isAlive(a)) continue;
        const d = Object.assign({}, detail, { raw: share, final: share, dmgType: detail.dmgType });
        this.applyLoss(source, a, share, Object.assign({}, opts, {
          kind: 'shared', fromShare: true, noDealtAura: true, noBeforeDamaged: true,
          tacticName: '同心', tacticId: null, tacticOwnerUid: null, dmgType: detail.dmgType
        }), d);
        this.entry('damage', `${this.unitName(a)}通过【同心】为${this.unitName(target)}分摊了${share}兵力伤害`, { side: a.side, uid: a.uid, sourceUid: source.uid, amount: share, remaining: a.troops, detail: d, togetherShare: true });
      }
    }
    killUnit(u, killer) {
      if (u.dead) return;
      u.dead = true;
      u.deathRound = this.round;
      u.troops = 0;
      u.wounded = Math.floor(u.wounded * 0.60);
      this.preparing = this.preparing.filter(p => p.unit !== u);
      if (killer && killer !== u) killer.statsCount.kills++;
      this.entry('death', `${this.unitName(u)}兵力归零，无法再战！${u.wounded ? '剩余伤兵' + u.wounded : ''}`, { side: u.side, uid: u.uid, dead: true });
      const team = this.teams[u.side];
      const key = team.rear;
      if (key && key.uid === u.uid) {
        this.finish(u.side === 'A' ? 'B' : 'A');
      } else if (team.heroes.every(x => x.dead)) {
        this.finish(u.side === 'A' ? 'B' : 'A');
      }
    }
    doHeal(source, target, rateOrAmount, opts) {
      opts = opts || {};
      if (!target || target.dead || target.troops <= 0) return 0;
      if (this.hasControl(target, 'noheal')) {
        this.entry('heal', `${this.unitName(target)}处于围困状态，无法恢复兵力`, { side: target.side, uid: target.uid });
        return 0;
      }
      let boost = 0;
      const healItems = [];
      for (const m of target.mods) if (m.side === 'healReceive' && (m.duration !== 0)) {
        boost += m.value;
        if (m.value) healItems.push({
          owner: m.ownerUid && this.byUid[m.ownerUid] ? this.byUid[m.ownerUid].hero.name : '',
          source: m.sourceName || '恢复效果', value: m.value
        });
      }
      /* 「造成的恢复效果提高」：叠加在治疗者身上（如【医者仁心XP】使我军张机/于吉/华佗治疗量提升） */
      if (source) for (const m of (source.mods || [])) if (m.side === 'healDealt' && m.duration !== 0) {
        boost += m.value;
        if (m.value) healItems.push({ owner: source.hero.name, source: m.sourceName || '恢复效果', value: m.value });
      }
      /* 官方句式：「【施法者】【战法】的急救效果使【目标】恢复了N兵力(M)」（休整用「为」，急救用「使」） */
      const healType = (opts.mode === 'hot' || opts.mode === 'rest') ? '休整' : '急救';
      const srcUnit = source && source !== target ? source : target;
      const logHeal = (amt) => {
        if (opts.silent) return;
        const txt = `${this.unitName(srcUnit)}${opts.sourceName ? '【' + opts.sourceName + '】' : ''}的${healType}效果使${this.unitName(target)}恢复了${amt}兵力（${target.troops}）`;
        this.entry('heal', txt, {
          side: target.side, uid: target.uid, sourceUid: source ? source.uid : null, amount: amt, remaining: target.troops,
          healInfo: { amount: amt, remaining: target.troops, boost, items: healItems }
        });
      };
      if (target.wounded <= 0) { logHeal(0); return 0; }
      let amount;
      if (opts.mode === 'leech') {
        amount = Math.floor((opts.rate != null ? opts.rate : 1) * (opts.amount != null ? opts.amount : rateOrAmount));
      } else {
        const rate = Math.max(0, rateOrAmount);
        amount = Math.floor(target.troops * 300 / (target.troops + 3500) * rate * (1 + boost));
      }
      amount = Math.max(0, Math.min(amount, target.wounded, target.maxTroops - target.troops));
      if (!amount) { logHeal(0); return 0; }
      target.troops += amount;
      target.wounded -= amount;
      if (source) source.statsCount.healed += amount;
      else target.statsCount.healed += amount;
      if (opts.tacticId != null) {
        const owner = opts.tacticOwnerUid ? (this.byUid[opts.tacticOwnerUid] || source || target) : (source || target);
        this.creditTactic(owner, opts.tacticId, 'heal', amount);
      }
      logHeal(amount);
      this.fireHealReceived(target, source, amount, opts);
      return amount;
    }

    /* ---------------- 回合结算 ---------------- */
    fireRoundEnd() {
      const list = this.triggers.filter(x => x.on === 'roundEnd' && this.isAlive(x.unit));
      for (const trig of list) this.tryTrigger(trig, {});
    }
    tickDotsFor(u) {
      if (!this.isAlive(u) || !u.dots.length) return;
      for (const d of u.dots.slice()) {
        if (this.over || !this.isAlive(u)) return;
        if (d.cond) continue;
        /* roundTick：回合开始类指挥的持续伤害已在 fireRoundStart 统一结算，此处不再重复跳伤 */
        if (d.roundTick) continue;
        if (d.armedSeq >= this.actionSeq) continue;
        this.resolveDot(d, u);
      }
    }
    triggerCondDots(u, kind) {
      if (!this.isAlive(u) || !u.dots.length) return;
      for (const d of u.dots.slice()) {
        if (this.over || !this.isAlive(u)) return;
        if (d.cond !== kind) continue;
        this.resolveDot(d, u);
      }
    }
    resolveDot(d, u, opt) {
      opt = opt || {};
      if (d.duration <= 0 || d.left <= 0) return;
      const src = this.byUid[d.sourceUid] || d.sourceUnit;
      if (!src) return;
      if (opt.extra) {
        // 「立即额外引发一次」只多打一跳，不吃原本的跳数与次数上限
      } else {
        d.left -= 1;
        d.duration -= 1;
      }
      this.dealDamage(src, u, {
        kind: 'dot', dmgType: d.dmg, rate: d.rate, tacticName: d.sourceName || DOT_NAMES[d.type],
        isDot: true, dotType: d.type, element: d.element, ignoreEvade: !!d.ignoreEvade,
        tacticId: d.tacticId == null ? null : d.tacticId, tacticOwnerUid: d.tacticOwnerUid || null,
        noChase: true
      });
      this.entry('dot', `${this.unitName(u)}受到${DOT_NAMES[d.type] || d.type}伤害`, { side: u.side, uid: u.uid });
    }
    woundedDecay() {
      for (const u of this.units) {
        if (u.wounded > 0) u.wounded = Math.floor(u.wounded * 0.87);
      }
    }
    expireDurations() {
      for (const u of this.units) {
        const expire = (arr) => {
          for (const x of arr) if (x.duration != null && x.duration !== 99 && x.duration > 0) x.duration -= 1;
          return arr.filter(x => x.duration == null || x.duration === 99 || x.duration > 0);
        };
        // 持续伤害的时长在结算时消耗（持续 N 回合 = 结算 N 次），回合末只负责清掉用完的
        const expireDot = (arr) => arr.filter(d => d.duration > 0 && d.left > 0);
        u.mods = expire(u.mods);
        u.statMods = expire(u.statMods);
        u.controls = expire(u.controls);
        u.dots = expireDot(u.dots);
        u.states = expire(u.states);
        u.restHeals = expire(u.restHeals);
        u.hotHeals = expire(u.hotHeals);
        u.shields = expire(u.shields);
        u.pierces = expire(u.pierces);
        u.rangeMods = expire(u.rangeMods);
        u.dotBoosts = expire(u.dotBoosts);
        u.activationMods = expire(u.activationMods);
        u.prepareMods = expire(u.prepareMods || []);
        u.recastMods = expire(u.recastMods || []);
        this.recalcStats(u);
      }
    }
    roundSummary(r) {
      const parts = [];
      for (const u of this.units) {
        parts.push(`${u.hero.name}${u.dead ? '（阵亡）' : ''}：${u.troops}兵/${u.wounded}伤`);
      }
      this.entry('summary', `第${r}回合结束兵力：${parts.join('；')}`, { round: r });
    }

    /* ---------------- 结束与结果 ---------------- */
    finish(winner) {
      if (this.over) return;
      this.over = true;
      this.winner = winner;
      this.startBlock('end', '战斗结束');
      if (winner === 'draw') {
        this.entry('end', `${this.maxRounds}回合结束，双方大营均存活，本场战斗平局。`, {});
      } else {
        const lose = winner === 'A' ? 'B' : 'A';
        this.entry('end', `${this.teams[winner].name}获胜！${this.teams[lose].name}大营无法再战。`, { winner });
        for (const u of this.teams[lose].heroes) {
          if (u.dead) {
            this.entry('end', `${this.unitName(u)}战斗后兵力为0，产生伤兵${u.wounded}`, { side: u.side, uid: u.uid });
          } else {
            const keep = u.troops + Math.floor(u.wounded * 0.87);
            this.entry('end', `${this.unitName(u)}因大营无法再战，溃逃${u.troops}兵力（战报保留${keep}，现存伤兵${u.wounded}）`, { side: u.side, uid: u.uid });
          }
        }
        for (const u of this.teams[winner].heroes) {
          this.entry('end', `${this.unitName(u)}战斗后兵力为${u.troops}，伤兵${u.wounded}`, { side: u.side, uid: u.uid });
        }
      }
      this.entry('end', '战斗结束', {});
    }
    result() {
      const mk = (u) => ({
        uid: u.uid, side: u.side, name: u.hero.name, uniqueName: u.hero.uniqueName,
        posName: u.posName, posIndex: u.posIndex, level: u.level,
        system: u.system, systemName: systemName(u.system),
        troopName: u.troopName, troopDef: u.troopDef ? u.troopDef.name : null,
        traitNames: u.traitNames, treasureName: u.treasure ? u.treasure.name : null, treasure: u.treasureInfo || null,
        tactics: u.tactics.map(t => ({ id: t.tactic.id, name: t.tactic.name, kind: t.tactic.kind, source: t.source, quality: t.tactic.quality,
          level: t.lvl != null ? t.lvl : tacticLevelMax(),
          probability: t.tactic.probability ? Number(t.tactic.probability.max.toFixed(4)) : null })),
        initialTroops: u.initialTroops, troops: u.troops, wounded: u.wounded, dead: u.dead,
        lost: u.initialTroops - u.troops, stats: u.statsCount, tacticStats: u.tacticStats,
        statsFinal: { attack: u.stats.attack, def: u.stats.def, ruse: u.stats.ruse, speed: u.stats.speed },
        retreatKeep: u.side === (this.winner === 'A' ? 'B' : this.winner === 'B' ? 'A' : null) && !u.dead ? u.troops + Math.floor(u.wounded * 0.87) : null
      });
      const teams = {};
      for (const side of ['A', 'B']) {
        const t = this.teams[side];
        teams[side] = {
          name: t.name, side, morale: t.morale,
          faction: t.faction, factionPct: t.factionPct,
          system: t.system, systemName: t.system ? systemName(t.system) : null, systemPct: t.systemPct,
          facilities: t.facilities.slice(), initialTroops: t.initialTroops,
          troops: t.heroes.reduce((a, u) => a + u.troops, 0),
          wounded: t.heroes.reduce((a, u) => a + u.wounded, 0),
          heroes: t.heroes.map(mk)
        };
      }
      return {
        winner: this.winner, winnerName: this.winner === 'draw' ? '平局' : (this.teams[this.winner] ? this.teams[this.winner].name : ''),
        rounds: this.round, seed: this.seed, terrain: this.terrain,
        log: this.log,
        teams,
        units: this.units.map(mk)
      };
    }
  }

  function kindName(k) { return KIND_NAMES[k] || k || ''; }
  function dtypeName(d) {
    return ({ all: '全部', phys: '攻击', strat: '策略', normal: '普通攻击', active: '主动战法', chase: '追击战法', activeChase: '主动及追击战法', command: '指挥战法', passive: '被动战法', dot: '持续伤害' })[d] || d;
  }
  function systemOf(u) { return u.system; }

  /* 系数校正会就地改 DATA 里的战法数值，改完必须丢掉按等级缓存的克隆体，否则低等级战法还是老数值 */
  function invalidateTacticLevels() {
    for (const t of (DATA.tactics || [])) if (t._byLevel) delete t._byLevel;
  }

  STZB.Battle = Battle;
  STZB.invalidateTacticLevels = invalidateTacticLevels;
  STZB.syncConfig = syncConfig;
  STZB.DEFAULT_RULES = cloneJson(DEFAULT_RULES);
  STZB.getRules = () => cloneJson(RULES);
  STZB.engine = { troopMultiplier, roundHalf, roundRate1, DMG_FORMULA, RULES, mulberry32, findHero, findTactic, findTreasure, findTroop, findTrait, systemName, POS_NAMES, POS_KEYS, STAT_NAMES, tacticAtLevel, fourthAppliedAffixes: Object.keys(FOURTH_APPLIED) };
  Object.defineProperty(STZB.engine, 'TACTIC_LV_MAX', { get() { return tacticLevelMax(); }, enumerable: true });
})(typeof window !== 'undefined' ? window : globalThis);
