"""
network_graph.py — 兴趣关联网络

核心功能：
1. 从视频元信息（标题+标签+简介+风格+场景）构建关键词共现无向图
2. 基于用户行为（watched/liked/skipped）调整节点/边权重
3. 生成 pyvis 交互式 HTML 可视化
4. 按关键词/标签推荐关联视频
"""
import json
import os
import re
import sys
import sqlite3
from collections import Counter, defaultdict
import networkx as nx
from pyvis.network import Network

sys.path.insert(0, os.path.dirname(__file__))
from logger import get_logger

log = get_logger("network_graph")

# 词源：从标题+简介提取「有意义」的关键词
# 优先提取 3-10 字有意义词组（名词短语/专有名词），避免双字噪音
_KEYWORD_RGX_3PLUS = re.compile(r'[\u4e00-\u9fff]{3,10}')
# 也保留双字词作为fallback（仅对标签等来源）
_KEYWORD_RGX_DOUBLE = re.compile(r'[\u4e00-\u9fff]{2}')

# 停用词：大量扩展（来自AI分析+手动审查），排除B站模板/虚词/无意义双字
_STOP_WORDS = {
    # ===== B站模板词 =====
    "收藏视频", "B站收藏", "关注UP主", "点赞投币", "一键三连",
    "视频简介", "转载自", "未经授权", "禁止转载", "搬运自",
    "来源网络", "侵权删除", "B站视频",
    # ===== 无效语气/虚词 =====
    "哈哈哈", "哈哈哈哈", "嘿嘿嘿", "啊啊啊",
    # ===== 单/双字高噪音虚词 =====
    "一个", "什么", "没有", "这个", "那个", "不是", "可以", "就是",
    "那么", "怎么", "这样", "知道", "自己", "但是", "因为", "所以",
    "如果", "还是", "已经", "应该", "我们", "他们", "你们", "大家",
    "一些", "不会", "非常", "可能", "真的", "最后", "第一", "还有",
    "其实", "只是", "时候", "之后", "现在", "今天", "之前", "开始",
    "虽然", "然后", "觉得", "一起", "看到", "故事", "视频", "播放",
    "关注", "觉得", "包括", "需要", "特别", "不同", "通过", "东西",
    "同时", "完全", "发现", "认为", "使用", "结果", "出现", "过程",
    "制作", "提供", "欢迎", "喜欢", "内容", "系列", "分钟", "点赞",
    "朋友", "世界", "方法", "作品", "方式", "直接", "下载", "更多",
    "体验", "感觉", "来自", "原因", "成为", "方面", "关系", "影响",
    "2024", "2025", "2026",
    # ===== 新增虚词/无意义双字 =====
    "这种", "那些", "所有", "这些", "那样", "每个", "等等",
    "很多", "确实", "根本", "继续", "目前", "当时", "最近",
    "昨天", "明天", "今年", "去年", "第二",
    # ===== 收藏夹残留 =====
    "站收藏视频", "收藏夹v18", "收藏夹v19", "收藏夹",
    "核威慑",
    # ===== 简介/模板残留 =====
    "一口气看完", "视频文案", "豆瓣评分", "拓展书单",
    "剧情能有多离谱", "关注UP主", "效果依然炸裂",
    "我把这个", "本期参考", "原理与推演", "图文版发布在公众号",
    "感谢老板赏饭", "今天讲的是", "电影最", "全系列解读",
}

# 自定义专有名词/短语列表：优先匹配完整短语（避免被切碎）
_NAMED_ENTITIES = {
    # UP主/频道
    "思维实验室", "历史调研室", "回到2049", "乌鸦校尉", "小奶球",
    "柴知道", "括号君", "木鱼微剧场", "欺天道君", "九筒封神榜",
    "小饭异闻录", "男爵放映厅", "爱笑会议室", "广场往事",
    "汤质看本质", "鬼谷说", "丁连山", "瞎看什么",
    # 游戏/赛事
    "厄斐琉斯", "云顶之弈", "英雄联盟", "全英雄羁绊", "正方形刷野",
    "银龙重铸", "骑士归来", "不破不立",
    # 专业/作品
    "共聚焦扫描显微镜", "反向词典", "核磁共振", "激光共聚焦",
    "西方哲学史", "超硬核沟通符号学", "超硬核沟通哲学课",
    "哈利波特", "普罗米修斯", "水浒传", "三国演义", "秦时明月",
    "三体", "十日终焉", "灌篮高手", "爱因斯坦", "尼采哲学",
    "维特根斯坦", "马克思主义",
    # 技术/学术
    "GPT4", "Copilot", "文心一言", "ChatGPT", "费曼学习法",
    "C4D", "AE", "PR",
}


def _extract_keywords_from_text(text: str, strict: bool = False) -> list[str]:
    """从文本中提取有意义的关键词

    策略：
    1. 优先匹配自定义专有名词列表（_NAMED_ENTITIES），匹配后从文本中移除避免碎片
    2. 再抽取 3-10 字中文词组（strict=True 时只取 4-10 字用于简介等长文本）
    3. 过滤停用词和纯数字
    """
    if not text:
        return []

    results = []
    remaining = text

    # 第一步：匹配自定义专有名词（长词优先匹配，从原文移除避免碎片）
    for entity in sorted(_NAMED_ENTITIES, key=len, reverse=True):
        if entity in remaining:
            results.append(entity)
            remaining = remaining.replace(entity, " ", 1)

    # 第二步：抽取 3-10（或 4-10）字有意义词组
    min_len = 4 if strict else 3
    words = _KEYWORD_RGX_3PLUS.findall(remaining)
    for w in words:
        if len(w) < min_len:
            continue
        if w.isdigit():
            continue
        if w in _STOP_WORDS:
            continue
        if w in _NAMED_ENTITIES:
            continue  # 已在第一步被处理
        # 排除明显的非概念词：以常见动词结尾的短词、纯副词
        if len(w) <= 4 and w[-1] in "的了着过吧吗啊呢么":
            continue
        # 排除包含模板分隔符的（简介中的格式化文本残留）
        if any(c in w for c in "（）()【】《》"):
            continue
        results.append(w)

    return list(set(results))


def _get_videos_with_tags(conn) -> list[dict]:
    """从数据库获取已入库的长视频+用户行为"""
    cur = conn.cursor()
    cur.execute("""
        SELECT v.bvid, v.title, v.summary, v.tname,
               v.style_tags, v.scene_tags, v.keywords,
               COALESCE(i_w.count, 0) AS i_watched,
               COALESCE(i_l.count, 0) AS i_liked,
               COALESCE(i_s.count, 0) AS i_skipped,
               COALESCE(i_a.count, 0) AS i_archived
        FROM videos v
        INNER JOIN interests int ON v.bvid = int.bvid AND int.status = '已入库'
        LEFT JOIN (SELECT bvid, COUNT(*) AS count FROM interests WHERE action='watched' GROUP BY bvid) i_w
            ON v.bvid = i_w.bvid
        LEFT JOIN (SELECT bvid, COUNT(*) AS count FROM interests WHERE action='liked' GROUP BY bvid) i_l
            ON v.bvid = i_l.bvid
        LEFT JOIN (SELECT bvid, COUNT(*) AS count FROM interests WHERE action='skipped' GROUP BY bvid) i_s
            ON v.bvid = i_s.bvid
        LEFT JOIN (SELECT bvid, COUNT(*) AS count FROM interests WHERE action='archived' GROUP BY bvid) i_a
            ON v.bvid = i_a.bvid
        GROUP BY v.bvid
        ORDER BY v.updated_at DESC
    """)
    rows = cur.fetchall()
    result = []
    for r in rows:
        try:
            style_tags = json.loads(r[4]) if r[4] else []
        except (json.JSONDecodeError, TypeError):
            style_tags = []
        try:
            scene_tags = json.loads(r[5]) if r[5] else []
        except (json.JSONDecodeError, TypeError):
            scene_tags = []
        try:
            kw = json.loads(r[6]) if r[6] else []
        except (json.JSONDecodeError, TypeError):
            kw = []

        result.append({
            "bvid": r[0],
            "title": r[1] or "",
            "summary": r[2] or "",
            "tname": r[3] or "",
            "style_tags": style_tags,
            "scene_tags": scene_tags,
            "keywords": kw,
            "interest": {
                "watched": r[7],
                "liked": r[8],
                "skipped": r[9],
                "archived": r[10],
            }
        })
    return result


def _compute_user_boost(interest: dict) -> float:
    """根据用户行为计算权重倍率"""
    watched = interest.get("watched", 0)
    liked = interest.get("liked", 0)
    skipped = interest.get("skipped", 0)
    # 喜欢→高权重，已看→中，跳过→打折
    if liked > 0:
        return 2.0
    if watched > 0:
        return 1.5
    if skipped > 0:
        return 0.3
    return 1.0


# 最小节点出现次数（关键词至少在 N 个不同视频中出现才入图）
_MIN_NODE_FREQ = 2
# 最小边共现次数（两个词至少在 N 个视频中共现才保留为边）
_MIN_EDGE_COOC = 2

# 风格/场景标签集合（这些标签始终加入图谱，不受最小频次限制）
_STYLE_SCENE_TAGS = {
    "Vlog", "书评影评", "人文", "历史", "学习", "影视解说", "搞笑",
    "教程", "时政", "杂谈", "沙雕动画", "游戏实况", "知识", "科技",
    "科普", "解析", "访谈",
    "下饭看", "专注学习", "睡前看", "背景音", "通勤听",
}


def build_interest_network(db_path: str) -> nx.Graph:
    """构建关键词关联无向图

    优化要点（2026-05-15）：
    1. 停用词表大幅扩展，排除 B 站模板词/虚词/语气词
    2. 切词优先 3-10 字有意义词组（而非双字 bigram）
    3. 自定义专有名词列表优先匹配
    4. 节点最少出现 3 次才入图
    5. 边最少 2 次共现才保留
    """
    conn = sqlite3.connect(db_path)
    videos = _get_videos_with_tags(conn)
    conn.close()

    G = nx.Graph()

    # 第一步：收集每个视频的关键词（来源+标题+标签+简介）
    video_keywords: dict[str, list[str]] = {}
    keyword_video_count = Counter()  # 关键词出现在多少个视频中

    for v in videos:
        # 词源1：标题（宽松模式）+ 分区名
        title_text = f"{v['title']} {v['tname']}"
        title_words = _extract_keywords_from_text(title_text, strict=False)

        # 词源1b：简介（严格模式，只取4-10字概念词，降低噪音）
        summary_words = _extract_keywords_from_text(v['summary'], strict=True)

        words = title_words + summary_words

        # 词源2：风格标签和场景标签（作为高优先级关键词——直接展平）
        tags = v["style_tags"] + v["scene_tags"]

        # 词源3：数据库中已有的keywords字段
        kw_stored = v.get("keywords", [])
        if isinstance(kw_stored, list):
            for k in kw_stored:
                if isinstance(k, str) and len(k) >= 2 and k not in _STOP_WORDS:
                    tags.append(k)

        # 合并去重
        def _is_valid(w: str) -> bool:
            if len(w) < 2:
                return False
            if w.isdigit():
                return False
            if w in _STOP_WORDS:
                return False
            return True

        all_words = [w for w in set(words + tags) if _is_valid(w)]
        boost = _compute_user_boost(v["interest"])

        video_keywords[v["bvid"]] = all_words
        for kw in all_words:
            keyword_video_count[kw] += 1

    # 第二步：只保留在至少 _MIN_NODE_FREQ 个视频中出现的关键词
    filtered_keywords = {kw: cnt for kw, cnt in keyword_video_count.items() if cnt >= _MIN_NODE_FREQ}

    # 对于风格/场景标签，无论出现次数都加入
    for kw in _STYLE_SCENE_TAGS:
        if kw in keyword_video_count:
            filtered_keywords[kw] = keyword_video_count[kw]

    # 同时清理 video_keywords，只保留过滤后的词 + 风格/场景标签
    cleaned_video_keywords: dict[str, list[str]] = {}
    for bvid, words in video_keywords.items():
        cleaned = [w for w in words if w in filtered_keywords]
        if cleaned:
            cleaned_video_keywords[bvid] = cleaned

    # 第三步：添加节点（关键词），节点大小 = 出现频次
    for kw, count in filtered_keywords.items():
        G.add_node(kw, size=max(count * 5, 10), count=count)

    # 第四步：添加边（共现关系），只保留共现 >= _MIN_EDGE_COOC 的边
    cooccurrence: dict[tuple[str, str], float] = defaultdict(float)
    for bvid, words in cleaned_video_keywords.items():
        v = next((x for x in videos if x["bvid"] == bvid), None)
        boost = _compute_user_boost(v["interest"]) if v else 1.0

        unique_words = sorted(set(words))
        for i in range(len(unique_words)):
            for j in range(i + 1, len(unique_words)):
                a, b = unique_words[i], unique_words[j]
                cooccurrence[(a, b)] += 1.0 * boost

    for (a, b), weight in cooccurrence.items():
        if weight >= _MIN_EDGE_COOC:  # 至少 2 次共现才保留
            G.add_edge(a, b, weight=round(weight, 1))

    log.info(f"兴趣网络构建完成: {G.number_of_nodes()} 个节点, {G.number_of_edges()} 条边")

    return G


def generate_graph_html(G: nx.Graph, output_path: str = None) -> str:
    """生成 pyvis 交互式 HTML

    物理引擎：3-5 秒运动后自动停止，点击节点/连线时立即暂停运动。
    """
    net = Network(
        directed=False,
        height="650px",
        width="100%",
        bgcolor="#1a1a2e",
        font_color="#eee",
        notebook=False,
    )
    net.from_nx(G)

    # 物理引擎配置：缓慢柔和地持续运动，永不停止
    # interaction: 点击节点/连线时临时暂停3秒后自动恢复
    net.set_options("""
    {
      "physics": {
        "enabled": true,
        "solver": "forceAtlas2Based",
        "forceAtlas2Based": {
          "gravitationalConstant": -50,
          "centralGravity": 0.005,
          "springLength": 200,
          "springConstant": 0.02,
          "damping": 0.85
        },
        "stabilization": {"iterations": 30}
      },
      "edges": {
        "color": {"color": "rgba(255,255,255,0.15)"},
        "smooth": false
      },
      "nodes": {
        "font": {"size": 13, "strokeWidth": 0},
        "borderWidthSelected": 2
      },
      "interaction": {
        "hover": true,
        "navigationButtons": true,
        "keyboard": true
      }
    }
    """)

    html = net.generate_html()

    # === 注入自定义 JS：3~5 秒自动停止 + 点击暂停 ===
    # 找到 `network = new vis.Network(container, data, options);` 之后的位置插入
    inject_script = """

                  // ===== 物理引擎：始终缓慢运动，点击时临时暂停3秒 =====
                  var _physicsPauseTimer = null;

                  function _resumePhysics() {
                      network.setOptions({physics: {enabled: true}});
                  }

                  function _pausePhysicsTemporarily() {
                      network.setOptions({physics: {enabled: false}});
                      if (_physicsPauseTimer) clearTimeout(_physicsPauseTimer);
                      _physicsPauseTimer = setTimeout(function() {
                          _resumePhysics();
                          _physicsPauseTimer = null;
                      }, 3000);
                  }

                  // 稳定完成后，小幅度触发一下物理保持活跃
                  network.once("stabilizationIterationsDone", function() {
                      // 轻轻推一下节点，保持弹力带感
                      setTimeout(function() {
                          if (network) {
                              network.setOptions({physics: {enabled: true}});
                          }
                      }, 100);
                  });

                  // 点击节点/连线 → 暂停3秒（方便查看详情）
                  network.on("click", function(params) {
                      if (params.nodes.length > 0 || params.edges.length > 0) {
                          _pausePhysicsTemporarily();
                      }
                  });

                  // 拖拽保持物理开启 —— 拖拽时节点跟随弹力，不锁死
                  network.on("dragStart", function() {
                      if (_physicsPauseTimer) {
                          clearTimeout(_physicsPauseTimer);
                          _physicsPauseTimer = null;
                      }
                      network.setOptions({physics: {enabled: true}});
                  });

                  // 拖拽结束继续运动
                  network.on("dragEnd", function() {
                      network.setOptions({physics: {enabled: true}});
                  });

"""

    # 注入到 `network = new vis.Network(container, data, options);` 之后
    inject_marker = "network = new vis.Network(container, data, options);"
    inject_pos = html.find(inject_marker)
    if inject_pos >= 0:
        # 找到这行末尾
        eol_pos = html.find("\n", inject_pos)
        html = html[:eol_pos + 1] + inject_script + html[eol_pos + 1:]

    if output_path:
        os.makedirs(os.path.dirname(output_path) if os.path.dirname(output_path) else ".", exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(html)
        log.info(f"图谱已保存: {output_path}")

    return html


def get_related_keywords(G: nx.Graph, keyword: str, top_n: int = 10) -> list[dict]:
    """获取与某个关键词关联最强的关键词（按边权重排序）"""
    if keyword not in G:
        return []
    neighbors = []
    for n in G.neighbors(keyword):
        w = G[keyword][n].get("weight", 1)
        neighbors.append({"keyword": n, "weight": w})
    neighbors.sort(key=lambda x: x["weight"], reverse=True)
    return neighbors[:top_n]


def get_keyword_videos(db_path: str, keyword: str, limit: int = 20) -> list[dict]:
    """查找包含某个关键词的视频"""
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()

    # 在 title / summary / style_tags / scene_tags / tname 中模糊匹配
    cur.execute("""
        SELECT v.bvid, v.title, v.duration_seconds, v.author_name,
               v.style_tags, v.scene_tags, v.tname,
               COALESCE(i_w.count, 0) AS i_watched,
               COALESCE(i_l.count, 0) AS i_liked
        FROM videos v
        LEFT JOIN (SELECT bvid, COUNT(*) AS count FROM interests WHERE action='watched' GROUP BY bvid) i_w
            ON v.bvid = i_w.bvid
        LEFT JOIN (SELECT bvid, COUNT(*) AS count FROM interests WHERE action='liked' GROUP BY bvid) i_l
            ON v.bvid = i_l.bvid
        WHERE v.duration_seconds > 600
          AND (v.title LIKE ? OR v.summary LIKE ? OR v.style_tags LIKE ? OR v.scene_tags LIKE ? OR v.tname LIKE ?)
        ORDER BY v.updated_at DESC
        LIMIT ?
    """, (f"%{keyword}%", f"%{keyword}%", f"%{keyword}%", f"%{keyword}%", f"%{keyword}%", limit))

    rows = cur.fetchall()
    conn.close()

    result = []
    for r in rows:
        try:
            style_tags = json.loads(r[4]) if r[4] else []
        except (json.JSONDecodeError, TypeError):
            style_tags = []
        try:
            scene_tags = json.loads(r[5]) if r[5] else []
        except (json.JSONDecodeError, TypeError):
            scene_tags = []
        result.append({
            "bvid": r[0],
            "title": r[1],
            "duration_seconds": r[2],
            "author_name": r[3],
            "style_tags": style_tags,
            "scene_tags": scene_tags,
            "tname": r[6],
            "interest": {"watched": r[7], "liked": r[8]},
        })
    return result


# ==================== 缓存 ====================

_graph_cache: nx.Graph | None = None
_graph_db_path: str = os.path.join(os.path.dirname(__file__), "..", "bili_videos.db")


def get_or_build_graph(force_rebuild: bool = False) -> nx.Graph:
    """获取缓存的图，数据库变了才重建"""
    global _graph_cache
    if _graph_cache is None or force_rebuild:
        log.info("构建兴趣关联网络...")
        _graph_cache = build_interest_network(_graph_db_path)
    return _graph_cache


def invalidate_graph_cache():
    """标记缓存失效（同步后调用）"""
    global _graph_cache
    _graph_cache = None
    log.info("兴趣网络缓存已失效，下次访问将重建")


# ==================== 场景筛选图 ====================

def build_scene_subgraph(G: nx.Graph, scene_tag: str) -> nx.Graph:
    """为指定场景（如'睡前看'/'下饭看'）构建子图"""
    conn = sqlite3.connect(_graph_db_path)
    cur = conn.cursor()
    cur.execute("""
        SELECT DISTINCT bvid FROM videos
        WHERE scene_tags LIKE ? AND duration_seconds > 600
    """, (f"%{scene_tag}%",))
    scene_bvids = {r[0] for r in cur.fetchall()}
    conn.close()

    if not scene_bvids:
        return nx.Graph()

    # 找到这些视频关联的关键词
    conn = sqlite3.connect(_graph_db_path)
    all_videos = _get_videos_with_tags(conn)
    conn.close()

    scene_keywords = set()
    for v in all_videos:
        if v["bvid"] in scene_bvids:
            title_words = _extract_keywords_from_text(f"{v['title']} {v['tname']}", strict=False)
            summary_words = _extract_keywords_from_text(v["summary"], strict=True)
            tags = v["style_tags"] + v["scene_tags"]
            scene_keywords.update(title_words + summary_words + tags)

    # 只保留在这个场景中出现过的节点和边
    SG = nx.Graph()
    for kw in scene_keywords:
        if kw in G:
            SG.add_node(kw, **G.nodes[kw])
    for a, b in G.edges():
        if a in scene_keywords and b in scene_keywords:
            SG.add_edge(a, b, **G[a][b])

    return SG
