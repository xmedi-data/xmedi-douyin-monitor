#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SQLite 归档存储：去重 + 作品存档。零配置，单文件数据库。"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_key TEXT NOT NULL,          -- 监控配置里的用户标识（sec_user_id 或 share_url）
    aweme_id TEXT NOT NULL,          -- 作品唯一键：aweme_id（纯数字字符串，最长 19 位）
    title TEXT,
    video_json TEXT,                 -- users/posts 中该作品的原始返回
    metrics_json TEXT,               -- douyin.videos.metrics 原始返回；NULL 且 want_metrics=1 表示待补查
    want_metrics INTEGER NOT NULL DEFAULT 0,  -- 入库时是否开启了 fetch_metrics（区分「不需要」与「补查失败」）
    first_seen_at INTEGER NOT NULL,  -- 首次发现时间戳
    notified INTEGER NOT NULL DEFAULT 0,  -- 通知流程已执行（不代表送达，notify 失败不重发）
    UNIQUE(user_key, aweme_id)
);
CREATE INDEX IF NOT EXISTS idx_videos_user ON videos(user_key, first_seen_at);
"""


class Storage:
    def __init__(self, db_path: str | Path = "monitor.db") -> None:
        self.db_path = str(db_path)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        # 旧库（无 want_metrics 列）原地升级
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(videos)").fetchall()}
        if "want_metrics" not in cols:
            self._conn.execute("ALTER TABLE videos ADD COLUMN want_metrics INTEGER NOT NULL DEFAULT 0")
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    @staticmethod
    def video_key(item: dict) -> str:
        """作品唯一键：aweme_id。最长 19 位数字，超出 float64 / JS Number 安全整数范围。
        Python int 任意精度不会丢，但一旦经过 JavaScript 或浮点环节末位就会变，
        所以全程按字符串处理，不与数字类型互转。
        接口里的 id 是旧名字段，官方已标记 2027-01-31 起不再交付，
        这里优先读 aweme_id，id 仅作旧数据的兜底。"""
        return str(item.get("aweme_id") or item.get("id") or "")

    def seen_keys(self, user_key: str) -> set[str]:
        rows = self._conn.execute(
            "SELECT aweme_id FROM videos WHERE user_key = ?", (user_key,)
        ).fetchall()
        return {r["aweme_id"] for r in rows}

    def insert_video(
        self,
        user_key: str,
        item: dict,
        metrics: dict | None = None,
        want_metrics: bool = False,
    ) -> bool:
        """归档新作品。已存在返回 False。
        want_metrics 记录入库时是否开启了 fetch_metrics，为后续补查失败数据提供依据。"""
        import json

        key = self.video_key(item)
        if not key:
            return False
        try:
            self._conn.execute(
                """INSERT INTO videos
                   (user_key, aweme_id, title, video_json, metrics_json, want_metrics, first_seen_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (
                    user_key,
                    key,
                    item.get("title") or "",
                    json.dumps(item, ensure_ascii=False),
                    json.dumps(metrics, ensure_ascii=False) if metrics else None,
                    1 if want_metrics else 0,
                    int(time.time()),
                ),
            )
            self._conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    def pending_metrics(self, user_key: str, limit: int = 30) -> list[str]:
        """该用户下「开了互动数但没拿到」的作品 aweme_id 列表，用于下一轮补查。"""
        rows = self._conn.execute(
            """SELECT aweme_id FROM videos
               WHERE user_key = ? AND want_metrics = 1 AND metrics_json IS NULL
               ORDER BY first_seen_at LIMIT ?""",
            (user_key, limit),
        ).fetchall()
        return [r["aweme_id"] for r in rows]

    def update_metrics(self, user_key: str, aweme_id: str, metrics: dict) -> bool:
        """补写互动数。返回是否命中已归档的作品。"""
        import json

        cur = self._conn.execute(
            "UPDATE videos SET metrics_json = ? WHERE user_key = ? AND aweme_id = ?",
            (json.dumps(metrics, ensure_ascii=False), user_key, aweme_id),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def mark_notified(self, user_key: str, aweme_id: str) -> None:
        self._conn.execute(
            "UPDATE videos SET notified = 1 WHERE user_key = ? AND aweme_id = ?",
            (user_key, aweme_id),
        )
        self._conn.commit()

    def stats(self) -> dict:
        row = self._conn.execute(
            "SELECT COUNT(*) AS total, COUNT(DISTINCT user_key) AS users FROM videos"
        ).fetchone()
        return {"total_videos": row["total"], "users": row["users"]}
