# 🦞 慢慢看 — B站收藏夹长视频管理工具

> 把 B 站收藏夹里囤积的长视频（>10分钟）管起来。  
> 按**场景**（下饭看/专注学习/通勤听/背景音/睡前看）自动分类，变成一个个有组织的"看单"。

## 解决的问题

收藏了 = 吃灰了。有了慢慢看，你按**当下精神状态**选视频，而不是翻几百个冷宫收藏夹。

## 快速开始

### 1. 安装依赖

```bash
cd release/bilibili_collector
pip install -r requirements.txt
```

### 2. 配置 Cookie

修改 `config.json`，填入你的 B 站信息：

```json
{
  "bilibili": {
    "uid": "你的B站UID",
    "cookies": {
      "SESSDATA": "从浏览器Cookie中获取",
      "bili_jct": "从浏览器Cookie中获取"
    },
    "default_fav_id": "你的默认收藏夹ID"
  }
}
```

**如何获取 Cookie？**

1. 在 Chrome 登录 bilibili.com
2. 按 F12 → Application → Cookies → bilibili.com
3. 复制 `SESSDATA` 和 `bili_jct` 的值
4. 收藏夹 ID 在你的收藏夹页面 URL 里可以看到：`https://space.bilibili.com/{UID}/favlist?fid={fid}`

> 或者不填 Cookie，直接用 `browser-cookie3` 自动从本地浏览器读取（见下方「进阶用法」）。

### 3. 启动

```bash
python -m uvicorn main:app --host 0.0.0.0 --port 8899
```

打开 `http://localhost:8899` 就能看到你的看板了。

### 4. 首次采集

启动后首次运行会自动采集你的收藏夹。你也可以手动触发：
```bash
python -c "from collector import collect_favorites; videos = collect_favorites(); print(f'采集到 {len(videos)} 个视频')"
```

## 功能

### 🎯 三大板块

| 板块 | 场景 | 适合 |
|------|------|------|
| 🍚 **下饭** | 下饭看 | 吃饭时看的轻松内容 |
| 🧠 **知识** | 专注学习 + 通勤听 | 需要动脑的知识型内容 |
| 😴 **陪睡** | 睡前看 + 背景音 | 睡前/做家务时放着的 |

每个视频根据标题关键词 + UP主识别 + 时长自动分配标签和板块。

### ⭐ 兴趣标记

卡片上有四个操作：
- ✅ **已看** — 标记为已看过的视频
- ❤️ **喜欢** — 标记为特别喜欢的
- ⏭️ **跳过** — 不感兴趣，扔回收站
- 📦 **归档** — 直接入库但不标记偏好

交互后视频从"管区"（漂浮池）移入"兴趣库"。

### 🧬 兴趣 DNA

用多了之后，运行 build_dna.py 生成你的个人兴趣画像：

```bash
python build_dna.py
```

它会从你标记过的视频中统计分析：
- 你最喜欢看的风格（科普/历史/哲学/…）
- 你常看的关键词和 UP 主
- 你的平均观看时长
- 输出到 `dna.json`

生成的 DNA 文件可以用来：
- 个性化推荐排序
- 分析自己的内容偏好
- 后续进化出更智能的分类（AI 分析）

### 🕸️ 兴趣图谱

前端看板右上角有 🕸️ 按钮，点击展示基于你内容的关键词共现网络图。

### ⏰ 自动同步

启动后每 24 小时自动增量同步收藏夹，新视频自动打标签入池。

## 进阶用法

### 自动读取本地浏览器 Cookie

安装依赖后，采集器会优先尝试从 Chrome/Edge 读取 Cookie（不需要手动填）：

```bash
pip install browser-cookie3
```

如果你已经登录了 B 站，直接启动就能用。

### 手动触发完整采集

```bash
python -c "
from collector import collect_favorites
from store import init_db, upsert_video
from analyzer import classify_video

init_db()
videos = collect_favorites()
for v in videos:
    labels = classify_video(v['bvid'], v['title'], v.get('duration', 0))
    v.update(labels)
    upsert_video(v['bvid'], v)
print('完成')
"
```

## 技术架构

```
B站收藏夹API → collector.py（采集）
     ↓
SQLite 数据库（store.py）
     ↓
analyzer.py（纯规则分类器，不依赖AI）
     ↓
FastAPI 服务（main.py）→ 前端 Web 页面
```

### 纯规则分类

`analyzer.py` 是一个**完全不依赖 AI 的规则分类器**：
- 标题关键词匹配（不调用任何 LLM）
- UP 主频道识别
- 时长辅助判断
- 噪音词过滤

这意味着：
- ✅ 不消耗任何 API 费用
- ✅ 不依赖外部服务
- ✅ 本地跑得飞快
- ✅ 可自由修改和定制

### 兴趣 DNA 机制

`build_dna.py` 从你的交互记录（已看/喜欢）中学习偏好，产出 `dna.json`。  
初始状态没有 DNA 文件，只有基本的时长过滤和规则分类。  
随着你使用（标记已看/喜欢），DNA 才会慢慢形成 — **工具跟你一起成长**。

## 配置说明

全部配置在 `config.json`：

| 字段 | 说明 |
|------|------|
| `bilibili.uid` | 你的 B 站 UID |
| `bilibili.cookies` | B 站登录 Cookie（必须） |
| `bilibili.default_fav_id` | 默认采集的收藏夹 ID |
| `filter.min_duration_seconds` | 最短视频时长，默认 600s（10分钟） |
| `labels.style_tags` | 风格标签词表 |
| `labels.scene_tags` | 场景标签词表 |
| `server.host` / `server.port` | Web 服务地址 |

## 文件结构

```
bilibili_collector/
├── config.json          ← 配置文件（填你的信息）
├── collector.py         ← 收藏夹采集器
├── store.py             ← SQLite 数据库层
├── analyzer.py          ← 规则分类器（核心）
├── build_dna.py         ← 兴趣 DNA 生成器
├── main.py              ← FastAPI 服务 + 前端
├── cookie_manager.py    ← Cookie 自动管理
├── scheduler.py         ← 自动同步调度器
├── cover_cache.py       ← 封面缓存代理
├── network_graph.py     ← 兴趣图谱
├── logger.py            ← 日志系统
└── requirements.txt     ← Python 依赖
```

## 免责声明

- 本工具仅供学习交流使用
- 使用时请遵守 B 站用户协议
- 请合理控制采集频率，避免对 B 站服务器造成压力
- 你的 Cookie 只存在本地 config.json 中，不会上传到任何地方

## License

MIT
