"""
scheduler.py — 统一定时调度器（APScheduler 异步版）

每 2 小时轮询执行：
1. feed_watcher.py 的 collect_feeds（关注动态）
2. homepage_feeder.py 的 collect_homepage（首页推荐）
3. popular_feeder.py 的 collect_popular（热门排行）

API 完全兼容旧版，main.py 无需任何改动。
"""

import asyncio
from datetime import datetime, timedelta
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from logger import get_logger, flush_logger

log = get_logger("scheduler")

INTERVAL_HOURS = 2

# ---------- 全局调度器实例 ----------
_scheduler = AsyncIOScheduler(timezone="Asia/Shanghai")
# 全局互斥锁，防止采集任务在非常罕见的情况下重入
_sched_lock = asyncio.Lock()


def start_scheduler():
    """启动 APScheduler 定时调度"""
    if _scheduler.running:
        log.warning("⏰ 调度器已在运行")
        return

    _scheduler.add_job(
        func=_full_schedule_task,
        trigger=IntervalTrigger(hours=INTERVAL_HOURS),
        id="underfan_auto_collect",
        name="慢慢看全源采集",
        max_instances=1,
        coalesce=True,
        # 服务启动后 60 秒执行第一轮，后续由 IntervalTrigger 自然接替
        next_run_time=datetime.now() + timedelta(seconds=60),
    )

    _scheduler.start()
    log.info(f"⏰ APScheduler 调度器已启动")
    log.info(f"   首次执行: 启动后 60 秒")
    log.info(f"   后续间隔: 每 {INTERVAL_HOURS} 小时")


def stop_scheduler():
    """停止调度器"""
    if _scheduler.running:
        _scheduler.shutdown(wait=True)
        log.info("⏰ APScheduler 调度器已停止")


# ---------- 单次调度执行逻辑（从原 _scheduler_loop 抽离） ----------

async def _full_schedule_task():
    """
    单次调度执行：DNA 检查 → 板块满判 → 三个采集源
    每个步骤独立 try/except，防止单个故障中断整轮
    """
    async with _sched_lock:
        log.info("========== 自动调度轮次开始 ==========")

        # ---- DNA 检查 ----
        try:
            dna_ok = await _ensure_dna()
            if not dna_ok:
                log.error("❌ DNA 检查失败，本轮调度终止")
                flush_logger("scheduler")
                return
        except Exception as e:
            log.error(f"❌ DNA 检查异常: {e}", exc_info=True)
            flush_logger("scheduler")
            return

        # ---- 板块满水检查 ----
        all_full, counts, _full_map = await _check_scenes_full()
        log.info(f"🚰 管区水位: 下饭={counts.get('xiafan',0)}/20"
                 f"  知识={counts.get('zhishi',0)}/20"
                 f"  陪睡={counts.get('peishui',0)}/20")

        if all_full:
            log.info("✅ 三大板块全部已满，跳过本轮采集")
            flush_logger("scheduler")
            return

        log.info("📥 有可用空位，开始采集")

        # ---- 任务1：关注动态 ----
        try:
            log.info("📡 [关注动态] 开始采集...")
            from feed_watcher import collect_feeds as run_feeds
            await run_feeds(force_full=False)
            log.info("📡 [关注动态] 采集完成")
        except Exception as e:
            log.error(f"📡 [关注动态] 异常: {e}", exc_info=True)

        # ---- 任务2：首页推荐 ----
        try:
            log.info("🏠 [首页推荐] 开始采集...")
            from homepage_feeder import collect_homepage
            await collect_homepage()
            log.info("🏠 [首页推荐] 采集完成")
        except Exception as e:
            log.error(f"🏠 [首页推荐] 异常: {e}", exc_info=True)

        # ---- 任务3：热门排行 ----
        try:
            log.info("🔥 [热门排行] 开始采集...")
            from popular_feeder import collect_popular
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, collect_popular)
            log.info("🔥 [热门排行] 采集完成")
        except Exception as e:
            log.error(f"🔥 [热门排行] 异常: {e}", exc_info=True)

        log.info("✅ 本轮采集完成")
        flush_logger("scheduler")
        log.info("========== 自动调度轮次结束 ==========")


# ========== 以下两个函数保持原样，不做任何逻辑修改 ==========

async def _ensure_dna():
    """检查 DNA 文件是否存在，不存在则自动重建
    每日 0 点自动触发重建
    """
    import os
    dna_path = os.path.join(os.path.dirname(__file__), "dna.json")
    
    now = datetime.now()
    should_rebuild = False
    
    if not os.path.exists(dna_path):
        log.warning("⚠️ dna.json 不存在，立即重建...")
        should_rebuild = True
    elif now.hour == 0 and now.minute < 5:
        # 每日 0:00-0:05 窗口重建
        log.info("🗓️ 每日 0 点 DNA 重建窗口")
        should_rebuild = True
    
    if should_rebuild:
        try:
            # 备份旧 DNA
            if os.path.exists(dna_path):
                bak_path = dna_path + ".bak"
                import shutil
                shutil.copy(dna_path, bak_path)
            
            # 执行 build_dna
            import build_dna
            dna = build_dna.build_dna()
            if dna is None:
                log.error("❌ build_dna 返回空，DNA 生成失败")
                return False
            log.info("✅ DNA 重建完成")
        except Exception as e:
            log.error(f"❌ DNA 重建异常: {e}")
            return False
    
    # 最终确认文件存在
    if not os.path.exists(dna_path):
        log.error("❌ dna.json 仍然不存在，调度器无法启动")
        return False
    
    return True


async def _check_scenes_full():
    """检查三大板块是否全部已满（每区 ≤20 条）
    
    三大板块映射：
    - 下饭 ← 下饭看
    - 知识 ← 专注学习 + 通勤听
    - 陪睡 ← 睡前看 + 背景音
    
    Returns:
        (all_full: bool, scene_counts: dict)
    """
    from store import get_scene_floating_counts
    MAX_PER_SCENE = 20
    counts = get_scene_floating_counts()
    full = {k: v >= MAX_PER_SCENE for k, v in counts.items()}
    all_full = all(full.values())
    return all_full, counts, full
