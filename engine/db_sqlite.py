# -*- coding: utf-8 -*-
"""率土之滨对战模拟器 · SQLite 持久化层（零依赖，仅用 Python 标准库）

按 catalog/schema.json 的分层落地：
- Catalog      : catalog_hero / catalog_skill / catalog_troop / catalog_trait /
                 catalog_treasure / catalog_treasure_forge / catalog_army_group / catalog_rule
- Instance     : instance_team / instance_team_slot / instance_treasure / instance_troop_config
- Output       : output_battle_report / output_battle_stat
- Battle       : battle_match / battle_modifier / battle_attr_delta / battle_event /
                 battle_unit / battle_hero_stat / battle_skill_stat（结算流水快照）
- Meta         : db_meta（schema 版本、导入来源哈希、数据版本号）

设计原则：
1. SQLite 是运行期唯一读写源；data/*.json 与 catalog/*.json 仅作为官方原始快照与迁移入口。
2. Catalog 全量导入；Instance 仅在空表时从旧 JSON 做一次性种子迁移，
   迁移完成后写操作只走 SQLite，不会被后续目录重导覆盖。
3. 每次写库递增 db_meta.data_version，供上层 mtime 缓存失效使用。
4. 单连接 + RLock + WAL，兼顾 ThreadingHTTPServer 多线程安全与零外部依赖。
"""
import hashlib
import json
import os
import sqlite3
import threading
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
CAT_DIR = os.path.join(BASE_DIR, "catalog")
DB_FILE = os.path.join(DATA_DIR, "stzb.sqlite3")
SCHEMA_VERSION = "1.3.0"

_LOCK = threading.RLock()
_CONN = None
_SCHEMA_READY = False

_SOURCE_FILES = (
    "data/hero_extra.json", "data/skill_extra.json", "data/gear_id.json",
    "data/gear_feature_extra.json", "data/army_extra.json",
    "data/teams.json", "data/treasure_config.json", "data/troop_traits.json",
    "catalog/heroes.json", "catalog/skills.json", "catalog/troops.json",
    "catalog/traits.json", "catalog/treasures.json", "catalog/rules.json",
    "refcore/data.js",
)

_KIND_CN = {"active": "主动", "command": "指挥", "passive": "被动", "chase": "追击"}
_REFCORE_TACTICS = None


# ---------- 基础工具 ----------
def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _jload(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _dumps(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _scalar(v):
    """落库标量列前把嵌套 dict/list 转为 JSON 文本，避免 sqlite3 绑定失败。"""
    return _dumps(v) if isinstance(v, (dict, list)) else v


def _loads(text, default=None):
    try:
        return json.loads(text) if text else default
    except (TypeError, ValueError):
        return default


def _source_hash():
    h = hashlib.sha256()
    for rel in _SOURCE_FILES:
        p = os.path.join(BASE_DIR, rel.replace("/", os.sep))
        if os.path.exists(p):
            with open(p, "rb") as f:
                h.update(rel.encode("utf-8"))
                h.update(f.read())
    return h.hexdigest()[:16]


def connect():
    global _CONN, _SCHEMA_READY
    with _LOCK:
        if _CONN is None:
            os.makedirs(DATA_DIR, exist_ok=True)
            _CONN = sqlite3.connect(DB_FILE, check_same_thread=False, timeout=20.0)
            _CONN.row_factory = sqlite3.Row
            _CONN.execute("PRAGMA busy_timeout=20000")
            _CONN.execute("PRAGMA foreign_keys=ON")
            if not _SCHEMA_READY:
                _CONN.execute("PRAGMA journal_mode=WAL")
                _CONN.execute("PRAGMA synchronous=NORMAL")
                _CONN.executescript(SCHEMA_SQL)
                _CONN.commit()
                _SCHEMA_READY = True
        return _CONN


def close():
    global _CONN, _SCHEMA_READY
    with _LOCK:
        if _CONN is not None:
            _CONN.close()
            _CONN = None
            _SCHEMA_READY = False


def fetchall(sql, params=()):
    with _LOCK:
        return [dict(r) for r in connect().execute(sql, params).fetchall()]


def fetchone(sql, params=()):
    with _LOCK:
        r = connect().execute(sql, params).fetchone()
        return dict(r) if r else None


def execute(sql, params=(), bump=True):
    with _LOCK:
        def _do():
            c = connect()
            cur = c.execute(sql, params)
            c.commit()
            if bump:
                _bump_version_locked()
            return cur.lastrowid, cur.rowcount
        return _retry_locked(_do)


def executemany(sql, seq, bump=False):
    with _LOCK:
        def _do():
            c = connect()
            c.executemany(sql, seq)
            c.commit()
            if bump:
                _bump_version_locked()
            return len(seq)
        return _retry_locked(_do)


def _meta_get_locked(key, default=None):
    r = connect().execute("SELECT value FROM db_meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def _meta_set_locked(key, value):
    c = connect()
    c.execute(
        "INSERT INTO db_meta(key,value,updated_at) VALUES(?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, str(value), _now()))
    c.commit()


def _bump_version_locked():
    try:
        v = int(_meta_get_locked("data_version", "0") or 0)
    except ValueError:
        v = 0
    _meta_set_locked("data_version", v + 1)


def _retry_locked(fn, *args, **kwargs):
    """多进程并发下的 SQLite 写锁短暂竞争重试（最多 5 次，20~100ms 退避）。"""
    for attempt in range(5):
        try:
            return fn(*args, **kwargs)
        except sqlite3.OperationalError as e:
            if "locked" not in str(e).lower() or attempt == 4:
                raise
            time.sleep(0.02 * (attempt + 1))


def data_version():
    """上层缓存失效用的单调版本号；每次写库后变化。"""
    with _LOCK:
        connect()
        return _meta_get_locked("data_version", "0") or "0"


def get_meta(key, default=None):
    with _LOCK:
        connect()
        return _meta_get_locked(key, default)


# ---------- 建表 ----------
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS db_meta (
  key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog_hero (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, camp TEXT, sex TEXT,
  base_troop TEXT, troop_available TEXT, position TEXT, cost REAL, distance INTEGER,
  atk REAL, def REAL, int REAL, spd REAL, siege REAL,
  atk_grow REAL, def_grow REAL, int_grow REAL, spd_grow REAL, siege_grow REAL,
  main_skill_id INTEGER, main_skill_name TEXT, dismantle_skill_ids TEXT,
  policy_name TEXT, policy_desc TEXT, group_name TEXT, star INTEGER,
  raw_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog_skill (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, type TEXT, quality TEXT, category TEXT,
  probability TEXT, distance TEXT, target_type TEXT, in_library INTEGER NOT NULL DEFAULT 0,
  raw_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog_troop (
  name TEXT PRIMARY KEY, branch TEXT, advanced INTEGER, base_troop TEXT,
  attack_distance_mod INTEGER, exclusive_json TEXT, combos_json TEXT, combo_count INTEGER,
  raw_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog_trait (
  name TEXT PRIMARY KEY, branch TEXT, troop TEXT, kind TEXT, desc TEXT, raw_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog_treasure (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, quality TEXT, type TEXT,
  feature_group INTEGER, desc TEXT, condition TEXT, obtain TEXT, raw_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog_treasure_forge (
  group_id INTEGER NOT NULL, seq INTEGER NOT NULL, name TEXT NOT NULL,
  low REAL, high REAL, unit TEXT, has_range INTEGER, template TEXT, raw_json TEXT NOT NULL,
  PRIMARY KEY (group_id, seq)
);
CREATE TABLE IF NOT EXISTS catalog_army_group (
  army_id INTEGER PRIMARY KEY, army_name TEXT NOT NULL, hero_ids TEXT NOT NULL,
  army_effect TEXT, army_effect_data TEXT, raw_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog_rule (
  key TEXT PRIMARY KEY, raw_json TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog_effect (
  source_type TEXT NOT NULL, source_id TEXT NOT NULL, seq INTEGER NOT NULL,
  op TEXT NOT NULL, trigger TEXT NOT NULL, cond_json TEXT, target TEXT NOT NULL,
  duration INTEGER, stack TEXT, params_json TEXT NOT NULL,
  origin_text TEXT, provenance TEXT NOT NULL DEFAULT 'auto',
  PRIMARY KEY (source_type, source_id, seq)
);
CREATE TABLE IF NOT EXISTS catalog_treasure_effect (
  source_type TEXT NOT NULL, source_id TEXT NOT NULL, seq INTEGER NOT NULL,
  op TEXT NOT NULL, trigger TEXT NOT NULL, cond_json TEXT, target TEXT NOT NULL,
  duration INTEGER, stack TEXT, params_json TEXT NOT NULL,
  origin_text TEXT, provenance TEXT NOT NULL DEFAULT 'auto',
  PRIMARY KEY (source_type, source_id, seq)
);
CREATE TABLE IF NOT EXISTS catalog_trait_effect (
  source_type TEXT NOT NULL, source_id TEXT NOT NULL, seq INTEGER NOT NULL,
  op TEXT NOT NULL, trigger TEXT NOT NULL, cond_json TEXT, target TEXT NOT NULL,
  duration INTEGER, stack TEXT, params_json TEXT NOT NULL,
  origin_text TEXT, provenance TEXT NOT NULL DEFAULT 'auto',
  PRIMARY KEY (source_type, source_id, seq)
);
CREATE TABLE IF NOT EXISTS instance_team (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, note TEXT,
  command_level INTEGER DEFAULT 10, total_cost REAL DEFAULT 0, warnings_json TEXT,
  created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS instance_team_slot (
  team_id INTEGER NOT NULL, pos_idx INTEGER NOT NULL, position TEXT NOT NULL,
  hero_id INTEGER, level INTEGER, advance INTEGER, alloc_json TEXT, troop TEXT,
  troop_traits_json TEXT, skills_json TEXT, treasure_uid TEXT, troops INTEGER,
  tactic_presets_json TEXT,
  PRIMARY KEY (team_id, pos_idx),
  FOREIGN KEY (team_id) REFERENCES instance_team(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS instance_treasure (
  uid TEXT PRIMARY KEY, treasure_id INTEGER NOT NULL, forge TEXT, forge_value REAL,
  enhance_json TEXT NOT NULL, alias TEXT, created_at TEXT, updated_at TEXT,
  FOREIGN KEY (treasure_id) REFERENCES catalog_treasure(id)
);
CREATE TABLE IF NOT EXISTS instance_troop_config (
  troop_name TEXT PRIMARY KEY, traits_json TEXT NOT NULL, custom TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS output_battle_report (
  id INTEGER PRIMARY KEY AUTOINCREMENT, seed INTEGER, rule_revision TEXT,
  team_a_json TEXT, team_b_json TEXT, winner TEXT, end_round INTEGER,
  line_count INTEGER, report_json TEXT NOT NULL, created_at TEXT NOT NULL,
  match_id INTEGER
);
CREATE TABLE IF NOT EXISTS output_battle_stat (
  id INTEGER PRIMARY KEY AUTOINCREMENT, seed INTEGER, iterations INTEGER,
  rule_revision TEXT, team_a_json TEXT, team_b_json TEXT,
  win_rate_a REAL, draw_rate REAL, avg_rounds REAL, stat_json TEXT NOT NULL,
  created_at TEXT NOT NULL, sim_id INTEGER
);
CREATE TABLE IF NOT EXISTS battle_match (
  id INTEGER PRIMARY KEY AUTOINCREMENT, seed INTEGER, rule_revision TEXT, data_version INTEGER,
  skill_level INTEGER, scene_json TEXT, team_a_json TEXT, team_b_json TEXT,
  winner TEXT, end_round INTEGER, summary_json TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS battle_unit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, match_id INTEGER NOT NULL, side TEXT NOT NULL,
  pos_idx INTEGER, position TEXT, hero_id INTEGER, name TEXT, camp TEXT,
  level INTEGER, advance INTEGER, cost REAL, sex TEXT, troop TEXT, branch TEXT,
  troops REAL, distance REAL, panel_atk REAL, panel_def REAL, panel_int REAL, panel_spd REAL,
  final_atk REAL, final_def REAL, final_int REAL, final_spd REAL,
  skills_json TEXT, treasure_uid TEXT, treasure_name TEXT, treasure_json TEXT, traits_json TEXT,
  remaining_troops REAL, wounded REAL,
  FOREIGN KEY (match_id) REFERENCES battle_match(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS battle_modifier (
  id INTEGER PRIMARY KEY AUTOINCREMENT, match_id INTEGER NOT NULL, seq INTEGER NOT NULL,
  round INTEGER NOT NULL DEFAULT 0, section TEXT, source_kind TEXT, source_id TEXT,
  source_name TEXT, target_side TEXT, target_unit TEXT, mod_type TEXT,
  payload_json TEXT, text TEXT, provenance TEXT,
  FOREIGN KEY (match_id) REFERENCES battle_match(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS battle_attr_delta (
  id INTEGER PRIMARY KEY AUTOINCREMENT, match_id INTEGER NOT NULL, modifier_id INTEGER,
  unit_name TEXT, attr TEXT, base_value REAL, rate REAL, delta REAL,
  before_val REAL, after_val REAL, calc_basis TEXT,
  FOREIGN KEY (match_id) REFERENCES battle_match(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS battle_event (
  id INTEGER PRIMARY KEY AUTOINCREMENT, match_id INTEGER NOT NULL, seq INTEGER,
  round INTEGER, phase TEXT, stage TEXT, origin TEXT, side TEXT,
  src TEXT, src_side TEXT, actor TEXT, target TEXT, skill TEXT,
  damage REAL, hp_after REAL, calc_note TEXT, detail TEXT, text TEXT, cls TEXT,
  modifier_id INTEGER, payload_json TEXT,
  FOREIGN KEY (match_id) REFERENCES battle_match(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS battle_hero_stat (
  id INTEGER PRIMARY KEY AUTOINCREMENT, match_id INTEGER NOT NULL, side TEXT, unit_name TEXT,
  initial REAL, remaining REAL, loss REAL, dmg_done REAL, normal_dmg REAL, skill_dmg REAL,
  heal_done REAL, casts INTEGER, rescue REAL, wounded REAL, ctrl_rounds INTEGER, no_pr_attacks INTEGER,
  FOREIGN KEY (match_id) REFERENCES battle_match(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS battle_skill_stat (
  id INTEGER PRIMARY KEY AUTOINCREMENT, match_id INTEGER NOT NULL, side TEXT, unit_name TEXT,
  skill_name TEXT, quality TEXT, type TEXT, casts INTEGER, dmg REAL, heal REAL,
  FOREIGN KEY (match_id) REFERENCES battle_match(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_skill_lib ON catalog_skill(in_library, type, quality);
CREATE INDEX IF NOT EXISTS idx_effect_source ON catalog_effect(source_type, source_id);
CREATE INDEX IF NOT EXISTS idx_effect_op ON catalog_effect(op);
CREATE INDEX IF NOT EXISTS idx_hero_name ON catalog_hero(name);
CREATE INDEX IF NOT EXISTS idx_report_created ON output_battle_report(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_stat_created ON output_battle_stat(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_battle_modifier ON battle_modifier(match_id, seq);
CREATE INDEX IF NOT EXISTS idx_battle_delta ON battle_attr_delta(match_id, modifier_id);
CREATE INDEX IF NOT EXISTS idx_battle_event ON battle_event(match_id, seq);
CREATE INDEX IF NOT EXISTS idx_battle_unit ON battle_unit(match_id, side, pos_idx);
"""


def init_db():
    with _LOCK:
        c = connect()
        for table, col in (("output_battle_report", "match_id"), ("output_battle_stat", "sim_id")):
            cols = {r[1] for r in c.execute("PRAGMA table_info(%s)" % table)}
            if col not in cols:
                c.execute("ALTER TABLE %s ADD COLUMN %s INTEGER" % (table, col))
        t_cols = {r[1] for r in c.execute("PRAGMA table_info(instance_treasure)")}
        if "alias" not in t_cols:
            c.execute("ALTER TABLE instance_treasure ADD COLUMN alias TEXT")
        ts_cols = {r[1] for r in c.execute("PRAGMA table_info(instance_team_slot)")}
        if "tactic_presets_json" not in ts_cols:
            c.execute("ALTER TABLE instance_team_slot ADD COLUMN tactic_presets_json TEXT")
        if _meta_get_locked("schema_version") != SCHEMA_VERSION:
            _meta_set_locked("schema_version", SCHEMA_VERSION)
            c.commit()
    return DB_FILE


# ---------- 目录导入 ----------
def _refcore_tactic_meta():
    """读取引擎权威 data.js 的战法元数据，供无官网独立条目的补遗使用。"""
    global _REFCORE_TACTICS
    if _REFCORE_TACTICS is None:
        p = os.path.join(BASE_DIR, "refcore", "data.js")
        try:
            with open(p, encoding="utf-8") as f:
                txt = f.read()
            obj = json.loads(txt[txt.index("{"):].rstrip().rstrip(";"))
            _REFCORE_TACTICS = {int(x["id"]): x for x in obj.get("tactics", [])}
        except (OSError, ValueError, KeyError):
            _REFCORE_TACTICS = {}
    return _REFCORE_TACTICS


def skill_library(raw_skills, heroes):
    """战法库唯一筛选口径：S/A/B 可学/可拆战法 + 全部 5★武将关联战法。

    返回 (库内战法列表, 全量含补遗字典)。补遗仅用于 hero_extra 引用但
    skill_extra 无独立记录的 7 条战法（200837 令明负榇 + 6 条 550xxx 百家主战法），
    元数据以引擎权威 refcore/data.js 为准，缺失时才回退武将卡自带描述。
    """
    by_id = {}
    for s in raw_skills:
        try:
            by_id[int(s["id"])] = s
        except (KeyError, TypeError, ValueError):
            continue

    def from_dismantle(s):
        return any(s.get("disassembleHero%d" % i) for i in (1, 2, 3))

    picked = [s for s in by_id.values()
              if s.get("zfQuality") in ("S", "A", "B")
              and (from_dismantle(s) or s.get("skillCategory") in ("DIANJI", "DIANCANG"))]
    by_name = {}
    for s in picked:
        by_name.setdefault(s["name"], s)
    lib_ids = {int(s["id"]) for s in by_name.values()}

    ref_ids = set()
    stubs = []
    for h in [x for x in (heroes or []) if x.get("quality") == "4-SR"]:
        for key, name_key, desc_key in (("methodId", "methodName", "methodDesc"),
                                        ("methodId1", "methodName1", "methodDesc1"),
                                        ("methodId2", "methodName2", "methodDesc2")):
            val = h.get(key)
            if not val:
                continue
            try:
                sid = int(val)
            except (TypeError, ValueError):
                continue
            ref_ids.add(sid)
            if sid not in by_id and sid not in {int(x["id"]) for x in stubs}:
                desc = h.get(desc_key) or ""
                meta = _refcore_tactic_meta().get(sid)
                if meta:
                    raw_desc = meta.get("rawDesc") or desc
                    stub = {
                        "id": sid, "name": meta.get("name") or h.get(name_key) or "",
                        "zfQuality": meta.get("quality") or "S",
                        "type": _KIND_CN.get(meta.get("kind"), "主动"),
                        "isAppear": "否", "soldierType": meta.get("soldierType") or "",
                        "distance": meta.get("distance") if meta.get("distance") is not None else 5,
                        "probability": meta.get("rawProbability") or "--",
                        "targetType": meta.get("targetType") or "敌军单体",
                        "desc(level1)": raw_desc if meta.get("preset") else desc,
                        "desc": raw_desc,
                        "effect": meta.get("effectTags") or "",
                        "studyDesc": "无", "notice": "无",
                        "skillCategory": "HERO_METHOD", "season": 0,
                    }
                    if meta.get("isBaijia") or meta.get("ownerHeroId"):
                        stub["isBaijia"] = 1
                        stub["ownerHeroId"] = meta.get("ownerHeroId")
                        stub["allowedSlots"] = [1, 2]
                        stub["dataQuality"] = (meta.get("preset") or {}).get("dataQuality") or "preset"
                        stub["preset"] = meta.get("preset")
                    stubs.append(stub)
                else:
                    stubs.append({
                        "id": sid, "name": h.get(name_key) or "", "zfQuality": "S",
                        "type": "主动", "isAppear": "否", "soldierType": "",
                        "distance": 5, "probability": "--", "targetType": "敌军单体",
                        "desc(level1)": desc, "desc": desc, "studyDesc": "无",
                        "notice": "无", "skillCategory": "HERO_METHOD", "season": 0,
                    })
    for st in stubs:
        by_id[int(st["id"])] = st

    # 追加 5★ 关联战法中不与既有库同名的条目（不破坏既有 153 条的筛选顺序与名称）
    for sid in sorted(ref_ids):
        if sid in lib_ids:
            continue
        s = by_id.get(sid)
        if s is None or s.get("name") in by_name:
            continue
        by_name[s["name"]] = s
        lib_ids.add(sid)
    return list(by_name.values()), by_id


def _library_skill_ids(raw_skills, heroes=None):
    """与 engine.Store 完全一致的战法库筛选口径。"""
    if heroes is None:
        heroes = [r[0] for r in catalog_heroes()]
    lib, _ = skill_library(raw_skills, heroes)
    return {int(s["id"]) for s in lib}


def import_catalog(force=False):
    """导入只读官方目录；默认按来源哈希跳过重复导入。"""
    init_db()
    src_hash = _source_hash()
    with _LOCK:
        if not force and get_meta("catalog_hash") == src_hash:
            return {"imported": False, "reason": "hash-unchanged"}
        c = connect()
        heroes = _jload(os.path.join(DATA_DIR, "hero_extra.json"), []) or []
        # 目录全量重导时临时关闭外键检查：实例表引用 catalog_treasure，
        # 目录本身由官方源重建且主键稳定，用户实例不受影响。
        c.execute("PRAGMA foreign_keys=OFF")
        try:
            return _import_catalog_locked(c, heroes, src_hash)
        finally:
            c.execute("PRAGMA foreign_keys=ON")


def _import_catalog_locked(c, heroes, src_hash):
        # 武将（全星级：4-SR=5★、3-R=4★、2-UC=3★）
        star_of = lambda q: {"4-SR": 5, "3-R": 4, "2-UC": 3}.get(q, 5)
        c.execute("DELETE FROM catalog_hero")
        c.executemany(
            "INSERT INTO catalog_hero VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(int(h["id"]), h.get("name") or "", h.get("country"), h.get("sex"),
              (h.get("type") or "").strip(), h.get("type_availible"), h.get("positionAdvise"),
              float(h.get("cost") or 0), int(h.get("distance") or 0),
              float(h.get("attack") or 0), float(h.get("def") or 0), float(h.get("ruse") or 0),
              float(h.get("speed") or 0), float(h.get("siege") or 0),
              float(h.get("attGrow") or 0), float(h.get("defGrow") or 0),
              float(h.get("ruseGrow") or 0), float(h.get("speedGrow") or 0),
              float(h.get("siegeGrow") or 0),
              int(h.get("methodId") or 0) or None, h.get("methodName"),
              _dumps([h.get("methodId1"), h.get("methodId2")]),
              h.get("policyName"), h.get("policyDesc"), h.get("groupName"),
              star_of(h.get("quality")),
              _dumps(h)) for h in heroes])

        # 战法（全量 raw + in_library 标记）；官网存在重复 ID，按 engine.Store 口径保留最后一条
        raw_all = _jload(os.path.join(DATA_DIR, "skill_extra.json"), []) or []
        lib_skills, all_skills = skill_library(raw_all, heroes)
        lib_ids = {int(s["id"]) for s in lib_skills}
        c.execute("DELETE FROM catalog_skill")
        c.executemany(
            "INSERT INTO catalog_skill VALUES(?,?,?,?,?,?,?,?,?,?)",
            [(int(s["id"]), s.get("name") or "", s.get("type"), s.get("zfQuality"),
              s.get("skillCategory"), (s.get("probability") or "").strip(),
              s.get("distance"), s.get("targetType"), 1 if int(s["id"]) in lib_ids else 0,
              _dumps(s)) for s in all_skills.values()])

        # 兵种
        troops = _jload(os.path.join(CAT_DIR, "troops.json"), []) or []
        c.execute("DELETE FROM catalog_troop")
        c.executemany(
            "INSERT INTO catalog_troop VALUES(?,?,?,?,?,?,?,?,?)",
            [(x["name"], x.get("branch"), 1 if x.get("advanced") else 0,
              x.get("baseTroop"), int(x.get("attackDistanceMod") or 0),
              _dumps(x.get("exclusive") or []), _dumps(x.get("combos") or []),
              int(x.get("comboCount") or 0), _dumps(x)) for x in troops])

        # 通用 / 专属特性
        traits = _jload(os.path.join(CAT_DIR, "traits.json"), {}) or {}
        c.execute("DELETE FROM catalog_trait")
        trows = []
        for br, items in (traits.get("common") or {}).items():
            for x in items:
                trows.append((x["name"], br, None, "common", x.get("desc", ""), _dumps(x)))
        for troop, x in (traits.get("exclusive") or {}).items():
            nm = x.get("name") or troop
            trows.append((nm, None, troop, "exclusive", x.get("desc", ""), _dumps(x)))
        c.executemany("INSERT OR REPLACE INTO catalog_trait VALUES(?,?,?,?,?,?)", trows)

        # 稀世宝物 + 锻造词条池
        treasures = [t for t in (_jload(os.path.join(DATA_DIR, "gear_id.json"), []) or [])
                     if t.get("quality") == "稀世"]
        c.execute("DELETE FROM catalog_treasure")
        c.executemany(
            "INSERT INTO catalog_treasure VALUES(?,?,?,?,?,?,?,?,?)",
            [(int(t["id"]), t.get("name") or "", t.get("quality"), t.get("type"),
              int(t.get("featureGroup") or 0), t.get("desc"), t.get("condition"),
              t.get("obtain"), _dumps(t)) for t in treasures])

        forges = _jload(os.path.join(DATA_DIR, "gear_feature_extra.json"), []) or []
        c.execute("DELETE FROM catalog_treasure_forge")
        frows = []
        for g in forges:
            for seq, x in enumerate(g.get("featureInfo") or [], 1):
                frows.append((int(g["groupId"]), seq, x.get("effectName") or "",
                              _dumps(x)))
        # 波动区间用 engine.parse_forge_range 的逻辑在导入时解析一次，避免循环依赖此处做轻量解析
        import re
        _tok = re.compile(r"#([^#]+)#")
        def _range(raw):
            d = (raw or "").replace("\\", "/")
            ms = list(_tok.finditer(d))
            best = None
            for m in ms:
                pair = re.search(r"([\d.]+)\s*%\s*[-~]\s*([\d.]+)\s*%", m.group(1))
                if pair:
                    best = (float(pair.group(1)), float(pair.group(2)), "%", m)
                    break
            if best is None:
                for m in ms:
                    pair = re.search(r"([\d.]+)\s*[-~]\s*([\d.]+)", m.group(1))
                    if pair:
                        best = (float(pair.group(1)), float(pair.group(2)), "", m)
                        break
            if best is None and ms:
                pair = re.search(r"([\d.]+)\s*(%?)", ms[0].group(1))
                if pair:
                    best = (float(pair.group(1)), float(pair.group(1)), pair.group(2), ms[0])
            if best is None:
                return 0.0, 0.0, "", 0, d
            lo, hi, unit, m = best
            return lo, hi, unit, 1 if hi > lo else 0, d[:m.start()] + "{v}" + unit + d[m.end():]

        fparams = []
        for gid, seq, name, rawj in frows:
            x = _loads(rawj, {})
            lo, hi, unit, has_rng, tpl = _range(x.get("effectDesc") or "")
            fparams.append((gid, seq, name, lo, hi, unit, has_rng, tpl, rawj))
        c.executemany("INSERT INTO catalog_treasure_forge VALUES(?,?,?,?,?,?,?,?,?)", fparams)

        # 称号组合（官网 army_extra）
        armies = _jload(os.path.join(DATA_DIR, "army_extra.json"), []) or []
        c.execute("DELETE FROM catalog_army_group")
        c.executemany(
            "INSERT INTO catalog_army_group VALUES(?,?,?,?,?,?)",
            [(int(x["armyId"]), x.get("armyName") or "", str(x.get("heroId") or ""),
              x.get("armyEffect"), x.get("armyEffectData"), _dumps(x)) for x in armies])

        # 规则唯一出处
        rules = _jload(os.path.join(CAT_DIR, "rules.json"), {}) or {}
        c.execute("DELETE FROM catalog_rule")
        c.execute("INSERT INTO catalog_rule VALUES(?,?,?)", ("RuleDef:current", _dumps(rules), _now()))

        _meta_set_locked("catalog_hash", src_hash)
        _meta_set_locked("catalog_imported_at", _now())
        c.commit()
        _bump_version_locked()
        return {"imported": True, "heroes": len(heroes), "skills": len(all_skills),
            "librarySkills": len(lib_ids), "treasures": len(treasures),
            "armyGroups": len(armies), "hash": src_hash}


def _normalize_treasure_conf(d):
    if not isinstance(d, dict):
        return {"items": []}
    if isinstance(d.get("items"), list):
        out = []
        for x in d["items"]:
            if isinstance(x, dict) and x.get("id"):
                y = dict(x)
                y["uid"] = str(y.get("uid") or ("%s-1" % y["id"]))
                y["id"] = int(y["id"])
                out.append(y)
        return {"items": out}
    out = []
    for k, v in d.items():
        try:
            tid = int(k)
        except (TypeError, ValueError):
            continue
        if not isinstance(v, dict):
            v = {"forge": str(v)}
        y = dict(v)
        y["id"] = tid
        y["uid"] = str(y.get("uid") or ("%d-1" % tid))
        out.append(y)
    return {"items": out}


def import_instances(force=False):
    """仅在业务表为空（或 force）时，从旧 JSON 做一次性种子迁移。"""
    init_db()
    with _LOCK:
        c = connect()
        seeded = {}
        if force or not fetchone("SELECT 1 FROM instance_team LIMIT 1"):
            teams = _jload(os.path.join(DATA_DIR, "teams.json"), []) or []
            c.execute("DELETE FROM instance_team")
            for t in teams:
                tid = int(t.get("id") or 0) or None
                cur = c.execute(
                    "INSERT INTO instance_team(id,name,note,command_level,total_cost,warnings_json,created_at,updated_at)"
                    " VALUES(?,?,?,?,?,?,?,?)",
                    (tid, t.get("name") or "未命名阵容", t.get("note") or "",
                     int(t.get("commandLevel") or 10), float(t.get("totalCost") or 0),
                     _dumps(t.get("warnings") or []), t.get("createdAt") or _now(),
                     t.get("updatedAt") or _now()))
                real_id = tid if tid else cur.lastrowid
                for idx, s in enumerate(t.get("slots") or []):
                    c.execute(
                        "INSERT INTO instance_team_slot(team_id,pos_idx,position,hero_id,level,advance,"
                        "alloc_json,troop,troop_traits_json,skills_json,treasure_uid,troops,tactic_presets_json)"
                        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (real_id, idx, s.get("position") or ("前锋", "中军", "大营")[idx],
                         int(s["heroId"]) if s.get("heroId") else None,
                         int(s.get("level") or 50), int(s.get("advance") or 0),
                         _dumps(s.get("alloc") or {}), s.get("troop") or "",
                         _dumps(s.get("troopTraits") or []), _dumps(s.get("skills") or []),
                         s.get("treasureId") or None, int(s.get("troops") or 10000),
                         _dumps(s.get("tacticPresets") or {})))
            seeded["teams"] = len(teams)

        if force or not fetchone("SELECT 1 FROM instance_treasure LIMIT 1"):
            conf = _normalize_treasure_conf(_jload(os.path.join(DATA_DIR, "treasure_config.json"), {}))
            c.execute("DELETE FROM instance_treasure")
            now = _now()
            for x in conf["items"]:
                c.execute("INSERT INTO instance_treasure(uid,treasure_id,forge,forge_value,enhance_json,alias,created_at,updated_at)"
                          " VALUES(?,?,?,?,?,?,?,?)",
                          (str(x["uid"]), int(x["id"]), x.get("forge") or None,
                           x.get("forgeValue"), _dumps(x.get("enhance") or [0, 0]),
                           x.get("alias") or None, now, now))
            seeded["treasureInstances"] = len(conf["items"])

        if force or not fetchone("SELECT 1 FROM instance_troop_config LIMIT 1"):
            tc = _jload(os.path.join(DATA_DIR, "troop_traits.json"), {}) or {}
            c.execute("DELETE FROM instance_troop_config")
            now = _now()
            for name, v in tc.items():
                c.execute("INSERT INTO instance_troop_config VALUES(?,?,?,?)",
                          (name, _dumps((v or {}).get("traits") or []),
                           (v or {}).get("custom") or "", now))
            seeded["troopConfigs"] = len(tc)

        c.commit()
        if seeded:
            _bump_version_locked()
    return seeded


def _effect_tuple(r, from_db=False):
    return (r["source_type"], str(r["source_id"]), int(r["seq"]), r["op"],
            r["trigger"],
            r["cond_json"] if from_db else _dumps(r.get("cond") or {}),
            r["target"], r["duration"], r["stack"],
            r["params_json"] if from_db else _dumps(r.get("params") or {}),
            r.get("origin_text"), r.get("provenance") or "auto")


def import_effects(force=False):
    """从库内战法与特性生成结构化效果候选行，并叠加人工校准行。

    人工校准源为 data/effect_manual.json（provenance='manual'），重导时优先保留；
    校准文件变化会触发本表幂等重导，战斗引擎行为保持不变。
    """
    init_db()
    src_hash = _source_hash()
    manual_path = os.path.join(DATA_DIR, "effect_manual.json")
    mh = hashlib.sha256()
    if os.path.exists(manual_path):
        with open(manual_path, "rb") as f:
            mh.update(f.read())
    st_path = os.path.join(DATA_DIR, "effect_single_track.json")
    sh = hashlib.sha256()
    if os.path.exists(st_path):
        with open(st_path, "rb") as f:
            sh.update(f.read())
    effect_hash = src_hash + ":" + mh.hexdigest()[:16] + ":" + sh.hexdigest()[:16]
    with _LOCK:
        if not force and get_meta("effect_hash") == effect_hash and fetchone("SELECT 1 FROM catalog_effect LIMIT 1"):
            return {"imported": False, "reason": "hash-unchanged"}
        # 单轨清单权威来源：SQLite catalog_rule（catalog/rules.json 唯一出处），
        # 派生文件 effect_single_track.json 仅用于审计展示与哈希指纹。
        if get_meta("catalog_hash") != src_hash:
            import_catalog()
        st_cfg = (catalog_rules() or {}).get("effectSingleTrack") or {}
        st_ids = {str(x) for x in (st_cfg.get("sourceIds") or [])}
        if not st_ids and os.path.exists(st_path):
            with open(st_path, encoding="utf-8") as f:
                st_ids = {str(x) for x in (json.load(f).get("singleTrackSourceIds") or [])}
        import effects
        manual_db = {(r["source_type"], str(r["source_id"]), int(r["seq"])): _effect_tuple(r, True)
                     for r in fetchall("SELECT * FROM catalog_effect WHERE provenance IN ('manual','rule')")}
        manual = dict(manual_db)
        manual_file = effects.load_manual_rows(manual_path)
        for r in manual_file:
            manual[(r["source_type"], str(r["source_id"]), int(r["seq"]))] = _effect_tuple(r)
        auto_cfg = (catalog_rules() or {}).get("effectAutoCoverage") or {}
        full_auto = auto_cfg.get("policy") == "fullCatalogCompatibleAuto"
        rows = effects.generate_all_effect_rows(
            [(raw, row) for raw, row in catalog_skills(in_library_only=not full_auto)],
            {}, compatible_all=full_auto)
        # 单轨不变量：凡已有人工校准/规则原生行的战法（含 48 个单轨清单与
        # T4_native_only），一律屏蔽自动编译行，杜绝双轨重复结算
        native_ids = {sid for (stype, sid, seq) in manual if stype == "SkillDef"}
        blocked_ids = st_ids | native_ids
        if blocked_ids:
            rows = [r for r in rows if str(r["source_id"]) not in blocked_ids]
        keys = set()
        out = []
        for r in rows:
            k = (r["source_type"], str(r["source_id"]), int(r["seq"]))
            keys.add(k)
            if k in manual:
                out.append(manual[k])
                continue
            out.append(_effect_tuple(r))
        for k, t in manual.items():
            if k not in keys:
                out.append(t)
        # 原引擎阈值校准已随旧对战引擎移除；此处保留字段兼容，不再追加校准派生字段
        cal_map = {}
        for i, t in enumerate(out):
            if t[11] != "manual":
                continue
            ck = "%s:%s" % (t[1], t[2])
            cal = cal_map.get(ck)
            if not cal or cal.get("anchorOnly"):
                continue
            p = _loads(t[9], {}) or {}
            # 人工行显式声明 scaleStatus="none" 表示不走该阈值公式（如愈战愈勇固定+10%）
            if p.get("scaleStatus") == "none":
                continue
            p["scaleStatus"] = "calibrated"
            p["scaleAttr"] = cal.get("attr") or p.get("scaleAttr")
            if cal.get("scaleTarget"):
                p["scaleTarget"] = cal["scaleTarget"]
            if cal.get("initialValue") is not None:
                p["scaleInitialValue"] = float(cal["initialValue"])
            p["scaleBaseAttr"] = float(cal.get("baseAttr", 100))
            p["scaleGrowth"] = float(cal.get("growthPerPoint", 0.0))
            p["scaleUnit"] = cal.get("unit", "percentPoint")
            if cal.get("roundTo"):
                p["scaleRoundTo"] = float(cal["roundTo"])
            p["scaleKey"] = ck
            out[i] = tuple(t[:9]) + (_dumps(p),) + tuple(t[10:])
        c = connect()
        c.execute("DELETE FROM catalog_effect")
        c.executemany("INSERT INTO catalog_effect VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", out)
        _meta_set_locked("effect_hash", effect_hash)
        _meta_set_locked("singleTrackSourceIds", _dumps(sorted(st_ids, key=lambda x: int(x))))
        _meta_set_locked("singleTrackVersion", str(st_cfg.get("version", 1)))
        _meta_set_locked("effectAutoCoveragePolicy", auto_cfg.get("policy") or "libraryOnly")
        _meta_set_locked("effectAutoCoverageSummary", _dumps(auto_cfg.get("summary") or {}))
        c.commit()
        _bump_version_locked()
        return {"imported": True, "rows": len(out), "manualPreserved": len(manual),
                "manualFromFile": len(manual_file), "singleTrackSkills": len(st_ids),
                "hash": effect_hash}


def effect_rows(source_type=None, source_id=None):
    sql = "SELECT * FROM catalog_effect"
    cond, args = [], []
    if source_type:
        cond.append("source_type=?"); args.append(source_type)
    if source_id:
        cond.append("source_id=?"); args.append(str(source_id))
    if cond:
        sql += " WHERE " + " AND ".join(cond)
    sql += " ORDER BY source_type, source_id, seq"
    out = []
    for r in fetchall(sql, tuple(args)):
        d = dict(r)
        d["cond"] = _loads(d.get("cond_json"), {}) or {}
        d["params"] = _loads(d.get("params_json"), {}) or {}
        out.append(d)
    return out


def import_treasure_effects(force=False):
    """从宝物目录生成 EffectSpec 行写入 catalog_treasure_effect（沿用战法标准，幂等）。"""
    init_db()
    import treasure_effects
    mh = hashlib.sha256()
    for p in (os.path.join(DATA_DIR, "gear_id.json"),
              os.path.join(DATA_DIR, "gear_feature_extra.json"),
              os.path.join(CAT_DIR, "rules.json"),
              os.path.join(BASE_DIR, "treasure_effects.py")):
        if os.path.exists(p):
            with open(p, "rb") as f:
                mh.update(f.read())
    h = _source_hash() + ":" + mh.hexdigest()[:16]
    with _LOCK:
        if not force and get_meta("treasure_effect_hash") == h and fetchone(
                "SELECT 1 FROM catalog_treasure_effect LIMIT 1"):
            return {"imported": False, "reason": "hash-unchanged"}
        rows = treasure_effects.generate_all_rows(
            fetchall("SELECT * FROM catalog_treasure ORDER BY id"),
            fetchall("SELECT * FROM catalog_treasure_forge ORDER BY group_id, seq"))
        out = [_effect_tuple(r) for r in rows]
        c = connect()
        c.execute("DELETE FROM catalog_treasure_effect")
        c.executemany("INSERT INTO catalog_treasure_effect VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", out)
        _meta_set_locked("treasure_effect_hash", h)
        c.commit()
        _bump_version_locked()
        return {"imported": True, "rows": len(out)}


def treasure_effect_rows(source_type=None, source_id=None):
    sql = "SELECT * FROM catalog_treasure_effect"
    cond, args = [], []
    if source_type:
        cond.append("source_type=?"); args.append(source_type)
    if source_id:
        cond.append("source_id=?"); args.append(str(source_id))
    if cond:
        sql += " WHERE " + " AND ".join(cond)
    sql += " ORDER BY source_type, source_id, seq"
    out = []
    for r in fetchall(sql, tuple(args)):
        d = dict(r)
        d["cond"] = _loads(d.get("cond_json"), {}) or {}
        d["params"] = _loads(d.get("params_json"), {}) or {}
        out.append(d)
    return out


def import_trait_effects(force=False):
    """从兵种特性 EffectSpec 定义写入 catalog_trait_effect（沿用战法标准，幂等）。"""
    init_db()
    import trait_effects
    mh = hashlib.sha256()
    p = os.path.join(BASE_DIR, "trait_effects.py")
    if os.path.exists(p):
        with open(p, "rb") as f:
            mh.update(f.read())
    h = _source_hash() + ":" + mh.hexdigest()[:16]
    with _LOCK:
        if not force and get_meta("trait_effect_hash") == h and fetchone(
                "SELECT 1 FROM catalog_trait_effect LIMIT 1"):
            return {"imported": False, "reason": "hash-unchanged"}
        rows = trait_effects.generate_all_rows()
        out = [_effect_tuple(r) for r in rows]
        c = connect()
        c.execute("DELETE FROM catalog_trait_effect")
        c.executemany("INSERT INTO catalog_trait_effect VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", out)
        _meta_set_locked("trait_effect_hash", h)
        c.commit()
        _bump_version_locked()
        return {"imported": True, "rows": len(out), "hash": h}


def trait_effect_rows(source_type=None, source_id=None):
    sql = "SELECT * FROM catalog_trait_effect"
    cond, args = [], []
    if source_type:
        cond.append("source_type=?"); args.append(source_type)
    if source_id:
        cond.append("source_id=?"); args.append(str(source_id))
    if cond:
        sql += " WHERE " + " AND ".join(cond)
    sql += " ORDER BY source_type, source_id, seq"
    out = []
    for r in fetchall(sql, tuple(args)):
        d = dict(r)
        d["cond"] = _loads(d.get("cond_json"), {}) or {}
        d["params"] = _loads(d.get("params_json"), {}) or {}
        out.append(d)
    return out


def bootstrap(force=False, force_instances=False):
    """一次性完成建表 + 目录导入 + 种子业务数据迁移。

    结构化效果表需在 engine/battle 加载完成后由 import_effects() 单独初始化，
    以避免 engine 启动时触发循环导入。
    """
    c = import_catalog(force=force)
    i = import_instances(force=force_instances)
    t = import_trait_effects(force=force)
    te = import_treasure_effects(force=force)
    return {"catalog": c, "instances": i, "traitEffects": t, "treasureEffects": te}


# ---------- Catalog 只读查询 ----------
def catalog_heroes():
    return [(_loads(r["raw_json"]), r) for r in fetchall("SELECT * FROM catalog_hero ORDER BY id")]


def placeholder_hero_ids():
    """占位武将过滤（已停用）。

    旧引擎按 catalog_effect 是否存在行为行判断 550xxx 主战法是否为占位；
    战斗核心切换为参考引擎后，6 名百家武将及其 550xxx 主战法在 data.js 中
    均有完整数值与行为，不再属于占位，故统一返回空集。
    """
    return set()


def catalog_skills(in_library_only=False):
    sql = "SELECT * FROM catalog_skill"
    if in_library_only:
        sql += " WHERE in_library=1"
    return [(_loads(r["raw_json"]), r) for r in fetchall(sql + " ORDER BY rowid")]


def catalog_treasures():
    return [_loads(r["raw_json"]) for r in fetchall("SELECT * FROM catalog_treasure ORDER BY id")]


def catalog_rules():
    r = fetchone("SELECT raw_json FROM catalog_rule WHERE key='RuleDef:current'")
    return _loads(r["raw_json"], {}) if r else {}


def catalog_army_groups():
    return [_loads(r["raw_json"]) for r in fetchall("SELECT * FROM catalog_army_group ORDER BY army_id")]


def catalog_forge_groups():
    out = {}
    for r in fetchall("SELECT * FROM catalog_treasure_forge ORDER BY group_id, seq"):
        g = out.setdefault(int(r["group_id"]), [])
        x = _loads(r["raw_json"], {})
        out[int(r["group_id"])] = g
        g.append({"name": r["name"], "low": r["low"], "high": r["high"],
                  "unit": r["unit"] or "", "hasRange": bool(r["has_range"]),
                  "template": r["template"] or "", "desc": x.get("effectDesc") or "",
                  "raw": x.get("effectDesc") or ""})
    return out


def catalog_troops():
    return [_loads(r["raw_json"]) for r in fetchall("SELECT * FROM catalog_troop ORDER BY name")]


def catalog_traits():
    out = {"common": {}, "exclusive": {}}
    for r in fetchall("SELECT * FROM catalog_trait ORDER BY name"):
        x = _loads(r["raw_json"], {})
        if r["kind"] == "common":
            out["common"].setdefault(r["branch"], []).append(x)
        else:
            out["exclusive"][r["troop"]] = x
    return out


# ---------- Instance：阵容 ----------
def _slot_from_row(r):
    return {
        "position": r["position"],
        "heroId": r["hero_id"],
        "level": r["level"],
        "advance": r["advance"],
        "alloc": _loads(r["alloc_json"], {}) or {},
        "troop": r["troop"] or "",
        "troopTraits": _loads(r["troop_traits_json"], []) or [],
        "skills": _loads(r["skills_json"], []) or [],
        "treasureId": r["treasure_uid"] or None,
        "troops": r["troops"] or 10000,
        "tacticPresets": _loads((r["tactic_presets_json"] if "tactic_presets_json" in r.keys() else None), {}) or {},
    }


def list_teams():
    rows = fetchall("SELECT * FROM instance_team ORDER BY id")
    if not rows:
        return []
    slots = fetchall("SELECT * FROM instance_team_slot ORDER BY team_id, pos_idx")
    smap = {}
    for s in slots:
        smap.setdefault(s["team_id"], []).append(_slot_from_row(s))
    out = []
    for r in rows:
        tid = int(r["id"])
        out.append({
            "id": tid, "name": r["name"], "note": r["note"] or "",
            "commandLevel": r["command_level"], "totalCost": float(r["total_cost"] or 0),
            "warnings": _loads(r["warnings_json"], []) or [],
            "slots": smap.get(tid, []),
            "createdAt": r["created_at"], "updatedAt": r["updated_at"],
        })
    return out


def create_team(item):
    now = _now()
    with _LOCK:
        c = connect()
        cur = c.execute(
            "INSERT INTO instance_team(name,note,command_level,total_cost,warnings_json,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (item.get("name") or "未命名阵容", item.get("note") or "",
             int(item.get("commandLevel") or 10), float(item.get("totalCost") or 0),
             _dumps(item.get("warnings") or []), now, now))
        tid = cur.lastrowid
        for idx, s in enumerate(item.get("slots") or []):
            c.execute("INSERT INTO instance_team_slot(team_id,pos_idx,position,hero_id,level,advance,"
                      "alloc_json,troop,troop_traits_json,skills_json,treasure_uid,troops,tactic_presets_json)"
                      " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (tid, idx, s.get("position") or ("前锋", "中军", "大营")[idx],
                       int(s["heroId"]) if s.get("heroId") else None,
                       int(s.get("level") or 50), int(s.get("advance") or 0),
                       _dumps(s.get("alloc") or {}), s.get("troop") or "",
                       _dumps(s.get("troopTraits") or []), _dumps(s.get("skills") or []),
                       s.get("treasureId") or None, int(s.get("troops") or 10000),
                       _dumps(s.get("tacticPresets") or {})))
        c.commit()
        _bump_version_locked()
    return tid


def update_team(tid, item):
    now = _now()
    with _LOCK:
        c = connect()
        cur = c.execute(
            "UPDATE instance_team SET name=?,note=?,command_level=?,total_cost=?,warnings_json=?,updated_at=?"
            " WHERE id=?",
            (item.get("name") or "未命名阵容", item.get("note") or "",
             int(item.get("commandLevel") or 10), float(item.get("totalCost") or 0),
             _dumps(item.get("warnings") or []), now, int(tid)))
        if cur.rowcount <= 0:
            return False
        c.execute("DELETE FROM instance_team_slot WHERE team_id=?", (int(tid),))
        for idx, s in enumerate(item.get("slots") or []):
            c.execute("INSERT INTO instance_team_slot(team_id,pos_idx,position,hero_id,level,advance,"
                      "alloc_json,troop,troop_traits_json,skills_json,treasure_uid,troops,tactic_presets_json)"
                      " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (int(tid), idx, s.get("position") or ("前锋", "中军", "大营")[idx],
                       int(s["heroId"]) if s.get("heroId") else None,
                       int(s.get("level") or 50), int(s.get("advance") or 0),
                       _dumps(s.get("alloc") or {}), s.get("troop") or "",
                       _dumps(s.get("troopTraits") or []), _dumps(s.get("skills") or []),
                       s.get("treasureId") or None, int(s.get("troops") or 10000),
                       _dumps(s.get("tacticPresets") or {})))
        c.commit()
        _bump_version_locked()
    return True


def delete_team(tid):
    _, n = execute("DELETE FROM instance_team WHERE id=?", (int(tid),))
    return n > 0


# ---------- Instance：宝物实例 / 兵种配置 ----------
def treasure_instances():
    return [{"uid": r["uid"], "id": int(r["treasure_id"]), "forge": r["forge"] or "",
             "forgeValue": r["forge_value"], "enhance": _loads(r["enhance_json"], [0, 0]) or [0, 0],
             "alias": r["alias"] or ""}
            for r in fetchall("SELECT * FROM instance_treasure ORDER BY rowid")]


def upsert_treasure_inst(inst):
    uid = str(inst["uid"])
    now = _now()
    execute(
        "INSERT INTO instance_treasure(uid,treasure_id,forge,forge_value,enhance_json,alias,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(uid) DO UPDATE SET "
        "treasure_id=excluded.treasure_id, forge=excluded.forge, forge_value=excluded.forge_value, "
        "enhance_json=excluded.enhance_json, "
        "alias=COALESCE(NULLIF(excluded.alias,''),instance_treasure.alias), updated_at=excluded.updated_at",
        (uid, int(inst["id"]), inst.get("forge") or None, inst.get("forgeValue"),
         _dumps(inst.get("enhance") or [0, 0]), inst.get("alias") or None, now, now))
    return uid


def rename_treasure_inst(uid, name):
    name = str(name or "").strip()[:60]
    _, n = execute("UPDATE instance_treasure SET alias=?, updated_at=? WHERE uid=?",
                   (name or None, _now(), str(uid)))
    return n > 0


def delete_treasure_inst(uid):
    _, n = execute("DELETE FROM instance_treasure WHERE uid=?", (str(uid),))
    return n > 0


def replace_treasure_instances(items):
    with _LOCK:
        c = connect()
        c.execute("DELETE FROM instance_treasure")
        now = _now()
        for x in items:
            c.execute("INSERT INTO instance_treasure VALUES(?,?,?,?,?,?,?,?)",
                      (str(x["uid"]), int(x["id"]), x.get("forge") or None,
                       x.get("forgeValue"), _dumps(x.get("enhance") or [0, 0]),
                       x.get("alias") or None, now, now))
        c.commit()
        _bump_version_locked()


def troop_configs():
    return {r["troop_name"]: {"traits": _loads(r["traits_json"], []) or [],
                              "custom": r["custom"] or ""}
            for r in fetchall("SELECT * FROM instance_troop_config ORDER BY troop_name")}


def set_troop_config(name, traits, custom):
    execute("INSERT INTO instance_troop_config VALUES(?,?,?,?) "
            "ON CONFLICT(troop_name) DO UPDATE SET traits_json=excluded.traits_json,"
            "custom=excluded.custom, updated_at=excluded.updated_at",
            (name, _dumps(traits or []), custom or "", _now()))


def replace_troop_configs(items):
    with _LOCK:
        c = connect()
        c.execute("DELETE FROM instance_troop_config")
        now = _now()
        for name, v in (items or {}).items():
            c.execute("INSERT INTO instance_troop_config VALUES(?,?,?,?)",
                      (name, _dumps((v or {}).get("traits") or []),
                       (v or {}).get("custom") or "", now))
        c.commit()
        _bump_version_locked()


# ---------- Output：战报与统计 ----------
def save_report(seed, rule_revision, team_a, team_b, report, match_id=None):
    j = _dumps(report)
    return execute(
        "INSERT INTO output_battle_report(seed,rule_revision,team_a_json,team_b_json,winner,end_round,"
        "line_count,report_json,created_at,match_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (seed, rule_revision, _dumps(team_a), _dumps(team_b), report.get("winner"),
         int(report.get("endRound") or 0), len(report.get("events") or []), j, _now(), match_id),
        bump=False)[0]


def list_reports(limit=20):
    rows = fetchall("SELECT id,seed,rule_revision,winner,end_round,line_count,created_at "
                    "FROM output_battle_report ORDER BY id DESC LIMIT ?", (int(limit),))
    return [{"id": r["id"], "seed": r["seed"], "ruleRevision": r["rule_revision"],
             "winner": r["winner"], "endRound": r["end_round"],
             "lineCount": r["line_count"], "createdAt": r["created_at"]} for r in rows]


def get_report(rid):
    r = fetchone("SELECT * FROM output_battle_report WHERE id=?", (int(rid),))
    if not r:
        return None
    return {"id": r["id"], "seed": r["seed"], "ruleRevision": r["rule_revision"],
            "createdAt": r["created_at"], "report": _loads(r["report_json"], {})}


def save_stat(seed, iterations, rule_revision, team_a, team_b, stat):
    return execute(
        "INSERT INTO output_battle_stat(seed,iterations,rule_revision,team_a_json,team_b_json,"
        "win_rate_a,draw_rate,avg_rounds,stat_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (seed, int(iterations), rule_revision, _dumps(team_a), _dumps(team_b),
         stat.get("winRateA"), stat.get("drawRate"), stat.get("avgRounds"),
         _dumps(stat), _now()), bump=False)[0]


def list_stats(limit=20):
    rows = fetchall("SELECT id,seed,iterations,rule_revision,win_rate_a,draw_rate,avg_rounds,created_at "
                    "FROM output_battle_stat ORDER BY id DESC LIMIT ?", (int(limit),))
    return [{"id": r["id"], "seed": r["seed"], "iterations": r["iterations"],
             "ruleRevision": r["rule_revision"], "winRateA": r["win_rate_a"],
             "drawRate": r["draw_rate"], "avgRounds": r["avg_rounds"],
             "createdAt": r["created_at"]} for r in rows]


# ---------- 结构化对战过程 ----------
def save_battle_record(rec):
    """落库一场战斗的不可变快照、准备回合结算流水、状态与统计；返回 match_id。"""
    def _sid(v):
        if isinstance(v, (dict, list)):
            return _dumps(v)
        return "" if v is None else str(v)
    m = rec.get("match") or {}
    with _LOCK:
        c = connect()
        cur = c.execute(
            "INSERT INTO battle_match(seed,rule_revision,data_version,skill_level,scene_json,"
            "team_a_json,team_b_json,winner,end_round,summary_json,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (m.get("seed"), m.get("ruleRevision"), m.get("dataVersion"), m.get("skillLevel"),
             _dumps(m.get("scene") or {}), _dumps(m.get("teamA") or []),
             _dumps(m.get("teamB") or []), m.get("winner"), int(m.get("endRound") or 0),
             _dumps(m.get("summary") or {}), _now()))
        mid = cur.lastrowid
        for x in rec.get("units") or []:
            p = x.get("panel") or {}
            f = x.get("final") or {}
            c.execute(
                "INSERT INTO battle_unit(match_id,side,pos_idx,position,hero_id,name,camp,"
                "level,advance,cost,sex,troop,branch,troops,distance,"
                "panel_atk,panel_def,panel_int,panel_spd,final_atk,final_def,final_int,final_spd,"
                "skills_json,treasure_uid,treasure_name,treasure_json,traits_json,"
                "remaining_troops,wounded) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, x.get("side"), x.get("posIdx"), x.get("position"), x.get("heroId"),
                 x.get("name"), x.get("camp"), x.get("level"), x.get("advance"), x.get("cost"),
                 x.get("sex"), x.get("troop"), x.get("branch"), x.get("troops"), x.get("distance"),
                 p.get("atk"), p.get("def"), p.get("int"), p.get("spd"),
                 f.get("atk"), f.get("def"), f.get("int"), f.get("spd"),
                 _dumps(x.get("skills") or []), x.get("treasureUid"), x.get("treasureName"),
                 _dumps(x.get("treasure") or {}), _dumps(x.get("traits") or []),
                 x.get("remainingTroops"), x.get("wounded")))
        mod_ids = {}
        for x in rec.get("modifiers") or []:
            cur2 = c.execute(
                "INSERT INTO battle_modifier(match_id,seq,round,section,source_kind,source_id,"
                "source_name,target_side,target_unit,mod_type,payload_json,text,provenance)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, int(x.get("seq") or 0), int(x.get("round") or 0), x.get("section"),
                 x.get("sourceKind"), _sid(x.get("sourceId")), x.get("sourceName"),
                 x.get("targetSide"), x.get("targetUnit"), x.get("modType"),
                 _dumps(x.get("payload") or {}), x.get("text") or "", x.get("provenance")))
            mod_ids[int(x.get("seq") or 0)] = cur2.lastrowid
            for d in x.get("deltas") or []:
                c.execute(
                    "INSERT INTO battle_attr_delta(match_id,modifier_id,unit_name,attr,"
                    "base_value,rate,delta,before_val,after_val,calc_basis)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (mid, cur2.lastrowid, d.get("unitName"), d.get("attr"),
                     d.get("baseValue"), d.get("rate"), d.get("delta"),
                     d.get("before"), d.get("after"), d.get("calcBasis")))
        for i, x in enumerate(rec.get("events") or [], 1):
            c.execute(
                "INSERT INTO battle_event(match_id,seq,round,phase,stage,origin,side,src,"
                "src_side,actor,target,skill,damage,hp_after,calc_note,detail,text,cls,"
                "modifier_id,payload_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, i, x.get("round"), x.get("phase"), x.get("stage"), x.get("origin"),
                 x.get("side"), x.get("src"), x.get("srcSide"), x.get("actor"),
                 x.get("target"), x.get("skill"), x.get("damage"), x.get("hpAfter"),
                 x.get("calcNote"), _scalar(x.get("detail")), x.get("text"), x.get("cls"),
                 mod_ids.get(x.get("modifierSeq")), _dumps(x.get("payload") or {})))
        for x in rec.get("heroStats") or []:
            c.execute(
                "INSERT INTO battle_hero_stat(match_id,side,unit_name,initial,remaining,loss,"
                "dmg_done,normal_dmg,skill_dmg,heal_done,casts,rescue,wounded,ctrl_rounds,"
                "no_pr_attacks) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, x.get("side"), x.get("unitName"), x.get("initial"), x.get("remaining"),
                 x.get("loss"), x.get("dmgDone"), x.get("normalDmg"), x.get("skillDmg"),
                 x.get("healDone"), x.get("casts"), x.get("rescue"), x.get("wounded"),
                 x.get("ctrlRounds"), x.get("noPrAttacks")))
        for x in rec.get("skillStats") or []:
            c.execute(
                "INSERT INTO battle_skill_stat(match_id,side,unit_name,skill_name,quality,"
                "type,casts,dmg,heal) VALUES(?,?,?,?,?,?,?,?,?)",
                (mid, x.get("side"), x.get("unitName"), x.get("skillName"), x.get("quality"),
                 x.get("type"), x.get("casts"), x.get("dmg"), x.get("heal")))
        c.commit()
    return mid


def get_battle_record(mid):
    """按 match_id 读取一场战斗的全部结构化实体。"""
    mid = int(mid)
    g = lambda sql: [dict(r) for r in fetchall(sql, (mid,))]
    m = fetchone("SELECT * FROM battle_match WHERE id=?", (mid,))
    if not m:
        return None
    result = {"match": dict(m)}
    for key, table in (("units", "battle_unit"),
                       ("modifiers", "battle_modifier"), ("deltas", "battle_attr_delta"),
                       ("events", "battle_event"), ("heroStats", "battle_hero_stat"),
                       ("skillStats", "battle_skill_stat")):
        result[key] = g("SELECT * FROM %s WHERE match_id=? ORDER BY id" % table)
    return result


# ---------- 统计与导出 ----------
TABLES = ("catalog_hero", "catalog_skill", "catalog_troop", "catalog_trait",
          "catalog_treasure", "catalog_treasure_forge", "catalog_army_group", "catalog_rule",
          "catalog_effect", "catalog_treasure_effect", "catalog_trait_effect",
          "instance_team", "instance_team_slot", "instance_treasure", "instance_troop_config",
          "battle_match", "battle_unit", "battle_modifier", "battle_attr_delta",
          "battle_event", "battle_hero_stat", "battle_skill_stat",
          "output_battle_report", "output_battle_stat", "db_meta")


def stats():
    init_db()
    counts = {}
    for t in TABLES:
        counts[t] = fetchone("SELECT COUNT(*) AS n FROM %s" % t)["n"]
    return {
        "file": DB_FILE,
        "sizeBytes": os.path.getsize(DB_FILE) if os.path.exists(DB_FILE) else 0,
        "schemaVersion": get_meta("schema_version", SCHEMA_VERSION),
        "dataVersion": data_version(),
        "catalogHash": get_meta("catalog_hash"),
        "catalogImportedAt": get_meta("catalog_imported_at"),
        "counts": counts,
    }


def export_json():
    """导出用户实例与战报（不含官方只读目录）为可备份 JSON。"""
    return {
        "schemaVersion": SCHEMA_VERSION,
        "exportedAt": _now(),
        "teams": list_teams(),
        "treasureInstances": treasure_instances(),
        "troopConfigs": troop_configs(),
        "reports": list_reports(50),
        "stats": list_stats(50),
    }


if __name__ == "__main__":
    import sys
    if "--reimport" in sys.argv:
        print("bootstrap", bootstrap(force="--all" in sys.argv, force_instances="--instances" in sys.argv))
        print("effects", import_effects(force=True))
    else:
        bootstrap()
    if "--effects" in sys.argv:
        print("effects", import_effects(force=True))
    else:
        import_effects()
    print(json.dumps(stats(), ensure_ascii=False, indent=2))
