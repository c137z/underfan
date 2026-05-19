"""
build_dna.py — 从兴趣数据库中提取用户兴趣 DNA

高分视频筛选逻辑：
- interests 表：status='已入库' 且 action 不为 'skipped' 或 'click'
- 即保留 watched, liked, archived 等真正操作过的视频
"""
import json
import sys
import os
from collections import Counter
from datetime import datetime

# 停用词：清洗高频无意义/泛化标签
STOP_WORDS = {
    "原创", "打卡", "日常", "记录", "分享", "生活",
    "vlog", "vlog日常", "日常vlog",
    "我的日常", "生活记录", "生活分享",
    "短视频", "自媒体", "随手拍", "碎片记录",
}

# 添加项目根目录到路径
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from store import get_conn


def get_high_score_bvids():
    """获取高分视频 bvid 列表"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT DISTINCT i.bvid
        FROM interests i
        WHERE i.status='已入库'
          AND i.action NOT IN ('skipped', 'click')
    """)
    return [r['bvid'] for r in cur.fetchall()]


def get_videos_data(bvids):
    """批量获取视频详情数据"""
    conn = get_conn()
    cur = conn.cursor()
    placeholders = ','.join(['?'] * len(bvids))
    cur.execute(f"""
        SELECT bvid, title, author_name, style_tags, keywords, duration_seconds
        FROM videos
        WHERE bvid IN ({placeholders})
    """, bvids)
    return cur.fetchall()


def build_dna():
    print("[build_dna] 开始构建兴趣 DNA...")

    # 1. 获取高分视频 bvid
    high_score_bvids = get_high_score_bvids()
    total_high_score = len(high_score_bvids)
    print(f"[build_dna] 高分视频数量: {total_high_score}")

    if total_high_score < 5:
        print(f"[build_dna] ⚠️ 高分视频样本不足 ({total_high_score} < 5)，跳过更新 DNA 并报警")
        print("[build_dna] ⚠️ 需要至少5个已入库视频才能生成有效的兴趣DNA")
        return

    # 2. 获取视频数据
    rows = get_videos_data(high_score_bvids)

    # 3. 统计 style_tags 频率
    style_counter = Counter()
    keyword_counter = Counter()
    author_counter = Counter()
    total_duration = 0

    for r in rows:
        style_tags = json.loads(r['style_tags'])
        keywords = json.loads(r['keywords'])
        author_name = r['author_name']
        duration = r['duration_seconds']

        # 风格标签停用词过滤
        filtered_styles = [s for s in style_tags if s.lower() not in STOP_WORDS]
        style_counter.update(filtered_styles)
        # 关键词停用词过滤
        filtered_kws = [k for k in keywords if k.lower() not in STOP_WORDS]
        keyword_counter.update(filtered_kws)
        author_counter[author_name] += 1
        total_duration += duration

    # 4. 生成排序结果
    top_styles = [{"tag": tag, "score": count} for tag, count in style_counter.most_common(10)]
    top_keywords = [{"word": word, "score": count} for word, count in keyword_counter.most_common(30)]

    # 5. 信任 UP 主（出现 ≥ 2 次）
    trusted_authors = [
        {"name": name, "count": count}
        for name, count in author_counter.most_common()
        if count >= 2 and name  # 过滤空名字
    ]

    # 6. 平均时长
    avg_duration_minutes = round(total_duration / len(rows) / 60, 1) if rows else 0

    # 7. 构建 DNA
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    dna = {
        "generated_at": now,
        "version": 1,
        "stats": {
            "total_videos": len(rows),
            "total_high_score": total_high_score,
        },
        "top_styles": top_styles,
        "top_keywords": top_keywords,
        "trusted_authors": trusted_authors,
        "avg_duration_minutes": avg_duration_minutes,
        "style_blacklist": [],
        "keyword_blacklist": [],
    }

    # 8. 输出到文件
    dna_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dna.json")
    with open(dna_path, "w", encoding="utf-8") as f:
        json.dump(dna, f, ensure_ascii=False, indent=2)

    print(f"[build_dna] ++ DNA 已生成: {dna_path}")
    print(f"[build_dna]   类别: {len(top_styles)}, 关键词: {len(top_keywords)}, 信任UP主: {len(trusted_authors)}")
    print(f"[build_dna]   平均时长: {avg_duration_minutes} 分钟")
    return dna


if __name__ == "__main__":
    build_dna()
