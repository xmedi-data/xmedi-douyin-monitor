#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抖音作品监控主程序。

用法：
    python monitor.py              # 持续运行，按配置间隔轮询
    python monitor.py --once       # 只跑一轮（适合 cron / 计划任务）
    python monitor.py --search 关键词     # 按关键词搜抖音用户，列出候选账号
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

import yaml

from notify import format_video_text, notify
from storage import Storage
from xmedi_client import XmediClient, XmediError

log = logging.getLogger("monitor")


def load_config(path: str) -> dict:
    cfg = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(cfg, dict) or not cfg.get("users"):
        raise SystemExit("配置文件缺少 users 列表，请参考 config.example.yaml")
    return cfg


def search_users(client: XmediClient, keyword: str) -> None:
    """按关键词搜抖音用户，列出候选的昵称和 sec_user_id，由人工挑选后填进配置。"""
    data, meta = client.search_users(keyword)
    items = data.get("items") or []
    if not items:
        print(f"没有搜到与「{keyword}」相关的抖音用户")
        return
    print(f"「{keyword}」搜索结果（cost_fen={meta.get('cost_fen')}）：")
    for i, it in enumerate(items, 1):
        follower = it.get("follower")
        follower_text = f"，粉丝 {follower}" if follower not in (None, "") else ""
        print(f"  {i:>2}. {it.get('nickname') or '(无昵称)'}{follower_text}")
        print(f"      sec_user_id = {it.get('sec_user_id') or it.get('id')}")
        if it.get("url"):
            print(f"      url         = {it.get('url')}")
    print("昵称可能重名，按粉丝数和主页链接确认目标后，把 sec_user_id 或 url 填入 config.yaml 的 users 列表。")


def user_identity(user: dict) -> tuple[str, str, str, str]:
    """返回 (sec_user_id, share_url, 去重标识, 展示名)。两个标识必须且只能填一个。"""
    sec_user_id = (user.get("sec_user_id") or "").strip()
    share_url = (user.get("share_url") or "").strip()
    if sec_user_id and share_url:
        raise XmediError("VALIDATION_ERROR", "sec_user_id 与 share_url 只能填一个")
    if not sec_user_id and not share_url:
        raise XmediError("VALIDATION_ERROR", "users 列表中缺少 sec_user_id 或 share_url")
    key = sec_user_id or share_url
    return sec_user_id, share_url, key, user.get("name") or key


# 每轮补互动数的上限：限制单轮额外调用量， backlog 会分摊到后续轮次
MAX_METRICS_PER_ROUND = 30


def check_user(client: XmediClient, storage: Storage, user: dict, cfg: dict) -> dict:
    """检查单个抖音号，返回 {new: 新作品数, cost: 本轮费用(分)}。余额不足时抛 XmediError 中断。

    处理顺序：先落库 → 再补互动数 → 最后通知。
    互动数补查覆盖所有 want_metrics=1 且尚未拿到的作品（含本轮新入库的和历史补查失败的），
    单次失败的作品不会永久缺失，下一轮会自动重试。"""
    sec_user_id, share_url, key, name = user_identity(user)
    data, meta = client.user_posts(sec_user_id=sec_user_id, share_url=share_url)
    cost = meta.get("cost_fen") or 0
    items = data.get("items") or []
    seen = storage.seen_keys(key)
    new_items = [it for it in items if storage.video_key(it) and storage.video_key(it) not in seen]

    fetch_metrics = cfg.get("fetch_metrics", False)
    notify_cfg = cfg.get("notify") or {}

    # 第一步：新作品先落库。此后任何环节出问题，作品都已在库里，不会丢。
    inserted_items = []
    for item in new_items:
        if storage.insert_video(key, item, want_metrics=fetch_metrics):
            inserted_items.append(item)

    if new_items:
        log.info("「%s」发现 %d 条新作品", name, len(new_items))
    else:
        log.info("「%s」无新作品（检查 %d 条）", name, len(items))

    # 第二步：补互动数。pending 含本轮新作品和历史补查失败的作品，失败的下轮再来。
    metrics_map: dict[str, dict] = {}
    if fetch_metrics:
        for aweme_id in storage.pending_metrics(key, limit=MAX_METRICS_PER_ROUND):
            try:
                metrics, m2 = client.video_metrics(aweme_id)
                cost += m2.get("cost_fen") or 0
                storage.update_metrics(key, aweme_id, metrics)
                metrics_map[aweme_id] = metrics
            except XmediError as exc:
                if exc.error_code == "INSUFFICIENT_BALANCE":
                    raise
                log.warning("获取作品互动数失败（%s），下轮自动补查：%s", exc.error_code, exc.message)

    # 第三步：通知。作品已落库，通知失败只影响提醒，不影响归档。
    for item in inserted_items:
        aweme_id = storage.video_key(item)
        metrics = metrics_map.get(aweme_id)
        title = f"抖音更新：{item.get('title') or '(无标题)'}"
        text = format_video_text(name, item, metrics)
        print("\n" + text + "\n")
        if notify_cfg:
            # notified=1 表示通知流程已执行；notify 内部失败只记日志不报错，不代表送达
            notify(notify_cfg, title, text)
            storage.mark_notified(key, aweme_id)
    return {"new": len(new_items), "cost": cost}


def run_once(client: XmediClient, storage: Storage, cfg: dict) -> dict:
    total = {"new": 0, "cost": 0, "errors": 0}
    for user in cfg["users"]:
        try:
            result = check_user(client, storage, user, cfg)
            total["new"] += result["new"]
            total["cost"] += result["cost"]
        except XmediError as exc:
            if exc.error_code == "INSUFFICIENT_BALANCE":
                log.error("余额不足，监控停止。请到 https://www.xmedi.cn/console 充值")
                raise SystemExit(2)
            total["errors"] += 1
            log.warning("「%s」检查失败（%s）：%s", user.get("name") or user.get("sec_user_id") or user.get("share_url"), exc.error_code, exc.message)
        except Exception as exc:  # noqa: BLE001 - 单账号失败不影响其他账号
            total["errors"] += 1
            log.exception("「%s」检查异常：%s", user.get("name") or user.get("sec_user_id") or user.get("share_url"), exc)
    return total


def main() -> None:
    parser = argparse.ArgumentParser(description="抖音作品监控（基于极媒数据 API）")
    parser.add_argument("--config", default="config.yaml", help="配置文件路径")
    parser.add_argument("--once", action="store_true", help="只跑一轮，适合 cron/计划任务")
    parser.add_argument("--search", metavar="关键词", help="按关键词搜抖音用户，列出候选 sec_user_id")
    parser.add_argument("--db", default="monitor.db", help="SQLite 数据库路径")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    client = XmediClient()
    if args.search:
        try:
            search_users(client, args.search)
        except XmediError as exc:
            sys.exit(f"查询失败（{exc.error_code}）：{exc.message}")
        return

    cfg = load_config(args.config)
    storage = Storage(args.db)
    interval = int(cfg.get("interval_minutes", 30)) * 60

    data, _ = client.balance()
    log.info("账户余额：%s 分", data.get("balance_fen", "未知"))

    if args.once:
        total = run_once(client, storage, cfg)
        log.info("本轮完成：新作品 %d 条，费用 %s 分，错误 %d 个", total["new"], total["cost"], total["errors"])
        return

    log.info("开始持续监控 %d 个抖音号，每 %d 分钟一轮", len(cfg["users"]), interval // 60)
    while True:
        total = run_once(client, storage, cfg)
        log.info("本轮完成：新作品 %d 条，费用 %s 分，错误 %d 个", total["new"], total["cost"], total["errors"])
        time.sleep(interval)


if __name__ == "__main__":
    main()
