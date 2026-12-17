# xmedi-douyin-monitor · 抖音作品监控

定时监控指定抖音号的作品更新，新作品自动归档到 SQLite，并可通过 Webhook、Server酱或邮件推送通知。

数据来自 [极媒数据](https://www.xmedi.cn) 开放 API（抖音数据接口）。

## 解决什么问题

- 需要持续跟踪一批抖音号（竞品、达人 KOL、客户账号）的发布动态，不想人工刷。
- 新作品需要落到自己的数据库里做归档，后续做数据分析或接入 AI 流程。
- 作品发布后想第一时间收到通知（Webhook / 微信 / 邮件）。

## 运行效果

第一轮监控「人民日报」的输出（截取一条，2026-12-17 真实运行）：

```
2026-12-17 13:15:32 INFO 「人民日报」发现 20 条新作品

抖音号「人民日报」发布新作品
标题：12月14日双子座流星雨将迎来极大。一起期待！
发布时间：2026-12-10T14:21:38Z
时长：30 秒
数据：播放 32936112 / 点赞 670718 / 分享 9804
链接：https://www.douyin.com/video/7717680362259746083
作品 ID：7717680362259746083

2026-12-17 13:16:21 INFO 本轮完成：新作品 20 条，错误 0 个
```

第二轮重复运行：已入库的作品不会重复归档、重复通知。

```
2026-12-17 13:16:24 INFO 「人民日报」无新作品（检查 20 条）
2026-12-17 13:16:24 INFO 本轮完成：新作品 0 条，错误 0 个
```

真实接口返回示例见 [examples/](examples/)。

## 支持平台

本仓库专注**抖音**。视频号作品监控见姊妹仓库 [xmedi-channels-monitor](https://github.com/xmedi-data/xmedi-channels-monitor)，公众号文章监控见 [xmedi-wechat-monitor](https://github.com/xmedi-data/xmedi-wechat-monitor)；小红书/快手/微博等平台数据接口见[极媒 API 目录](https://www.xmedi.cn/catalog)。

## 架构

```
cron/计划任务/常驻进程
        │
        ▼
   monitor.py ──► xmedi_client.py ──► 极媒 API（api.xmedi.cn）
        │                                    │
        ▼                                    │
   storage.py（SQLite 去重/归档）             │
        │                                    │
        ▼                                    │
   notify.py（Webhook / Server酱 / 邮件）◄───┘
```

每轮处理顺序：**先落库 → 再补互动数 → 最后通知**。新作品先写入 SQLite，之后任何环节出问题作品都不会丢；互动数获取失败的作品带 `want_metrics` 标记，下一轮自动补查，不会永久缺失；通知在归档之后执行，发送失败只影响当次提醒。

调用的极媒接口：

| 用途 | 接口 | 说明 |
| --- | --- | --- |
| 搜索用户 | `douyin.search.users` | 按关键词搜抖音号，返回候选 sec_user_id、昵称、粉丝数，首次配置时用 |
| 作品列表 | `douyin.users.posts` | 每轮监控调用；sec_user_id 与主页链接二选一 |
| 作品互动数 | `douyin.videos.metrics` | 可选，播放/点赞/分享/下载（`play_num`、`like_num` 等） |
| 余额查询 | `account.balance` | 启动时自检 |

## 安装

要求 Python 3.8+，仅一个依赖 PyYAML。

```bash
git clone https://github.com/xmedi-data/xmedi-douyin-monitor.git
cd xmedi-douyin-monitor
pip install -r requirements.txt
```

## 配置

1. 在 [xmedi.cn](https://www.xmedi.cn) 注册并创建 API Key（控制台：https://www.xmedi.cn/console）。
2. 设置环境变量（Key 不写入任何文件）：

```bash
# Windows PowerShell
$env:XMEDI_API_KEY = "xm_live_..."
# macOS / Linux
export XMEDI_API_KEY="xm_live_..."
```

3. 复制 `config.example.yaml` 为 `config.yaml`，填入要监控的抖音号。

每个账号支持两种标识，**二选一**（同时填会被拒绝）：

- `sec_user_id`：`MS4wLjABAAAA…` 开头的用户 ID
- `share_url`：主页链接 `https://www.douyin.com/user/MS4wLjABAAAA…`

不知道 sec_user_id？按昵称搜：

```bash
python monitor.py --search "抖音号昵称关键词"
```

会打印候选账号的昵称、粉丝数、sec_user_id 和主页链接。昵称可能重名，按粉丝数和链接确认目标后复制进 `config.yaml`。

## 运行

```bash
# 持续运行（按 config.yaml 的 interval_minutes 轮询，默认 30 分钟）
python monitor.py

# 只跑一轮（配合 cron / Windows 计划任务）
python monitor.py --once
```

## 定时运行

**Linux cron**（每 30 分钟）：

```
*/30 * * * * cd /opt/xmedi-douyin-monitor && XMEDI_API_KEY=xm_live_... /usr/bin/python3 monitor.py --once >> monitor.log 2>&1
```

注意：上面这种写法会把 Key 留在 crontab 文本里。生产环境建议把 `export XMEDI_API_KEY=...` 放进权限受限的 `.env` 或启动脚本（`chmod 600`），cron 里改为执行该脚本，不要直接把真实 Key 写进 crontab。

**Windows 计划任务**：程序 `python.exe`，参数 `monitor.py --once`，起始位置填仓库目录，触发器按需设置；在系统环境变量中配置 `XMEDI_API_KEY`。

## 错误处理与日志

- 单账号失败不影响其他账号，错误计数写入日志。
- 余额不足（`INSUFFICIENT_BALANCE`）时监控主动停止，避免无效轮询。
- 通知发送失败只记警告，不影响归档。`notified=1` 表示「通知流程已执行」，不代表消息一定送达；notify 内部只做一次尝试不自动重发。对送达有要求的业务请自接重试或消息队列。
- 所有作品落库前以 `aweme_id` 去重，重复轮询不会产生重复记录或重复通知。`aweme_id` 最长 19 位数字，超出 float64 / JS Number 安全整数范围，全程按字符串处理。
- 偶发网络错误（连接重置等）客户端自动重试一次；互动数仍失败的入库为待补状态，下一轮自动补查。

## 配置注意事项

- **账号标识确定后尽量不要换**：`sec_user_id` 和 `share_url` 在数据库里是不同的 `user_key` 命名空间。如果先用主页链接监控、后来改成 sec_user_id，同一账号的历史作品会被当成新作品重新入库、重新通知。建议一开始就用 `sec_user_id`。
- 接口返回里的 `id` 字段已标记废弃（官方说明 2027-01-31 起不再交付），与 `sec_user_id` / `aweme_id` 同值。本程序优先读 `sec_user_id` / `aweme_id`，`id` 仅作旧数据兜底；你自己写下游代码时也应读新字段。

## 使用限制

- 作品列表接口返回用户近期作品，监控粒度受轮询间隔影响，高频需求请调小 `interval_minutes`。接口调用量与价格以[官网文档](https://www.xmedi.cn/docs)为准。
- 仅采集公开内容，请遵守相关平台规则与法律法规。

## 相关链接

- 极媒数据官网：https://www.xmedi.cn
- API 文档：https://www.xmedi.cn/docs
- 抖音数据 API 介绍：https://www.xmedi.cn/catalog/douyin
- MCP / AI Agent 接入：https://github.com/xmedi-data/xmedi-mcp

## 许可证

MIT，见 [LICENSE](LICENSE)。
