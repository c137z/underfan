"""
main.py — FastAPI 后端 + 前端页面
慢慢看 · 管区展示工具

核心工作流：
- 视频进入管区（前端漂浮池），仅展示，不入库
- ✅ 已看 → weight+1 → 已入库
- ❤️ 喜欢 → weight+2 → 已入库
- ✅+❤️ 已看+喜欢 → weight+3 → 已入库
- ⛔ 跳过 → 回收站（不入库）
- 管区仅展示 status=漂浮 的视频
- 排序：按 B 站发布时间从新到旧
"""
import json
import os
import sys
import signal
import asyncio
import threading
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse, Response
import uvicorn

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, os.path.dirname(__file__))

from store import init_db, get_videos, get_tname_list, get_stats, upsert_video, record_interest, record_click, get_conn, get_library_videos, get_interest_info, get_videos_by_scene, get_deduped_scene_videos, remove_from_library, get_scene_floating_counts
from analyzer import STYLE_TAGS, SCENE_TAGS
from logger import get_logger
from feed_watcher import collect_feeds as run_collect_feeds, is_running as feed_is_running
from scheduler import start_scheduler, stop_scheduler
from homepage_feeder import collect_homepage as run_collect_homepage, is_running as hp_is_running
from popular_feeder import collect_popular as run_collect_popular, is_running as pop_is_running

log = get_logger("main")


# ==================== 应用生命周期 ====================

@asynccontextmanager
async def lifespan(app: FastAPI):
    """FastAPI 生命周期：启动时初始化"""
    init_db()

    cached_count = len(list(COVERS_DIR.glob("*.*")))
    if cached_count > 0:
        log.info(f"📸 本地封面: {cached_count} 张")
    else:
        log.info("📸 封面缓存为空，访问时按需自动下载")

    # 启动定时调度器
    start_scheduler()

    yield

    # 关闭时停止调度器
    stop_scheduler()


app = FastAPI(title="慢慢看 · 管区", lifespan=lifespan)

BASE_DIR = Path(__file__).parent
COVERS_DIR = BASE_DIR / "covers"
COVERS_DIR.mkdir(exist_ok=True)
THUMBNAIL_CACHE_DIR = BASE_DIR / ".thumbnail_cache"
THUMBNAIL_CACHE_DIR.mkdir(exist_ok=True)

# 尝试导入 Pillow 用于 WebP 缩略图处理
_has_pillow = False
try:
    from PIL import Image
    _has_pillow = True
except ImportError:
    _has_pillow = False


# ==================== API: 本地封面 ====================

def get_cached_cover_path(bvid: str):
    """直接查磁盘，遍历支持的扩展名"""
    for ext in [".jpg", ".png", ".webp", ".gif"]:
        path = COVERS_DIR / f"{bvid}{ext}"
        if path.exists():
            return path
    return None


@app.get("/api/local_cover/{bvid}")
async def api_local_cover(bvid: str):
    # 0) 如果 Pillow 可用，先查 WebP 缩略图缓存
    if _has_pillow:
        thumb_path = THUMBNAIL_CACHE_DIR / f"{bvid}.webp"
        if thumb_path.exists():
            return Response(
                content=thumb_path.read_bytes(),
                media_type="image/webp",
                headers={"Cache-Control": "public, max-age=86400"},
            )

    # 1) 直接查磁盘原图
    cached = get_cached_cover_path(bvid)
    if not cached:
        # 2) 从数据库取 cover_url 并按需下载
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT cover_url FROM videos WHERE bvid=?", (bvid,))
        row = cur.fetchone()
        if row and row[0]:
            cover_url = row[0]
            from cover_cache import download_cover as sync_dl
            ok = sync_dl(bvid, cover_url)
            if ok:
                cached = get_cached_cover_path(bvid)

    if not cached:
        return Response(status_code=404)

    # 3) 如果 Pillow 可用，转为 WebP 缩略图并缓存
    if _has_pillow:
        try:
            img = Image.open(cached)
            # 转为 RGB（处理 RGBA/调色板格式）
            if img.mode in ("RGBA", "P"):
                img = img.convert("RGBA")
            # 最大宽度 480px，等比缩放
            if img.width > 480:
                ratio = 480.0 / img.width
                new_h = int(img.height * ratio)
                img = img.resize((480, new_h), Image.LANCZOS)
            thumb_path = THUMBNAIL_CACHE_DIR / f"{bvid}.webp"
            img.save(thumb_path, "webp", quality=75)
            return Response(
                content=thumb_path.read_bytes(),
                media_type="image/webp",
                headers={"Cache-Control": "public, max-age=86400"},
            )
        except Exception as e:
            log.warning(f"WebP 缩略图处理失败 ({bvid}): {e}")
            # fallback: 返回原图

    # 4) 无 Pillow 或处理失败时 fallback 回原图
    return Response(content=cached.read_bytes(), media_type=f"image/{cached.suffix[1:]}")


# ==================== 前端页面 ====================

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1.0">
<title>慢慢看 · 管区</title>
<style>@font-face{font-family:'Mixed';src:local('Times New Roman');unicode-range:U+00-024F,U+1E00-1EFF,U+2000-20CF,U+2100-23FF,U+2B00-2BFF,U+3000-303F,U+FF00-FFEF}@font-face{font-family:'Mixed';src:local('SimSun'),local('Songti SC'),local('STSong');unicode-range:U+2000-206F,U+2E80-2FFF,U+3000-303F,U+3040-309F,U+30A0-30FF,U+3100-312F,U+31C0-31EF,U+3200-33FF,U+3400-4DBF,U+4E00-9FFF,U+A000-A4CF,U+F900-FAFF,U+FE30-FE4F,U+FF00-FFEF}*{margin:0;padding:0;box-sizing:border-box}
body{font-family:'Mixed',Times New Roman,SimSun,sans-serif;background:#f5f5f5;color:#333;min-height:100vh;font-weight:bold}
.header{background:#1a1a2e;color:#fff;padding:14px 24px;display:flex;justify-content:space-between;align-items:center;position:sticky;top:0;z-index:100}
.header h1{font-size:18px;font-weight:600;cursor:pointer;user-select:none}
.header h1:hover{opacity:.8}
.header .stats{font-size:12px;color:#999}
.header-right{display:flex;gap:8px;align-items:center}
.header-right .nav-btn{background:transparent;border:1px solid rgba(255,255,255,.3);color:#ccc;padding:4px 12px;border-radius:6px;font-size:12px;cursor:pointer;transition:all .12s}
.header-right .nav-btn:hover{background:rgba(255,255,255,.1);color:#fff}
.header-right .nav-btn.active{background:#fb7299;color:#fff;border-color:#fb7299}
.search-bar{display:flex;margin:12px 20px;gap:8px}
.search-bar input{flex:1;padding:8px 14px;border:1px solid #ddd;border-radius:8px;font-size:13px;outline:none;transition:border .15s}
.search-bar input:focus{border-color:#fb7299;box-shadow:0 0 0 2px rgba(251,114,153,.15)}
.search-bar input::placeholder{color:#bbb}
.search-bar .search-btn{background:#1a1a2e;color:#fff;border:none;padding:8px 18px;border-radius:8px;font-size:13px;cursor:pointer}
.search-bar .search-btn:hover{opacity:.9}
.scene-wrapper{display:flex;gap:16px;padding:0 20px;margin-top:12px;width:100%;box-sizing:border-box}
.scene-wrapper .category-section{flex:1;min-width:0;display:flex;flex-direction:column}
.category-header{display:flex;align-items:center;gap:8px;margin-bottom:10px;padding-bottom:6px;border-bottom:2px solid #eee}
.category-header h2{font-size:16px;font-weight:600}
.category-header .cat-count{font-size:12px;color:#999;font-weight:bold}.scene-grid{display:grid;grid-template-columns:1fr 1fr;gap:8px;width:100%}
.video-card{background:#fff;border-radius:10px;overflow:hidden;box-shadow:0 1px 3px rgba(0,0,0,.06);transition:transform .12s,box-shadow .12s;display:flex;flex-direction:column}
.video-card:hover{transform:translateY(-1px);box-shadow:0 3px 10px rgba(0,0,0,.1)}
.card-cover-wrap{position:relative;overflow:hidden;cursor:pointer}
.card-cover-wrap:hover .card-cover-overlay{opacity:1}
.card-cover{width:100%;aspect-ratio:16/9;object-fit:cover;background:#e8e8e8;display:block;font-size:0;min-height:100px}
.card-cover-overlay{position:absolute;inset:0;background:rgba(0,0,0,.35);display:flex;align-items:center;justify-content:center;opacity:0;transition:opacity .2s;color:#fff;font-size:32px}
.card-body{padding:10px 12px;flex:1;display:flex;flex-direction:column}
.card-title{font-size:13px;font-weight:600;line-height:1.4;margin-bottom:4px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;min-height:2.6em;word-break:break-all}
.card-meta{font-size:11px;color:#1a237e;margin-bottom:6px;display:flex;gap:8px;align-items:center}
.card-duration{font-weight:600;color:#1a237e;font-size:11px}
.v-tname{font-weight:600;color:#1a237e}
.author-name{font-weight:bold;color:#1a237e;overflow:hidden;white-space:nowrap;text-overflow:ellipsis;max-width:100%;flex:1;min-width:0;font-size:11px}
.card-summary{font-size:11px;color:#666;line-height:1.4;margin-bottom:8px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.card-actions{display:flex;gap:4px;padding-top:6px;border-top:1px solid #f0f0f0;justify-content:center}
.card-actions .action-btn{width:32px;height:28px;border:1px solid #e8e8e8;border-radius:6px;font-size:13px;cursor:pointer;background:#fff;line-height:1;transition:all .12s;display:flex;align-items:center;justify-content:center}
.card-actions .action-btn:hover{border-color:#ccc}
.card-actions .action-btn.active{background:#fb7299!important;color:#fff!important;border-color:#fb7299!important}
.card-actions .action-btn-archive{width:32px;height:28px;border:1px solid #e8e8e8;border-radius:6px;font-size:13px;cursor:pointer;background:#fff;line-height:1;text-decoration:none;display:flex;align-items:center;justify-content:center;color:#1565c0;transition:all .12s}
.card-actions .action-btn-archive:hover{background:#1565c0;color:#fff}
.card-actions .action-btn-archive.active{background:#1565c0!important;color:#fff!important;border-color:#1565c0!important}
.card-placeholder{background:#fff;border-radius:10px;overflow:hidden;box-shadow:0 1px 3px rgba(0,0,0,.06);display:flex;flex-direction:column;min-height:240px}
.card-placeholder-cover{aspect-ratio:16/9;background:#f0f0f0;display:flex;align-items:center;justify-content:center}
.card-placeholder-icon{font-size:24px;color:#ccc}
.card-placeholder-text{text-align:center;padding:12px;font-size:12px;color:#bbb}
.empty{text-align:center;padding:60px 20px;color:#999}
.empty .icon{font-size:48px;margin-bottom:16px}
.empty .text{font-size:14px}
.loading{text-align:center;padding:60px;color:#999;font-size:14px}
.toast{position:fixed;bottom:24px;left:50%;transform:translateX(-50%);background:#333;color:#fff;padding:8px 18px;border-radius:8px;font-size:12px;z-index:999;display:none;white-space:nowrap}
/* ===== 汉堡菜单（手机端） ===== */
.menu-toggle{display:none;background:transparent;border:1px solid rgba(255,255,255,.3);color:#fff;padding:6px 10px;border-radius:6px;font-size:20px;cursor:pointer;line-height:1;margin-left:4px}
.header-nav-right{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
@media(max-width:768px){.header-nav-right .nav-btn{font-size:11px;padding:3px 8px}}

/* ===== 移动端自适应 ===== */
@media(max-width:1100px){.scene-wrapper .category-section{min-width:240px}}
@media(max-width:1024px){.header-right{gap:4px}.header-right .nav-btn{font-size:11px;padding:3px 7px}}
@media(max-width:800px){.scene-wrapper{flex-direction:column;gap:8px;padding:0 12px}.scene-wrapper .category-section{min-width:unset;width:auto}.scene-grid{grid-template-columns:repeat(2,1fr)}}
@media(max-width:767px){.scene-grid{grid-template-columns:1fr}.card-title{font-size:14px}.card-meta{font-size:12px}.card-duration{font-size:12px}.author-name{font-size:12px}.card-summary{font-size:12px}.card-actions .action-btn,.card-actions .action-btn-archive{width:36px;height:30px;font-size:14px}.category-header h2{font-size:15px}.search-bar{margin:8px 10px}.search-bar input{font-size:14px;padding:10px 12px}.toast{font-size:13px;padding:10px 20px}.empty{padding:40px 16px}.empty .icon{font-size:36px}.header{padding:10px 12px}.header h1{font-size:16px}.header .stats{font-size:11px}.header-right{gap:3px}.header-right .nav-btn{font-size:10px;padding:3px 6px}}
@media(max-width:600px){.scene-grid{grid-template-columns:1fr}.header-right{gap:4px}.header-right .nav-btn{font-size:11px;padding:4px 8px}}

/* ===== 加载指示器（无限滚动） ===== */
.infinite-scroll-loader{text-align:center;padding:20px;color:#999;font-size:13px}
</style>
</head>
<body><div class="header">
  <h1 id="homeBtn">📺 慢慢看</h1>
  <div class="header-right">
    <div class="header-nav-right" id="headerNav">
      <button class="nav-btn" id="searchBtn" onclick="toggleSearch()">🔍 搜索</button>
      <button class="nav-btn" id="libraryBtn" onclick="showLibrary()">📖 兴趣库</button>
      <button class="nav-btn" id="trashBtn" onclick="showTrash()">🗑️ 回收站</button>
      <button class="nav-btn" id="collectBtn" onclick="startCollect()">📡 动态</button>
      <button class="nav-btn" id="hCollectBtn" onclick="startHomepageCollect()">🏠 首页</button>
      <button class="nav-btn" id="popularBtn" onclick="startPopularCollect()">🔥 热门</button>
      <button class="nav-btn" id="graphBtn" onclick="openGraph()">🕸️ 图谱</button>
    </div>
    <span class="stats" id="stats">加载中...</span>
    <button class="menu-toggle" id="menuToggle" onclick="toggleMenu()">☰</button>
  </div>
</div>

<div class="search-bar" id="searchBar" style="display:none">
  <input type="text" id="searchInput" placeholder="搜索标题、简介、作者..." onkeydown="if(event.key==='Enter')doSearch()">
  <button class="search-btn" onclick="doSearch()">搜索</button>
</div>

<div id="app"></div>
<div class="toast" id="toast"></div>

<div id="graphModal" style="display:none;position:fixed;top:0;left:0;width:100%;height:100%;background:rgba(0,0,0,.7);z-index:1000">
  <div style="position:absolute;top:10px;right:10px;z-index:1001">
    <button onclick="closeGraph()" style="background:#fff;border:none;border-radius:6px;padding:6px 14px;font-size:14px;cursor:pointer">✕ 关闭</button>
  </div>
  <iframe id="graphFrame" style="width:100%;height:100%;border:none"></iframe>
</div>
<script>
// ==================== 工具函数 ====================
function toast(msg){const el=document.getElementById('toast');el.textContent=msg;el.style.display='block';setTimeout(()=>el.style.display='none',1800);}
function escHtml(s){if(!s)return '';const d=document.createElement('div');d.textContent=s;return d.innerHTML;}
function sanitizeVideo(v){if(!v)return v;return {...v,title:v.title,author_name:escHtml(v.author_name||''),summary:v.summary?escHtml(v.summary.slice(0,80)):''};}

// ==================== 页面状态 ====================
let currentPage='home';
let sceneData={};
let paginationState = {
    page: 1,
    pageSize: 20,
    loading: false,
    hasMore: true,
    total: 0,
    observer: null,
};

// ==================== 汉堡菜单 ====================
function toggleMenu(){
    const nav = document.getElementById('headerNav');
    nav.style.display = nav.style.display === 'none' ? 'flex' : 'none';
}
// 桌面端默认显示，手机端默认隐藏
function initResponsiveMenu(){
    const nav = document.getElementById('headerNav');
    const toggle = document.getElementById('menuToggle');
    if(window.innerWidth <= 768){
        nav.style.display = 'none';
        toggle.style.display = 'block';
    }else{
        nav.style.display = 'flex';
        toggle.style.display = 'none';
    }
}
window.addEventListener('resize', initResponsiveMenu);

// ==================== 导航 ====================
function goHome(){
    currentPage='home';
    document.getElementById('searchInput').value='';
    document.getElementById('searchBar').style.display='none';
    document.getElementById('searchBtn').classList.remove('active');
    document.getElementById('libraryBtn').classList.remove('active');
    document.getElementById('trashBtn').classList.remove('active');
    loadApp();
}
document.getElementById('homeBtn').onclick=goHome;

function toggleSearch(){
    const bar=document.getElementById('searchBar');
    const btn=document.getElementById('searchBtn');
    bar.style.display=bar.style.display==='none'?'flex':'none';
    btn.classList.toggle('active');
    if(bar.style.display!=='none')document.getElementById('searchInput').focus();
}

// ==================== 兴趣交互 ====================
async function toggleInterest(bvid,action,btn){
    const isActive=btn.classList.contains('active');
    const resp=await fetch('/api/interest',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({bvid,action,remove:isActive})});
    if(resp.ok){
        btn.classList.toggle('active');
        let msg='';
        if(!isActive){
            if(action==='watched')msg='✅ 已看 · 权重+1';
            else if(action==='liked')msg='❤️ 喜欢 · 权重+2';
            else if(action==='skipped')msg='⛔ 跳过 · 已放入回收站';
            else if(action==='archived')msg='📦 入库 · 权重+1';
        }else{msg='已取消';}
        toast(msg);
        if(!isActive&&(action==='skipped'||action==='archived')){
            const card=btn.closest('.video-card');
            card.style.transition='opacity .3s,transform .3s';
            card.style.opacity='0';
            card.style.transform='scale(0.95)';
            setTimeout(()=>card.remove(),300);
        }
        if(!isActive&&(action==='watched'||action==='liked'||action==='archived')){
            try{await fetch('/api/graph/invalidate',{method:'POST'});}catch(e){}
        }
    }
}

function openGraph(){document.getElementById('graphModal').style.display='block';document.getElementById('graphFrame').src='/api/graph';}
function closeGraph(){document.getElementById('graphModal').style.display='none';document.getElementById('graphFrame').src='';}

async function handleWatch(bvid,url){
    try{
        const resp=await fetch('/api/click',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({bvid})});
        const data=await resp.json();
        if(resp.ok){
            const count=data.click_count;
            const change=data.weight_change;
            if(count===1){toast('🎬 首次观看 · 权重+'+change.toFixed(1));}
            else{toast('🎬 第'+count+'次观看 · 权重+'+change.toFixed(1));}
        }
    }catch(e){toast('⚠️ 记录失败');}
    setTimeout(()=>{window.open(url,'_blank');},300);
}

// ==================== 卡片渲染 ====================
function renderCard(v){
    const dur=v.duration_seconds;
    const ds=Math.floor(dur/60)+'分钟';
    const i=v.interest||{};
    const watched=(i.watched||0)>0;
    const liked=(i.liked||0)>0;
    const skipped=(i.skipped||0)>0;
    const escapedUrl = ((v.video_url||'#').replace(/'/g,"\\'"));
    return '<div class="video-card"><div class="card-cover-wrap" onclick="handleWatch(\''+v.bvid+'\',\''+escapedUrl+'\')"><img class="card-cover" src="/api/local_cover/'+v.bvid+'" alt="" loading="lazy" onerror="this.onerror=null;this.src=\'data:image/svg+xml,%253Csvg xmlns=%2522http://www.w3.org/2000/svg%2522 viewBox=%25220 0 16 9%2522%253E%253Crect fill=%2522%2523e8e8e8%2522 width=%252216%2522 height=%25229%2522/%253E%253Ctext x=%25228%2522 y=%25225%2522 text-anchor=%2522middle%2522 fill=%2522%2523999%2522 font-size=%25221.2%2522%253E%25F0%259F%2593%25BA%253C/text%253E%253C/svg%253E\'"><div class="card-cover-overlay">▶</div></div><div class="card-body"><div class="card-title">'+v.title+'</div><div class="card-meta"><span class="card-duration">'+ds+'</span><span class="author-name" title="'+v.author_name+'">'+v.author_name+'</span></div>'+(v.summary?'<div class="card-summary">'+v.summary+'</div>':'')+'<div class="card-actions"><button class="action-btn'+(watched?' active':'')+'" onclick="event.stopPropagation();toggleInterest(\''+v.bvid+'\',\'watched\',this)" title="已看">✅</button><button class="action-btn'+(liked?' active':'')+'" onclick="event.stopPropagation();toggleInterest(\''+v.bvid+'\',\'liked\',this)" title="喜欢">❤️</button><button class="action-btn'+(skipped?' active':'')+'" onclick="event.stopPropagation();toggleInterest(\''+v.bvid+'\',\'skipped\',this)" title="跳过">⛔</button><button class="action-btn-archive'+(v.archived?' active':'')+'" onclick="event.stopPropagation();toggleInterest(\''+v.bvid+'\',\'archived\',this)" title="入库">📦</button></div></div></div>';
}
function renderLibraryCard(v){
    const dur=v.duration_seconds;const ds=Math.floor(dur/60)+'分钟';
    const w=v.weight||0;const cc=v.click_count||0;
    const ws=w>=3?'⭐⭐⭐':w>=2?'⭐⭐':'⭐';
    const i=v.interest||{};const watched=(i.watched||0)>0;const liked=(i.liked||0)>0;
    const escapedUrl = ((v.video_url||'#').replace(/'/g,"\\'"));
    return '<div class="video-card"><div class="card-cover-wrap" onclick="handleWatch(\''+v.bvid+'\',\''+escapedUrl+'\')"><img class="card-cover" src="/api/local_cover/'+v.bvid+'" alt="" loading="lazy" onerror="this.onerror=null;this.src=\'data:image/svg+xml,%253Csvg xmlns=%2522http://www.w3.org/2000/svg%2522 viewBox=%25220 0 16 9%2522%253E%253Crect fill=%2522%2523e8e8e8%2522 width=%252216%2522 height=%25229%2522/%253E%253Ctext x=%25228%2522 y=%25225%2522 text-anchor=%2522middle%2522 fill=%2522%2523999%2522 font-size=%25221.2%2522%253E%25F0%259F%2593%25BA%253C/text%253E%253C/svg%253E\'"><div class="card-cover-overlay">▶</div></div><div class="card-body"><div class="card-title">'+v.title+'</div><div class="card-meta"><span class="card-duration">'+ds+'</span><span class="author-name" title="'+v.author_name+'">'+v.author_name+'</span><span style="background:#fff3e0;color:#e65100;padding:1px 6px;border-radius:4px;font-size:10px;flex-shrink:0">'+ws+' '+w+'</span></div><div class="card-meta"><span style="font-size:11px;color:#999">▶ 跳转 '+cc+'次</span></div><div class="card-actions"><button class="action-btn'+(watched?' active':'')+'" onclick="event.stopPropagation();toggleInterest(\''+v.bvid+'\',\'watched\',this)">✅</button><button class="action-btn'+(liked?' active':'')+'" onclick="event.stopPropagation();toggleInterest(\''+v.bvid+'\',\'liked\',this)">❤️</button><button class="action-btn-remove" onclick="event.stopPropagation();removeFromInterest(\''+v.bvid+'\',this)" title="移出兴趣库">🔄</button></div></div></div>';
}
function renderTrashCard(v){
    const dur=v.duration_seconds;const ds=Math.floor(dur/60)+'分钟';
    const escapedUrl = ((v.video_url||'#').replace(/'/g,"\\'"));
    return '<div class="video-card" style="opacity:0.7"><div class="card-cover-wrap" onclick="handleWatch(\''+v.bvid+'\',\''+escapedUrl+'\')"><img class="card-cover" src="/api/local_cover/'+v.bvid+'" alt="" loading="lazy" onerror="this.onerror=null;this.src=\'data:image/svg+xml,%253Csvg xmlns=%2522http://www.w3.org/2000/svg%2522 viewBox=%25220 0 16 9%2522%253E%253Crect fill=%2522%2523e8e8e8%2522 width=%252216%2522 height=%25229%2522/%253E%253Ctext x=%25228%2522 y=%25225%2522 text-anchor=%2522middle%2522 fill=%2522%2523999%2522 font-size=%25221.2%2522%253E%25F0%259F%2593%25BA%253C/text%253E%253C/svg%253E\'"><div class="card-cover-overlay">▶</div></div><div class="card-body"><div class="card-title">'+v.title+'</div><div class="card-meta"><span class="card-duration">'+ds+'</span><span class="author-name" title="'+v.author_name+'">'+v.author_name+'</span></div><div class="card-actions"><button class="action-btn-remove" onclick="event.stopPropagation();removeFromInterest(\''+v.bvid+'\',this)" title="移出">🔄</button></div></div></div>';
}

// ==================== 分页 + 虚拟滚动（管区首页） ====================

// 重置分页状态
function resetPagination(){
    paginationState = {
        page: 1,
        pageSize: 20,
        loading: false,
        hasMore: true,
        total: 0,
        observer: null,
    };
}

// 初始化 Intersection Observer 用于无限滚动
function initInfiniteScroll(){
    // 断开旧 observer
    if(paginationState.observer){
        paginationState.observer.disconnect();
    }
    const sentinel = document.getElementById('scroll-sentinel');
    if(!sentinel) return;
    paginationState.observer = new IntersectionObserver((entries)=>{
        if(entries[0].isIntersecting && !paginationState.loading && paginationState.hasMore){
            loadMoreVideos();
        }
    }, {rootMargin: '200px'});
    paginationState.observer.observe(sentinel);
}

// 加载更多视频（分页）
async function loadMoreVideos(){
    if(paginationState.loading || !paginationState.hasMore) return;
    paginationState.loading = true;

    const loader = document.getElementById('scroll-loader');
    if(loader) loader.textContent = '加载中...';

    try{
        const resp = await fetch('/api/videos_page?page='+paginationState.page+'&page_size='+paginationState.pageSize+'&status=漂浮');
        const data = await resp.json();
        const vids = data.videos || [];
        paginationState.total = data.total;

        const gridXiafan = document.getElementById('grid-xiafan');
        const gridZhishi = document.getElementById('grid-zhishi');
        const gridPeishui = document.getElementById('grid-peishui');

        // 将拿到的视频按场景分类追加到对应板块
        if(gridXiafan){
            const xfVids = vids.filter(v => {
                const st = v.scene_tags || [];
                return st.includes('下饭看');
            });
            xfVids.forEach(v => {
                if(gridXiafan.querySelector('[data-bvid="'+v.bvid+'"]')) return;
                const wrapper = document.createElement('div');
                wrapper.dataset.bvid = v.bvid;
                wrapper.innerHTML = renderCard(sanitizeVideo(v));
                while(wrapper.firstChild) gridXiafan.appendChild(wrapper.firstChild);
            });
        }
        if(gridZhishi){
            const zsVids = vids.filter(v => {
                const st = v.scene_tags || [];
                return st.includes('专注学习') || st.includes('通勤听');
            });
            zsVids.forEach(v => {
                if(gridZhishi.querySelector('[data-bvid="'+v.bvid+'"]')) return;
                const wrapper = document.createElement('div');
                wrapper.dataset.bvid = v.bvid;
                wrapper.innerHTML = renderCard(sanitizeVideo(v));
                while(wrapper.firstChild) gridZhishi.appendChild(wrapper.firstChild);
            });
        }
        if(gridPeishui){
            const psVids = vids.filter(v => {
                const st = v.scene_tags || [];
                return st.includes('睡前看') || st.includes('背景音');
            });
            psVids.forEach(v => {
                if(gridPeishui.querySelector('[data-bvid="'+v.bvid+'"]')) return;
                const wrapper = document.createElement('div');
                wrapper.dataset.bvid = v.bvid;
                wrapper.innerHTML = renderCard(sanitizeVideo(v));
                while(wrapper.firstChild) gridPeishui.appendChild(wrapper.firstChild);
            });
        }

        const totalLoaded = paginationState.page * paginationState.pageSize;
        paginationState.hasMore = totalLoaded < paginationState.total;
        paginationState.page++;

        if(loader){
            if(paginationState.hasMore){
                loader.textContent = '↓ 向下滚动加载更多';
            }else{
                loader.textContent = '— 已加载全部视频 —';
            }
        }
    }catch(e){
        const loader = document.getElementById('scroll-loader');
        if(loader) loader.textContent = '加载失败, 请刷新重试';
    }finally{
        paginationState.loading = false;
    }
}

// ==================== 管区首页渲染（含分页初始加载） ====================
async function loadApp(){
    const app=document.getElementById('app');
    app.innerHTML='<div class="loading">加载管区...</div>';
    try{
        const [stats, sceneDataRaw]=await Promise.all([
            fetch('/api/stats').then(r=>r.json()).catch(()=>null),
            fetch('/api/scene-videos').then(r=>r.json())
        ]);
        if(stats){
            document.getElementById('stats').textContent='✅ '+stats.library+' ⛔ '+stats.trash+' | 共 '+stats.long_videos+' 浮空 '+stats.floating;
        }
        const xf = sceneDataRaw.xiafan||[];
        const zs = sceneDataRaw.zhishi||[];
        const ps = sceneDataRaw.peishui||[];
        const ct = sceneDataRaw.counts||{};

        if(xf.length===0&&zs.length===0&&ps.length===0){
            app.innerHTML='<div class="empty"><div class="icon">📺</div><div class="text">管区暂无新视频<br><span style="font-size:12px;color:#bbb">有新内容时会在这里展示</span></div></div>';
            resetPagination();
            return;
        }

        // 首次渲染：每区最多20条（来自 /api/scene-videos）
        let html='<div class="scene-wrapper">';
        html+=renderSceneSection('xiafan','🍚','下饭','#ff6f00',xf,sceneDataRaw,ct.xiafan);
        html+=renderSceneSection('zhishi','🧠','知识','#1565c0',zs,sceneDataRaw,ct.zhishi);
        html+=renderSceneSection('peishui','🛐','陪睡','#6a1b9a',ps,sceneDataRaw,ct.peishui);
        html+='</div>';
        // 无限滚动的 sentinel + loader
        html+='<div id="scroll-loader" class="infinite-scroll-loader">↓ 向下滚动加载更多</div>';
        html+='<div id="scroll-sentinel" style="height:1px"></div>';
        app.innerHTML=html;

        // 把场景 API 返回的 bvid 标记到卡片上，避免 dupe
        document.querySelectorAll('#grid-xiafan > .video-card').forEach((card,idx)=>{
            const bvid = (xf[idx]||{}).bvid;
            if(bvid) card.dataset.bvid = bvid;
        });
        document.querySelectorAll('#grid-zhishi > .video-card').forEach((card,idx)=>{
            const bvid = (zs[idx]||{}).bvid;
            if(bvid) card.dataset.bvid = bvid;
        });
        document.querySelectorAll('#grid-peishui > .video-card').forEach((card,idx)=>{
            const bvid = (ps[idx]||{}).bvid;
            if(bvid) card.dataset.bvid = bvid;
        });

        // 初始化分页状态（首次已加载20条/区）
        resetPagination();
        // 从第2页开始
        paginationState.page = 2;
        // 用总数估算 hasMore
        const totalShown = xf.length + zs.length + ps.length;
        const sceneTotal = (ct.xiafan||0) + (ct.zhishi||0) + (ct.peishui||0);
        paginationState.total = Math.max(sceneTotal, totalShown);
        paginationState.hasMore = totalShown < sceneTotal;

        const loader = document.getElementById('scroll-loader');
        if(loader){
            if(paginationState.hasMore) loader.textContent = '↓ 向下滚动加载更多';
            else loader.textContent = '— 已加载全部视频 —';
        }

        // 启动 Infinite Scroll
        setTimeout(initInfiniteScroll, 100);
    }catch(e){
        app.innerHTML='<div class="empty"><div class="icon">⚠️</div><div class="text">加载失败: '+escHtml(e.message)+'</div></div>';
    }
}

// ==================== 场景板块渲染 ====================
function renderSceneSection(catId,catEmoji,catName,catColor,vids,pageState,catTotal){
    const vidsLen=vids?vids.length:0;
    const totalVideos=catTotal!==undefined?catTotal:vidsLen;
    const safeId=catId.replace(/\s/g,'');
    const finalVids=vids||[];
    let html='<div class="category-section"><div class="category-header"><h2 style="color:'+catColor+'">'+catEmoji+' '+catName+'</h2><span class="cat-count">'+totalVideos+'个</span>';
    html+='</div><div class="scene-grid" id="grid-'+safeId+'">';
    if(finalVids.length===0){
        html+='<div class="card-placeholder"><div class="card-placeholder-cover"><div class="card-placeholder-icon">⭕</div></div><div class="card-placeholder-text">暂无视频</div></div>';
        html+='<div class="card-placeholder"><div class="card-placeholder-cover"><div class="card-placeholder-icon">⭕</div></div><div class="card-placeholder-text">暂无视频</div></div>';
    }else{
        html+=finalVids.map(sanitizeVideo).map(v=>renderCard(v)).join('');
    }
    return html+'</div></div>';
}

// ==================== 搜索 ====================
async function doSearch(){
    const q=document.getElementById('searchInput').value.trim();
    if(!q)return;
    currentPage='search';
    document.getElementById('libraryBtn').classList.remove('active');
    document.getElementById('trashBtn').classList.remove('active');
    const app=document.getElementById('app');
    app.innerHTML='<div class="loading">搜索中...</div>';
    try{
        const resp=await fetch('/api/videos?search='+encodeURIComponent(q));
        const data=await resp.json();
        const vids=data.videos||[];
        if(vids.length===0){
            app.innerHTML='<div class="empty"><div class="icon">🔍</div><div class="text">没有匹配「'+escHtml(q)+'」的视频</div></div>';
            return;
        }
        let html='<div style="margin-bottom:12px;font-size:13px;color:#666;padding:0 20px">搜索「'+escHtml(q)+'」共 '+vids.length+' 个结果</div><div style="display:grid;grid-template-columns:repeat(6,1fr);gap:8px;margin:0 20px">';
        html+=vids.map(sanitizeVideo).map(v=>renderCard(v)).join('');
        html+='</div>';
        app.innerHTML=html;
    }catch(e){
        app.innerHTML='<div class="empty"><div class="icon">⚠️</div><div class="text">搜索失败: '+escHtml(e.message)+'</div></div>';
    }
}

// ==================== 兴趣库 ====================
async function showLibrary(){
    if(currentPage==='library'){goHome();return;}
    currentPage='library';
    document.getElementById('libraryBtn').classList.add('active');
    document.getElementById('trashBtn').classList.remove('active');
    document.getElementById('searchBar').style.display='none';
    document.getElementById('searchBtn').classList.remove('active');
    const app=document.getElementById('app');
    app.innerHTML='<div class="loading">加载兴趣库...</div>';
    try{
        const resp=await fetch('/api/library');
        const data=await resp.json();
        const vids=data.videos||[];
        if(vids.length===0){
            app.innerHTML='<div class="empty"><div class="icon">📖</div><div class="text">兴趣库还是空的<br><span style="font-size:12px;color:#bbb">在管区点「已看」或「喜欢」的视频会进入这里</span></div></div>';
            return;
        }
        // 防页码自适应：手机端2列，桌面6列
        const cols = window.innerWidth <= 768 ? 2 : (window.innerWidth <= 1024 ? 3 : 6);
        let html='<div style="margin-bottom:12px;font-size:13px;color:#666;padding:0 20px">📖 兴趣库 · '+vids.length+' 个视频</div><div style="display:grid;grid-template-columns:repeat('+cols+',1fr);gap:8px;margin:0 20px">';
        html+=vids.map(sanitizeVideo).map(v=>renderLibraryCard(v)).join('');
        html+='</div>';
        app.innerHTML=html;
    }catch(e){
        app.innerHTML='<div class="empty"><div class="icon">⚠️</div><div class="text">加载失败: '+escHtml(e.message)+'</div></div>';
    }
}

// ==================== 回收站 ====================
async function showTrash(){
    if(currentPage==='trash'){goHome();return;}
    currentPage='trash';
    document.getElementById('trashBtn').classList.add('active');
    document.getElementById('libraryBtn').classList.remove('active');
    document.getElementById('searchBar').style.display='none';
    document.getElementById('searchBtn').classList.remove('active');
    const app=document.getElementById('app');
    app.innerHTML='<div class="loading">加载回收站...</div>';
    try{
        const resp=await fetch('/api/trash');
        const data=await resp.json();
        const vids=data.videos||[];
        if(vids.length===0){
            app.innerHTML='<div class="empty"><div class="icon">🗑️</div><div class="text">回收站是空的</div></div>';
            return;
        }
        const cols = window.innerWidth <= 768 ? 2 : (window.innerWidth <= 1024 ? 3 : 6);
        let html='<div style="margin-bottom:12px;font-size:13px;color:#666;padding:0 20px">🗑️ 回收站 · '+vids.length+' 个视频</div><div style="display:grid;grid-template-columns:repeat('+cols+',1fr);gap:8px;margin:0 20px">';
        html+=vids.map(sanitizeVideo).map(v=>renderTrashCard(v)).join('');
        html+='</div>';
        app.innerHTML=html;
    }catch(e){
        app.innerHTML='<div class="empty"><div class="icon">⚠️</div><div class="text">加载失败: '+escHtml(e.message)+'</div></div>';
    }
}

async function removeFromInterest(bvid,btn){
    const card=btn.closest('.video-card');
    const resp=await fetch('/api/remove-interest',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({bvid})});
    if(resp.ok){
        card.style.transition='opacity .3s,transform .3s';
        card.style.opacity='0';
        card.style.transform='scale(0.95)';
        setTimeout(()=>card.remove(),300);
        toast('已移出');
    }else{toast('移出失败');}
}

// ==================== 采集 API ====================
async function startCollect(){
    const btn=document.getElementById('collectBtn');
    btn.textContent='⏳ 采集中...';btn.disabled=true;
    try{
        const resp=await fetch('/api/collect-feeds',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
        const data=await resp.json();
        if(data.ok){toast('✅ 采集已启动，完成后自动通知');pollCollectStatus();}
        else{toast('⚠️ '+(data.error||'启动失败'));btn.textContent='📡 抓取动态';btn.disabled=false;}
    }catch(e){toast('⚠️ 请求失败');btn.textContent='📡 抓取动态';btn.disabled=false;}
}
async function pollCollectStatus(){
    const btn=document.getElementById('collectBtn');
    for(let i=0;i<120;i++){
        await new Promise(r=>setTimeout(r,5000));
        try{
            const resp=await fetch('/api/collect-status');
            const data=await resp.json();
            if(!data.running){
                btn.textContent='📡 抓取动态';btn.disabled=false;
                toast('✅ 采集完成！新视频已进入管区');
                if(currentPage==='home')loadApp();
                return;
            }
        }catch(e){break;}
    }
    btn.textContent='📡 抓取动态';btn.disabled=false;
}
async function startHomepageCollect(){
    const btn=document.getElementById('hCollectBtn');
    btn.textContent='⏳ 首页采集中...';btn.disabled=true;
    try{
        const resp=await fetch('/api/collect-homepage',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
        const data=await resp.json();
        if(data.ok){toast('✅ 首页采集已启动');pollHCollectStatus();}
        else{toast('⚠️ '+(data.error||'启动失败'));btn.textContent='🏠 首页推荐';btn.disabled=false;}
    }catch(e){toast('⚠️ 请求失败');btn.textContent='🏠 首页推荐';btn.disabled=false;}
}
async function pollHCollectStatus(){
    const btn=document.getElementById('hCollectBtn');
    for(let i=0;i<120;i++){
        await new Promise(r=>setTimeout(r,5000));
        try{
            const resp=await fetch('/api/collect-homepage-status');
            const data=await resp.json();
            if(!data.running){
                btn.textContent='🏠 首页推荐';btn.disabled=false;
                toast('✅ 首页采集完成！新视频已进入管区');
                if(currentPage==='home')loadApp();
                return;
            }
        }catch(e){break;}
    }
    btn.textContent='🏠 首页推荐';btn.disabled=false;
}
async function startPopularCollect(){
    const btn=document.getElementById('popularBtn');
    btn.textContent='⏳ 热采中...';btn.disabled=true;
    try{
        const resp=await fetch('/api/collect-popular',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
        const data=await resp.json();
        if(data.ok){toast('✅ 热门排行采集已启动');pollPopularStatus();}
        else{toast('⚠️ '+(data.error||'启动失败'));btn.textContent='🔥 热门排行';btn.disabled=false;}
    }catch(e){toast('⚠️ 请求失败');btn.textContent='🔥 热门排行';btn.disabled=false;}
}
async function pollPopularStatus(){
    const btn=document.getElementById('popularBtn');
    for(let i=0;i<120;i++){
        await new Promise(r=>setTimeout(r,5000));
        try{
            const resp=await fetch('/api/collect-popular-status');
            const data=await resp.json();
            if(!data.running){
                btn.textContent='🔥 热门排行';btn.disabled=false;
                toast('✅ 热门排行采集完成！新视频已进入管区');
                if(currentPage==='home')loadApp();
                return;
            }
        }catch(e){break;}
    }
    btn.textContent='🔥 热门排行';btn.disabled=false;
}

// ==================== 启动 ====================
initResponsiveMenu();
loadApp();
</script>
</body>
</html>"""

INDEX_HTML = INDEX_HTML.replace("__STYLE_TAGS__", json.dumps(STYLE_TAGS, ensure_ascii=False))
INDEX_HTML = INDEX_HTML.replace("__SCENE_TAGS__", json.dumps(SCENE_TAGS, ensure_ascii=False))


@app.get("/", response_class=HTMLResponse)
async def index():
    return INDEX_HTML


# ==================== API ====================


# ==================== 场景分类 API ====================

@app.get("/api/scene-videos")
async def api_scene_videos():
    """按三大场景分类返回视频（每区最多20条）
    
    规则：每个场景区最多维护20条未处理的漂浮视频。
    如果当前这20条没被放入兴趣库或回收站，就不再接新的。
    处理掉一条（入库/回收站），自动腾出空位再接新的。
    
    返回：{
        "xiafan": [...],   # 下饭看（最多20条）
        "zhishi": [...],   # 专注学习 + 通勤听（最多20条）
        "peishui": [...],   # 睡前看 + 背景音（最多20条）
        "counts": {"xiafan": 总共数, "zhishi": 总共数, "peishui": 总共数}
    }
    """
    MAX_PER_SCENE = 20
    scene_videos = get_deduped_scene_videos(limit=MAX_PER_SCENE)
    
    # 用 get_scene_floating_counts 获取去重后的板块总数（与 get_deduped_scene_videos 逻辑一致）
    scene_counts = get_scene_floating_counts()
    
    return {
        "xiafan": scene_videos.get("xiafan", []),
        "zhishi": scene_videos.get("zhishi", []),
        "peishui": scene_videos.get("peishui", []),
        "counts": scene_counts,
    }


@app.get("/api/videos")
async def api_videos(
    tname: str = "",
    style_tag: str = "",
    scene_tag: str = "",
    interest: str = "",
    search: str = "",
):
    """管区视频列表 — 仅返回 status=漂浮 的视频"""
    filters = {}
    if tname:
        filters["tname"] = tname
    if style_tag:
        filters["style_tag"] = style_tag
    if scene_tag:
        filters["scene_tag"] = scene_tag
    if interest:
        filters["interest"] = interest
    if search:
        filters["search"] = search

    videos = get_videos(filters)
    stats = get_stats()
    return {"videos": videos, "stats": stats}


@app.get("/api/videos_page")
async def api_videos_page(page: int = 1, page_size: int = 20, status: str = "漂浮", search: str = ""):
    """分页获取视频列表

    - 默认查询 status=漂浮（管区）的视频
    - 支持搜索（search 参数）
    - 返回分页结果 + 总数
    """
    conn = get_conn()
    cur = conn.cursor()

    offset = (page - 1) * page_size
    params = []
    where_parts = ["v.duration_seconds > 600"]

    if status == "漂浮":
        where_parts.append("v.bvid NOT IN (SELECT bvid FROM interests WHERE status IN ('已入库', '回收站'))")
    elif status == "已入库":
        where_parts.append("v.bvid IN (SELECT bvid FROM interests WHERE status='已入库')")
    elif status == "回收站":
        where_parts.append("v.bvid IN (SELECT bvid FROM interests WHERE status='回收站')")

    if search:
        q = search
        where_parts.append("(v.title LIKE ? OR v.style_tags LIKE ? OR v.scene_tags LIKE ? OR v.summary LIKE ? OR v.author_name LIKE ? OR v.keywords LIKE ?)")
        params.extend([f'%{q}%'] * 6)

    where_clause = " AND ".join(where_parts)

    # 查总数
    count_sql = f"SELECT COUNT(*) FROM videos v WHERE {where_clause}"
    cur.execute(count_sql, params)
    total = cur.fetchone()[0]

    # 查分页数据
    data_sql = f"""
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
        WHERE {where_clause}
        ORDER BY v.fetched_at DESC, v.bvid DESC
        LIMIT ? OFFSET ?
    """
    cur.execute(data_sql, params + [page_size, offset])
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
        info = get_interest_info(d["bvid"])
        d["weight"] = info["weight"]
        d["status"] = info["status"]
        d["click_count"] = info.get("click_count", 0)
        result.append(d)

    return {"videos": result, "total": total, "page": page, "page_size": page_size}


@app.get("/api/filters")
async def api_filters():
    tnames = get_tname_list()
    return {
        "tnames": tnames,
        "style_tags": STYLE_TAGS,
        "scene_tags": SCENE_TAGS,
    }


@app.get("/api/library")
def api_library():
    """兴趣库 — 已入库视频列表"""
    videos = get_library_videos("已入库")
    return {"videos": videos, "count": len(videos)}


@app.get("/api/trash")
def api_trash():
    """回收站 — 被跳过的视频列表"""
    videos = get_library_videos("回收站")
    return {"videos": videos, "count": len(videos)}


@app.post("/api/click")
def api_click(data: dict):
    bvid = data.get("bvid", "")
    if not bvid:
        return {"ok": False, "error": "missing bvid"}, 400
    click_count, weight_change = record_click(bvid)
    return {"ok": True, "click_count": click_count, "weight_change": weight_change}


@app.post("/api/interest")
def api_interest(data: dict):
    """兴趣标记

    核心工作流：
    - ✅ 已看 → weight+1, status=已入库
    - ❤️ 喜欢 → weight+2, status=已入库
    - ✅+❤️ → weight+3, status=已入库
    - 📦 入库 → weight+1, status=已入库（无已看/喜欢标记）
    - ⛔ 跳过 → status=回收站, weight=0
    """
    bvid = data.get("bvid", "")
    action = data.get("action", "")
    remove = data.get("remove", False)
    if bvid and action in ("watched", "liked", "skipped", "archived"):
        record_interest(bvid, action, remove=remove)
        return {"ok": True}
    return {"ok": False, "error": "invalid params"}, 400


@app.post("/api/remove-interest")
def api_remove_interest(data: dict):
    """从兴趣库/回收站移出：删除该视频所有兴趣记录，回到漂浮状态"""
    bvid = data.get("bvid", "")
    if not bvid:
        return {"ok": False, "error": "missing bvid"}, 400
    remove_from_library(bvid)
    return {"ok": True}


@app.get("/api/stats")
def api_stats():
    return get_stats()


# ==================== 动态采集 API ====================

_collection_task = None


@app.post("/api/collect-feeds")
async def api_collect_feeds(data: dict = {}):
    """触发关注动态采集（后台运行）"""
    global _collection_task

    if _collection_task and _collection_task.is_alive():
        return {"ok": False, "error": "正在采集中，请稍候"}

    force_full = data.get("force_full", False)

    def run():
        asyncio.run(run_collect_feeds(force_full=force_full))

    _collection_task = threading.Thread(target=run, daemon=True)
    _collection_task.start()
    return {"ok": True, "message": "采集已开始"}


@app.get("/api/collect-status")
def api_collect_status():
    """查询采集是否正在进行中"""
    running = _collection_task is not None and _collection_task.is_alive()
    return {"running": running}


# ==================== 首页推荐采集 API ====================

_homepage_task = None


@app.post("/api/collect-homepage")
async def api_collect_homepage(data: dict = {}):
    """触发首页推荐采集（后台运行）"""
    global _homepage_task

    if _homepage_task and _homepage_task.is_alive():
        return {"ok": False, "error": "首页采集中，请稍候"}

    def run():
        asyncio.run(run_collect_homepage())

    _homepage_task = threading.Thread(target=run, daemon=True)
    _homepage_task.start()
    return {"ok": True, "message": "首页采集已开始"}


@app.get("/api/collect-homepage-status")
def api_collect_homepage_status():
    """查询首页采集是否正在进行中"""
    running = _homepage_task is not None and _homepage_task.is_alive()
    return {"running": running}


# ==================== 热门排行采集 API ====================

_popular_task = None


@app.post("/api/collect-popular")
async def api_collect_popular(data: dict = {}):
    """触发热门排行采集（后台运行）"""
    global _popular_task

    if _popular_task and _popular_task.is_alive():
        return {"ok": False, "error": "热门排采集中，请稍候"}

    def run():
        run_collect_popular()

    _popular_task = threading.Thread(target=run, daemon=True)
    _popular_task.start()
    return {"ok": True, "message": "热门排行采集已开始"}


@app.get("/api/collect-popular-status")
def api_collect_popular_status():
    """查询热门排行采集是否正在进行中"""
    running = _popular_task is not None and _popular_task.is_alive()
    return {"running": running}


# ==================== 图谱 API ====================

@app.get("/api/graph")
def api_graph():
    """返回兴趣图谱 HTML"""
    from network_graph import get_or_build_graph, generate_graph_html, invalidate_graph_cache
    G = get_or_build_graph()
    html = generate_graph_html(G)
    return HTMLResponse(content=html, status_code=200)


@app.get("/api/graph-nodes")
def api_graph_nodes():
    """返回图谱 JSON 数据（用于前端自定义渲染）"""
    from network_graph import get_or_build_graph
    G = get_or_build_graph()
    nodes = []
    for n, attrs in G.nodes(data=True):
        nodes.append({
            "id": n,
            "size": attrs.get("size", 10),
            "count": attrs.get("count", 1),
        })
    edges = []
    for a, b, attrs in G.edges(data=True):
        edges.append({
            "source": a,
            "target": b,
            "weight": attrs.get("weight", 1),
        })
    return {"nodes": nodes, "edges": edges}


@app.post("/api/graph/invalidate")
def api_graph_invalidate():
    """使图谱缓存失效（新视频入库后调用）"""
    from network_graph import invalidate_graph_cache
    invalidate_graph_cache()
    return {"ok": True}


# ==================== 自动重启机制 ====================

def _kill_old_process(port):
    """杀掉同端口旧进程，确保新进程能绑定端口"""
    if sys.platform == "win32":
        try:
            import subprocess
            cmd = f'netstat -ano | findstr :{port}'
            result = subprocess.run(cmd, shell=True, capture_output=True, text=True)
            for line in result.stdout.splitlines():
                if 'LISTENING' in line:
                    parts = line.strip().split()
                    if len(parts) >= 5:
                        pid = parts[-1]
                        try:
                            os.kill(int(pid), signal.SIGTERM)
                            log.info(f"🔄 已杀掉旧进程 PID={pid} (端口 {port})")
                        except (OSError, ValueError) as e:
                            log.warning(f"杀进程失败 PID={pid}: {e}")
        except Exception as e:
            log.warning(f"扫描旧进程失败: {e}")
    else:
        try:
            import subprocess
            cmd = f"lsof -ti:{port}"
            result = subprocess.run(cmd, shell=True, capture_output=True, text=True)
            if result.stdout.strip():
                pid = result.stdout.strip()
                os.kill(int(pid), signal.SIGTERM)
                log.info(f"🔄 已杀掉旧进程 PID={pid} (端口 {port})")
        except Exception as e:
            log.warning(f"扫描旧进程失败: {e}")


# ==================== 启动 ====================

def main():
    cfg_path = os.path.join(BASE_DIR, "config.json")
    with open(cfg_path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    host = cfg.get("server", {}).get("host", "0.0.0.0")
    port = cfg.get("server", {}).get("port", 8899)

    # 启动前自动清理同端口旧进程
    _kill_old_process(port)

    log.info(f"🚀 慢慢看 · 管区启动")
    log.info(f"   访问地址: http://{host}:{port}")

    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
