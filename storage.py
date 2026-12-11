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
    metrics_json TEXT,               -- douyin.videos.metrics 原始返回（可选）
    first_seen_at INTEGER NOT NULL,  -- 首次发现时间戳
    notified INTEGER NOT NULL DEFAULT 0,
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
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    @staticmethod
    def video_key(item: dict) -> str:
        """作品唯一键：aweme_id。最长 19 位数字，超出 float64 安全整数范围，
        必须全程按字符串处理，绝不能 int() 转数字后再转回。"""
        return str(item.get("id") or item.get("aweme_id") or "")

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
    ) -> bool:
        """归档新作品。已存在返回 False。"""
        import json

        key = self.video_key(item)
        if not key:
            return False
        try:
            self._conn.execute(
                """INSERT INTO videos
                   (user_key, aweme_id, title, video_json, metrics_json, first_seen_at)
                   VALUES (?,?,?,?,?,?)""",
                (
                    user_key,
                    key,
                    item.get("title") or "",
                    json.dumps(item, ensure_ascii=False),
                    json.dumps(metrics, ensure_ascii=False) if metrics else None,
                    int(time.time()),
                ),
            )
            self._conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False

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
