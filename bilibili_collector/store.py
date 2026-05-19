"""
store.py — SQLite 数据库操作
- interests 表：weight 推荐权重（0/1/2/3），status 状态（漂浮/已入库/回收站）
- 核心逻辑：未交互=漂浮不入库，已看+1权重，喜欢+2权重，已看+喜欢+3权重，跳过=回收站
"""
import json
import sqlite3
import os
from datetime import datetime

DB_PATH = os.path.join(os.path.dirname(__file__), "bili_videos.db")

_conn_cache = None


def get_db_path():
    return DB_PATH


def get_conn():
    global _conn_cache
    if _conn_cache is None:
        conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        _conn_cache = conn
    return _conn_cache


def init_db():
    conn = get_conn()
    cur = conn.cursor()
    cur.executescript("""
        CREATE TABLE IF NOT EXISTS videos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bvid TEXT UNIQUE NOT NULL,
            title TEXT NOT NULL,
            duration_seconds INTEGER NOT NULL,
            author_name TEXT DEFAULT '',
            author_uid TEXT DEFAULT '',
            cover_url TEXT DEFAULT '',
            video_url TEXT DEFAULT '',
            tid INTEGER DEFAULT 0,
            tname TEXT DEFAULT '',
            summary TEXT DEFAULT '',
            style_tags TEXT DEFAULT '[]',
            scene_tags TEXT DEFAULT '[]',
            keywords TEXT DEFAULT '[]',
            has_subtitle INTEGER DEFAULT 0,
            source TEXT DEFAULT 'unknown',
            fetched_at TEXT DEFAULT (datetime('now', 'localtime')),
            updated_at TEXT DEFAULT (datetime('now', 'localtime'))
        );

        CREATE UNIQUE INDEX IF NOT EXISTS idx_videos_bvid ON videos(bvid);
        CREATE INDEX IF NOT EXISTS idx_videos_duration ON videos(duration_seconds);
        CREATE INDEX IF NOT EXISTS idx_videos_tname ON videos(tname);
    """)
    conn.commit()

    # ——— interests 表迁移：放宽 CHECK 约束 + weight 改为 REAL ———
    # 检查旧表结构
    cur.execute("PRAGMA table_info(interests)")
    cols = {r[1]: r for r in cur.fetchall()}
    if "action" in cols:
        # 旧的 interests 表存在，检查是否需要迁移
        cur.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='interests'")
        old_sql = (cur.fetchone() or [None])[0] or ""
        # 只有带 CHECK 约束的旧表才需迁移
        if "CHECK" in old_sql.upper() or cols.get("weight", {}).get("type", "").upper() == "INTEGER":
            cur.executescript("""
                ALTER TABLE interests RENAME TO interests_old;

                CREATE TABLE interests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bvid TEXT NOT NULL,
                    action TEXT NOT NULL,
                    weight REAL DEFAULT 0,
                    status TEXT DEFAULT '漂浮' CHECK(status IN ('漂浮','已入库','回收站')),
                    created_at TEXT DEFAULT (datetime('now', 'localtime')),
                    FOREIGN KEY (bvid) REFERENCES videos(bvid)
                );

                INSERT INTO interests (id, bvid, action, weight, status, created_at)
                    SELECT id, bvid, action, CAST(weight AS REAL), status, created_at
                    FROM interests_old;

                DROP TABLE interests_old;
            """)
    else:
        # 表不存在，直接创建
        cur.execute("""
            CREATE TABLE IF NOT EXISTS interests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bvid TEXT NOT NULL,
                action TEXT NOT NULL,
                weight REAL DEFAULT 0,
                status TEXT DEFAULT '漂浮' CHECK(status IN ('漂浮','已入库','回收站')),
                created_at TEXT DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY (bvid) REFERENCES videos(bvid)
            )
        """)

    cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_interests_bvid ON interests(bvid)
    """)
    cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_interests_status ON interests(status)
    """)
    conn.commit()


def upsert_video(bvid, data):
    """插入或更新视频记录"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO videos
            (bvid, title, duration_seconds, author_name, author_uid,
             cover_url, video_url, tid, tname, summary,
             style_tags, scene_tags, keywords, has_subtitle, source)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(bvid) DO UPDATE SET
            title=excluded.title,
            duration_seconds=excluded.duration_seconds,
            cover_url=excluded.cover_url,
            tname=excluded.tname,
            updated_at=datetime('now','localtime')
    """, (
        bvid,
        data.get("title", ""),
        data.get("duration", 0),
        data.get("author_name", ""),
        data.get("author_uid", ""),
        data.get("cover_url", ""),
        data.get("video_url", ""),
        data.get("tid", 0),
        data.get("tname", ""),
        data.get("summary", ""),
        json.dumps(data.get("style_tags", []), ensure_ascii=False),
        json.dumps(data.get("scene_tags", []), ensure_ascii=False),
        json.dumps(data.get("keywords", []), ensure_ascii=False),
        1 if data.get("has_subtitle") else 0,
        data.get("source", "unknown"),
    ))
    conn.commit()


def record_interest(bvid, action, remove=False):
    """记录兴趣标记

    核心工作流（已看过滤）：
    - 未交互视频：status=漂浮，不入库，不计算权重
    - 点击【已看】→ weight+1, status=已入库
    - 点击【喜欢】→ weight+2, status=已入库
    - 点击【已看+喜欢】→ weight+3, status=已入库
    - 点击【跳过】→ status=回收站，不加权重
    """
    conn = get_conn()
    cur = conn.cursor()

    if remove:
        # 取消标记：删除该 action 记录
        cur.execute(
            "DELETE FROM interests WHERE bvid=? AND action=?",
            (bvid, action)
        )
        conn.commit()
        # 重新计算权重和状态
        _recalc_interest(bvid)
        return

    # 先删除旧的同 action 记录（防重复）
    cur.execute(
        "DELETE FROM interests WHERE bvid=? AND action=?",
        (bvid, action)
    )

    if action == 'skipped':
        # 跳过：status=回收站，weight=0
        cur.execute(
            "INSERT INTO interests (bvid, action, weight, status) VALUES (?, ?, 0, '回收站')",
            (bvid, action)
        )
    elif action in ('watched', 'liked'):
        # 先插入标记
        cur.execute(
            "INSERT INTO interests (bvid, action) VALUES (?, ?)",
            (bvid, action)
        )
    elif action == 'archived':
        # 直接入库，不增减权重
        cur.execute(
            "INSERT INTO interests (bvid, action, weight, status) VALUES (?, ?, 0, '已入库')",
            (bvid, action)
        )

    conn.commit()
    # 重新计算权重和状态
    _recalc_interest(bvid)


def record_click(bvid):
    """记录点击跳转事件

    返回 (click_count, weight_change)
    - 首次 click：weight += 1.0，插入 action='click'
    - 后续 click：weight += 0.1，插入 action='click'
    - 不改变 status
    """
    conn = get_conn()
    cur = conn.cursor()

    # 查询已有 click 记录数
    cur.execute(
        "SELECT COUNT(*) FROM interests WHERE bvid=? AND action='click'",
        (bvid,)
    )
    existing_clicks = cur.fetchone()[0]
    click_count = existing_clicks + 1

    if existing_clicks == 0:
        # 首次 click
        weight_change = 1.0
    else:
        # 后续 click
        weight_change = 0.1

    # 插入 click 记录
    cur.execute(
        "INSERT INTO interests (bvid, action) VALUES (?, 'click')",
        (bvid,)
    )
    conn.commit()

    # 重新计算权重
    _recalc_interest(bvid)

    return click_count, weight_change


def _recalc_interest(bvid):
    """根据当前 interests 表记录，重新计算 weight 和 status

    新规则表（2026-05-15）：
    - 首次点击跳转 ▶：+= 1.0，保持当前status
    - 后续每次点击跳转 ▶：+= 0.1，保持
    - 点已看 ✅：+= 1.0 → 已入库
    - 点喜欢 ❤️：+= 2.0 → 已入库
    - 已看+喜欢：+= 3.0 → 已入库
    - 没有已看/喜欢，点了归档(archived)：→ 已入库，weight保持
    - 没有跳转也没有已看/喜欢，直接点跳过：→ 回收站
    """
    conn = get_conn()
    cur = conn.cursor()

    # 获取该视频所有 action
    cur.execute(
        "SELECT action, status FROM interests WHERE bvid=?",
        (bvid,)
    )
    rows = cur.fetchall()

    actions = [r["action"] for r in rows]
    action_set = set(actions)

    # 计算 click 权重
    click_count = sum(1 for a in actions if a == 'click')
    click_weight = 1.0 + (click_count - 1) * 0.1 if click_count > 0 else 0

    has_watched = 'watched' in action_set
    has_liked = 'liked' in action_set
    has_skipped = 'skipped' in action_set
    has_archived = 'archived' in action_set

    if has_watched and has_liked:
        new_status = '已入库'
        weight = 3.0 + click_weight
    elif has_liked:
        new_status = '已入库'
        weight = 2.0 + click_weight
    elif has_watched:
        new_status = '已入库'
        weight = 1.0 + click_weight
    elif has_archived and not has_watched and not has_liked and not has_skipped:
        # 点了归档，直接入库，weight保持（由之前的值决定，默认0）
        new_status = '已入库'
        weight = 0
    elif has_skipped and not has_watched and not has_liked:
        new_status = '回收站'
        weight = 0
    else:
        new_status = '漂浮'
        weight = 0

    # 更新所有记录的 weight 和 status
    cur.execute(
        "UPDATE interests SET weight=?, status=? WHERE bvid=?",
        (weight, new_status, bvid)
    )
    conn.commit()


def get_interest_info(bvid):
    """查询某个视频的兴趣信息（权重+状态+click记录数）"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT action, weight, status FROM interests WHERE bvid=?",
        (bvid,)
    )
    rows = cur.fetchall()
    actions = {}
    weight = 0
    status = '漂浮'
    click_count = 0
    for r in rows:
        actions[r["action"]] = True
        weight = r["weight"]
        status = r["status"]
        if r["action"] == 'click':
            click_count += 1
    return {
        "watched": "watched" in actions,
        "liked": "liked" in actions,
        "skipped": "skipped" in actions,
        "archived": "archived" in actions,
        "click_count": click_count,
        "weight": weight,
        "status": status,
    }


def get_videos(filters=None):
    """查询管区视频列表

    未提供 search 参数时：仅返回 status=漂浮 的未交互视频。
    提供 search 参数时：从所有视频中搜索（包含已入库/回收站）。
    按 B 站发布时间（bvid 中的时间戳近似）从新到旧排序。
    """
    conn = get_conn()
    cur = conn.cursor()

    where = ["v.duration_seconds > 600"]
    params = []

    has_search = filters and filters.get("search")

    # 非搜索时只展示管区（漂浮）视频；搜索时搜全部
    if not has_search:
        where.append("v.bvid NOT IN (SELECT bvid FROM interests WHERE status IN ('已入库', '回收站'))")

    if filters:
        if filters.get("tname"):
            where.append("v.tname = ?")
            params.append(filters["tname"])
        if filters.get("style_tag"):
            where.append("v.style_tags LIKE ?")
            params.append(f'%{filters["style_tag"]}%')
        if filters.get("scene_tag"):
            where.append("v.scene_tags LIKE ?")
            params.append(f'%{filters["scene_tag"]}%')
        if has_search:
            q = filters["search"]
            where.append("(v.title LIKE ? OR v.style_tags LIKE ? OR v.scene_tags LIKE ? OR v.summary LIKE ? OR v.author_name LIKE ? OR v.keywords LIKE ?)")
            params.extend([f'%{q}%'] * 6)
        if filters.get("interest") == "unwatched":
            where.append("v.bvid NOT IN (SELECT bvid FROM interests WHERE action='watched')")
        elif filters.get("interest") == "liked":
            where.append("v.bvid IN (SELECT bvid FROM interests WHERE action='liked')")

    sql = f"""
        SELECT v.*,
               COALESCE(i_w.count, 0) AS i_watched,
               COALESCE(i_l.count, 0) AS i_liked,
               COALESCE(i_s.count, 0) AS i_skipped,
               COALESCE(i_a.count, 0) AS i_archived
        FROM videos v
        LEFT JOIN (SELECT bvid, COUNT(*) AS count FROM interests WHERE action='watched' AND status='漂浮' GROUP BY bvid) i_w ON v.bvid = i_w.bvid
        LEFT JOIN (SELECT bvid, COUNT(*) AS count FROM interests WHERE action='liked'  AND status='漂浮' GROUP BY bvid) i_l ON v.bvid = i_l.bvid
        LEFT JOIN (SELECT bvid, COUNT(*) AS count FROM interests WHERE action='skipped' AND status='漂浮' GROUP BY bvid) i_s ON v.bvid = i_s.bvid
        LEFT JOIN (SELECT bvid, COUNT(*) AS count FROM interests WHERE action='archived' AND status='漂浮' GROUP BY bvid) i_a ON v.bvid = i_a.bvid
        WHERE {' AND '.join(where)}
        ORDER BY v.fetched_at DESC, v.bvid DESC
    """
    cur.execute(sql, params)
    rows = cur.fetchall()

    result = []
    for r in rows:
        d = dict(r)
        d["style_tags"] = json.loads(d.get("style_tags", "[]"))
        d["scene_tags"] = json.loads(d.get("scene_tags", "[]"))
        d["keywords"] = json.loads(d.get("keywords", "[]"))
        d["interest"] = {
            "watched": d.pop("i_watched", 0),
            "liked": d.pop("i_liked", 0),
            "skipped": d.pop("i_skipped", 0),
            "archived": d.pop("i_archived", 0),
        }
        # 获取入库信息
        info = get_interest_info(d["bvid"])
        d["weight"] = info["weight"]
        d["status"] = info["status"]
        result.append(d)
    return result


def get_tname_list():
    """获取所有不重复的分区名"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT DISTINCT tname FROM videos WHERE tname != '' ORDER BY tname")
    rows = [r["tname"] for r in cur.fetchall()]
    return rows


def get_library_videos(status_filter="已入库"):
    """获取已入库的兴趣库视频

    args:
        status_filter: "已入库" 或 "回收站"
    """
    conn = get_conn()
    cur = conn.cursor()

    cur.execute("""
        SELECT v.*,
               i.weight, i.status, i.created_at AS interest_time,
               COALESCE(ic.click_count, 0) AS click_count
        FROM videos v
        INNER JOIN (
            SELECT bvid, MAX(weight) AS weight, status, MAX(created_at) AS created_at
            FROM interests
            WHERE status=?
            GROUP BY bvid
        ) i ON v.bvid = i.bvid
        LEFT JOIN (
            SELECT bvid, COUNT(*) AS click_count
            FROM interests
            WHERE action='click'
            GROUP BY bvid
        ) ic ON v.bvid = ic.bvid
        WHERE v.duration_seconds > 600
        ORDER BY i.created_at DESC
    """, (status_filter,))

    rows = cur.fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["style_tags"] = json.loads(d.get("style_tags", "[]"))
        d["scene_tags"] = json.loads(d.get("scene_tags", "[]"))
        d["keywords"] = json.loads(d.get("keywords", "[]"))
        d["interest"] = get_interest_info(d["bvid"])
        d["weight"] = float(d.pop("weight", 0))
        d["status"] = d.pop("status", status_filter)
        d["click_count"] = d.pop("click_count", 0)
        result.append(d)
    return result


# 去重场景视频的优先级映射（分板块）
# 同一个 bvid 如果匹配多个板块，按此优先级分配：
#   板块1: 下饭 ← 下饭看
#   板块2: 知识 ← 专注学习 > 通勤听
#   板块3: 陪睡 ← 睡前看 > 背景音
# 跨板块时，优先级：下饭 > 知识 > 陪睡
SCENE_PRIORITY = [
    ("xiafan", ["下饭看"]),
    ("zhishi", ["专注学习", "通勤听"]),
    ("peishui", ["睡前看", "背景音"]),
]


def get_deduped_scene_videos(limit=20):
    """按三大板块返回去重后的场景视频
    
    每个 bvid 只会出现在一个板块中，按权重优先级分配：
    - 下饭 (xiafan) > 知识 (zhishi) > 陪睡 (peishui)
    但若一个视频匹配多个板块内的不同场景标签，板块内优先级：
    - xiafan: 下饭看
    - zhishi: 专注学习 > 通勤听
    - peishui: 睡前看 > 背景音
    
    返回: {
        "xiafan": [...],
        "zhishi": [...],
        "peishui": [...],
    }
    """
    conn = get_conn()
    cur = conn.cursor()

    where_not_in = "v.bvid NOT IN (SELECT bvid FROM interests WHERE status IN ('已入库', '回收站'))"

    # 1) 先捞所有匹配的视频（允许重复匹配），每区 limit*2 确保去重后够用
    raw = {}
    for key, tags in SCENE_PRIORITY:
        where_parts = []
        params = []
        for tag in tags:
            where_parts.append("v.scene_tags LIKE ?")
            params.append(f'%{tag}%')
        where_clause = " OR ".join(where_parts)

        sql = f"""
            SELECT v.*
            FROM videos v
            WHERE v.duration_seconds > 600
              AND {where_not_in}
              AND ({where_clause})
            ORDER BY v.fetched_at DESC, v.bvid DESC
            LIMIT ?
        """
        cur.execute(sql, params + [limit * 2])
        rows = cur.fetchall()

        videos = []
        for r in rows:
            d = dict(r)
            d["style_tags"] = json.loads(d.get("style_tags", "[]"))
            d["scene_tags"] = json.loads(d.get("scene_tags", "[]"))
            d["keywords"] = json.loads(d.get("keywords", "[]"))
            info = get_interest_info(d["bvid"])
            d["interest"] = {
                "watched": 1 if info.get("watched") else 0,
                "liked": 1 if info.get("liked") else 0,
                "skipped": 1 if info.get("skipped") else 0,
                "archived": 1 if info.get("archived") else 0,
            }
            d["weight"] = info["weight"]
            d["status"] = info["status"]
            d["click_count"] = info.get("click_count", 0)
            videos.append(d)

        raw[key] = videos

    # 2) 全局去重：按优先级分配
    assigned = set()  # 已分配 bvid
    result = {
        "xiafan": [],
        "zhishi": [],
        "peishui": [],
    }

    for key, _ in SCENE_PRIORITY:
        for v in raw[key]:
            if v["bvid"] in assigned:
                continue
            if len(result[key]) >= limit:
                break
            assigned.add(v["bvid"])
            result[key].append(v)

    return result


def get_videos_by_scene(scene_filter, limit=50):
    """按场景分类获取管区（漂浮池）视频 = 排除已入库和回收站
    
    scene_filter: 包含 scene_tags 中任意一个标签的视频
    limit: 最多返回数，默认50（首页展示有限，太多会卡死）
    返回 (videos, total_count) 元组
    注：此函数保留旧版行为（可能有重复 bvid），新代码请使用 get_deduped_scene_videos
    """
    conn = get_conn()
    cur = conn.cursor()

    # 构建 scene_tags 过滤条件
    if isinstance(scene_filter, list):
        where_parts = []
        params = []
        for tag in scene_filter:
            where_parts.append("v.scene_tags LIKE ?")
            params.append(f'%{tag}%')
        where_clause = " OR ".join(where_parts)
    else:
        where_clause = "v.scene_tags LIKE ?"
        params = [f'%{scene_filter}%']

    where_not_in = "v.bvid NOT IN (SELECT bvid FROM interests WHERE status IN ('已入库', '回收站'))"

    # 先查总数
    count_sql = f"""
        SELECT COUNT(*) FROM videos v
        WHERE v.duration_seconds > 600
          AND {where_not_in}
          AND ({where_clause})
    """
    cur.execute(count_sql, params)
    total = cur.fetchone()[0]

    # 再查受限数据
    data_sql = f"""
        SELECT v.*
        FROM videos v
        WHERE v.duration_seconds > 600
          AND {where_not_in}
          AND ({where_clause})
        ORDER BY v.fetched_at DESC, v.bvid DESC
        LIMIT ?
    """
    cur.execute(data_sql, params + [limit])
    rows = cur.fetchall()

    result = []
    for r in rows:
        d = dict(r)
        d["style_tags"] = json.loads(d.get("style_tags", "[]"))
        d["scene_tags"] = json.loads(d.get("scene_tags", "[]"))
        d["keywords"] = json.loads(d.get("keywords", "[]"))
        # 获取兴趣信息
        info = get_interest_info(d["bvid"])
        d["interest"] = {
            "watched": 1 if info.get("watched") else 0,
            "liked": 1 if info.get("liked") else 0,
            "skipped": 1 if info.get("skipped") else 0,
            "archived": 1 if info.get("archived") else 0,
        }
        d["weight"] = info["weight"]
        d["status"] = info["status"]
        d["click_count"] = info.get("click_count", 0)
        result.append(d)
    return result, total


def get_all_bvids():
    """获取所有视频 bvid 列表"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT bvid FROM videos")
    return [r["bvid"] for r in cur.fetchall()]


def remove_from_library(bvid):
    """从兴趣库移除：删除该视频所有 interests 记录，回到漂浮状态"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("DELETE FROM interests WHERE bvid=?", (bvid,))
    conn.commit()


def clear_floating_pool():
    """安全清理：仅删除 status='漂浮' 的兴趣记录"""
    import shutil, os
    # 自动备份
    db_path = conn.execute("PRAGMA database_list").fetchone()[2]
    if db_path:
        bak = db_path + ".bak"
        if not os.path.exists(bak):
            shutil.copy(db_path, bak)
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("DELETE FROM interests WHERE status='漂浮'")
    count = cur.rowcount
    conn.commit()
    return count


def get_scene_floating_counts():
    """返回三大板块当前漂浮池数量（全局去重后）
    
    与 get_deduped_scene_videos 使用完全一致的去重逻辑：
    - 每个 bvid 只会出现在一个板块中
    - 优先级：下饭 (xiafan) > 知识 (zhishi) > 陪睡 (peishui)
    
    返回: {"xiafan": int, "zhishi": int, "peishui": int}
    """
    conn = get_conn()
    cur = conn.cursor()

    where_not_in = "v.bvid NOT IN (SELECT bvid FROM interests WHERE status IN ('已入库', '回收站'))"

    # 1) 先捞所有匹配的视频（允许重复匹配），不限制数量
    raw = []
    for key, tags in SCENE_PRIORITY:
        where_parts = []
        params = []
        for tag in tags:
            where_parts.append("v.scene_tags LIKE ?")
            params.append(f'%{tag}%')
        where_clause = " OR ".join(where_parts)

        sql = f"""
            SELECT v.bvid
            FROM videos v
            WHERE v.duration_seconds > 600
              AND {where_not_in}
              AND ({where_clause})
        """
        cur.execute(sql, params)
        for r in cur.fetchall():
            raw.append((r["bvid"], key))

    # 2) 全局去重：按优先级分配，每个 bvid 只算一次
    assigned = set()
    result = {"xiafan": 0, "zhishi": 0, "peishui": 0}

    for key, _ in SCENE_PRIORITY:
        count = 0
        for bvid, _key in raw:
            if _key != key:
                continue
            if bvid in assigned:
                continue
            assigned.add(bvid)
            count += 1
        result[key] = result[key] + count

    return result


def get_stats():
    """仓库统计信息"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM videos")
    total = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM videos WHERE duration_seconds > 600")
    long_count = cur.fetchone()[0]
    cur.execute("SELECT COUNT(DISTINCT bvid) FROM interests WHERE status='已入库'")
    lib_count = cur.fetchone()[0]
    cur.execute("SELECT COUNT(DISTINCT bvid) FROM interests WHERE status='回收站'")
    trash_count = cur.fetchone()[0]
    cur.execute("SELECT COUNT(DISTINCT bvid) FROM interests WHERE status='漂浮'")
    floating_count = cur.fetchone()[0]
    return {
        "total": total,
        "long_videos": long_count,
        "library": lib_count,
        "trash": trash_count,
        "floating": floating_count,
    }
