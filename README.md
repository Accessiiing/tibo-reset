# Tibo Reset Radar''

监控 X 上 [@thsottiaux](https://x.com/thsottiaux) 的推文，**新推文正文出现 `reset` 就立刻提醒你**。

零第三方依赖（只用 Python 标准库），不需要 X 账号、不需要 Cookie、不需要 X API。

---

## 它已经解决了哪些坑

| 坑                                  | 处理方式                                       |
| ---------------------------------- | ------------------------------------------ |
| 历史推文里有大量含 `reset` 的内容（实测 **19 条**） | 首次运行只建基线，**不推送历史**，避免开场被轰炸                 |
| 同一条推文反复提醒                          | 按推文 ID 去重，一条永远只提醒一次                        |
| 转推/引用别人的含 reset 内容导致误报             | 默认只匹配 Tibo 自己写的正文（`MATCH_IN_QUOTED=False`） |
| RSS 源悄悄挂掉，你在不知情中漏掉通知               | 连续 3 次抓取失败 → 主动推送「监控源异常」                   |
| ntfy 的 HTTP header 不支持中文           | 自动走 RFC 2047 base64 编码                     |

---

## 一、本地跑起来

```bash
python tibo_reset_watch.py            # 检查一次
python tibo_reset_watch.py --dry-run  # 只看会匹配到什么，不推送
python tibo_reset_watch.py --test-notify  # 发一条测试通知，验证通道
python tibo_reset_watch.py --reset    # 清空去重状态重新来
```

第一次跑会输出 `RESULT:BASELINE_OK`，之后才会真正推送。

返回码：`0` 无新推文 / `1` 命中 reset / `2` 抓取失败 / `3` 脚本异常。

---

## 二、选推送渠道（电脑关机也能收到）

**关键前提**：电脑关机时，检测逻辑必须跑在云端。本地脚本和 Windows 计划任务在这一步全部出局，  
只有 GitHub Actions（第三节 B）能做到。所以推送渠道也必须选一个**手机能独立收到**的。

### 渠道对比

| 渠道           | 到达设备          | 实名要求                | 免费额度      | 备注                                |
| ------------ | ------------- | ------------------- | --------- | --------------------------------- |
| **Server酱**  | 微信服务号         | **免实名**（扫码即用）      | 每天 5 条    | 国内首选                              |
| PushPlus     | 微信公众号         | **强制实名 + 1 元认证费** | —         | 门槛高，不推荐                           |
| **Bark**     | iPhone        | 免实名                 | 无限制       | iOS 首选                            |
| **邮件**       | 任意邮箱          | 视邮箱而定               | 无         | 本机可靠；云端有被风控风险                     |
| Telegram     | 手机            | 免实名                 | 无         | 国内需代理                              |
| ntfy         | Android / iOS | 免实名                 | 无         | Android 依赖 Google FCM，国内 ROM 常收不到 |

> 建议：云端主渠道用 **Server酱**（免实名），本机保留**邮件 + 桌面**兜底。多个渠道可同时开，互为备份。
>
> Server酱 的「每天 5 条」对本场景绰绰有余 —— 多数日子 Tibo 一条含 reset 的推文都不发。
> 万一某天他集中讨论超出额度，当天余下的收不到，次日自动恢复，此时本机邮件/桌面会兜住。

### 怎么填

脚本顶部（或云端用 GitHub Secrets）填对应变量，**填了哪个就启用哪个，可以同时开多个**：

```python
SERVERCHAN_KEY = ""   # https://sct.ftqq.com/ 微信扫码登录后复制 SendKey（SCT 开头）
PUSHPLUS_TOKEN = ""   # https://www.pushplus.plus/ 微信扫码登录后复制 token
BARK_KEY       = ""   # iPhone 装 Bark App，App 首页显示的那串 key

SMTP_HOST = "smtp.qq.com"   # QQ 邮箱示例；Gmail 用 smtp.gmail.com
SMTP_PORT = 465
SMTP_USER = "xxx@qq.com"
SMTP_PASS = "授权码"        # 注意是 SMTP 授权码，不是邮箱登录密码
MAIL_TO   = "xxx@qq.com"

NTFY_TOPIC = "tibo-reset-demo"   # 默认已启用，手机装 ntfy 订阅同名 topic
```

配好后验证：

```bash
python tibo_reset_watch.py --test-notify
```

输出会逐行列明每个渠道是否成功，例如 `推送完成：2/2 个渠道成功`。

> ntfy 的 topic 名相当于密码，公共服务器上别用 `tibo-reset` 这种容易撞的名字。

### QQ 邮箱 SMTP：怎么拿那一串授权码

1. 浏览器打开 [mail.qq.com](https://mail.qq.com) 登录
2. 顶部「**设置**」→「**账号与安全**」
3. 找到 **POP3/IMAP/SMTP/Exchange/CardDAV服务** 那一栏，点「**开启**」
4. 按提示用**绑定的手机号**把指定内容发短信到指定号码，然后点「**我已发送**」
5. 页面弹出 **16 位授权码** —— **只显示一次**，立刻复制保存
6. 以后可在「设置 → 账号与安全 → 设备管理 → 授权码管理」里停用或重置

填进脚本的值：

| 参数 | 填什么 |
|---|---|
| `SMTP_HOST` | `smtp.qq.com`（脚本已默认填好） |
| `SMTP_PORT` | `465`（SSL，脚本已默认填好） |
| `SMTP_USER` | 完整 QQ 邮箱地址，如 `123456@qq.com` |
| `SMTP_PASS` | 上面那串 **16 位授权码**，**不是 QQ 密码** |
| `MAIL_TO` | 留空即可，默认发给自己 |

> 改 QQ 密码会让所有授权码**立即失效**，届时需要重新生成并更新。

### 让邮件也能即时到达

邮件最大短板是不够即时。QQ 邮箱自带「**微信提醒**」：在 QQ 邮箱网页版设置里找到它并扫码绑定，
新邮件会**直接推送到微信**。这样既保住邮件的可靠性，又拿到接近 App 推送的速度，不用额外装软件。

### 先试再写进文件

建议先临时验证，**避免授权码明文落盘**：

```bash
# Git Bash
SMTP_USER="123456@qq.com" SMTP_PASS="你的16位授权码" python tibo_reset_watch.py --test-notify
```

```powershell
# PowerShell
$env:SMTP_USER="123456@qq.com"; $env:SMTP_PASS="你的16位授权码"; python tibo_reset_watch.py --test-notify
```

看到 `邮件 -> 已发送`、邮箱里躺着一封标题带「**[测试]**」的通知邮件后，说明通道打通了。

想让本机长期免输入，把它们存成**用户环境变量**（**别写进脚本**——脚本是要跟着仓库上传的）：

```powershell
# PowerShell：永久生效，重开终端后直接 python tibo_reset_watch.py 即可
setx SMTP_USER "123456@qq.com"
setx SMTP_PASS "你的16位授权码"
```

撤销：Windows「系统属性 → 环境变量」里删掉这两项，或 `[Environment]::SetEnvironmentVariable("SMTP_PASS","","User")`。

> 环境变量存在注册表、仅当前用户可见；写进脚本一旦误传公开仓库就是直接泄露。

想临时关闭某个渠道，用环境变量即可：`ENABLE_NTFY=0`、`ENABLE_TOAST=0`。

> ⚠️ 部署到 GitHub Actions 时注意：runner 在美国，**直连 smtp.qq.com 有可能被风控拒绝**。
> 一旦云端发不出去（日志显示 `邮件 -> 失败`），就把主渠道换成微信（Server酱 / PushPlus），
> 邮件只留作本机兜底。

---

## 三、让它自动运行

三种方式，**推荐同时用本地 + 云端**（都有去重，不会重复推送）：

### A. Windows 计划任务（本地，每 5 分钟，关机即停）

以管理员身份在 PowerShell 里执行（路径按实际调整）：

```powershell
$py   = "C:\Users\user\.workbuddy\binaries\python\versions\3.13.12\python.exe"
$dir  = "C:\Users\user\tibo-reset-radar"
$task = "TiboResetRadar"

$action  = New-ScheduledTaskAction -Execute $py -Argument "tibo_reset_watch.py" -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Days 3650)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries -AllowStartIfOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 5)

Register-ScheduledTask -TaskName $task -Action $action -Trigger $trigger -Settings $settings -Force
```

删除：`Unregister-ScheduledTask -TaskName TiboResetRadar -Confirm:$false`

### B. GitHub Actions（云端 24/7，高发时段 15 分钟一次）★ 唯一能在关机时工作的方案

检测完全在云端跑，推送直达手机，电脑关不关机无所谓。

> **运行频率是怎么定的**（别随手改成 `*/10`）
>
> 私有仓库的 Actions 按整分钟计费，一次运行算 1 分钟，免费额度 2000 分钟/月。
> `*/10` 折算下来是 4320 分钟/月，会超额度；而且实测配置成 `*/10` 时 GitHub 把高频 cron
> 大幅稀释了——6.3 天只跑 27 次，真实间隔中位 **5.9 小时**、最长 **10.4 小时**。
> 堆频率换不来速度，所以现在按 Tibo 的发推规律分配额度：
>
> | 时段（UTC） | 时段（北京） | 频率 | 次数/天 | 说明 |
> |---|---|---|---|---|
> | 23:00–06:59 | 07:00–14:59 | 每 15 分钟 | 32 | 高发窗口，历史重置推文的 55% 落在这里 |
> | 07:00–22:59 | 15:00–次日 06:59 | 每小时 | 16 | 冷时段，靠 feed 补检也能兜住 |
>
> 合计 48 次/天 ≈ 1440 分钟/月，约占免费额度的 72%。
> 想做到 10 分钟级只有两条路：仓库转公开（公开仓库的 Actions 分钟数不计量），或在本地放一个触发器。

`repo/` 目录已经是**可直接上传的完整仓库结构**：

```
repo/
├── .github/workflows/watch.yml   # 云端定时任务（注意 .github 是隐藏目录）
├── tibo_reset_watch.py
├── state.json                    # 已带 90 条基线，防止首次运行把 19 条历史 reset 推文全推一遍
└── README.md
```

步骤：

1. GitHub 新建 **私有**仓库（选 Private：`state.json` 与推送密钥都敏感）
2. 把 `repo/` 里的文件按原结构全部上传
3. `Settings → Secrets and variables → Actions → New repository secret`。

   **如果主渠道用 QQ 邮箱，只需要加这两个**：

   | Name | Secret |
   |---|---|
   | `SMTP_USER` | 完整邮箱地址，如 `123456@qq.com` |
   | `SMTP_PASS` | 那串 16 位授权码 |

   `SMTP_HOST` / `SMTP_PORT` 脚本已默认 `smtp.qq.com` : `465`，不必加。

   要再叠加别的渠道才额外加：`SERVERCHAN_KEY`、`PUSHPLUS_TOKEN`、`BARK_KEY`、
   `NTFY_TOPIC`、`TG_BOT_TOKEN` + `TG_CHAT_ID`、`MAIL_TO`。
   未配置的渠道会自动跳过，不用留空占位。

   > Secrets 是加密存储的，日志里也不会打印，远比写进代码安全。

4. `Actions` 页 → 手动 `Run workflow` 一次，确认日志出现 `RESULT:BASELINE_OK` 或 `RESULT:NO_NEW`
5. 想确认推送渠道真的能收到，本地执行 `python tibo_reset_watch.py --test-notify`

### 在云端验证推送通道（推荐）

**注意**：绿色 Success 只代表脚本没崩，**不代表消息发出去了**。
如果没有新推文，脚本会直接静默结束，根本不会碰推送渠道——所以邮件到底通不通，得单独测。

`Actions` 页 → `Run workflow` 按钮 → 勾选 **`test_notify`** → 运行。
这一轮会跳过推文检查，直接向所有已配置渠道发一条标题带 `[测试]` 的消息。

看结果的两个地方：

- 运行日志里找 `[OK] 邮件 -> 已发送` 或 `[!!] 邮件 -> 失败: ...`
- 仓库里的 `watch.log`（Actions 会自动回写），搜 `推送完成`

若显示 `邮件 -> 失败` 且原因是连接超时或被拒，说明 GitHub 美国机器被 QQ 邮箱风控挡了，
此时把主渠道换成微信（Server酱 / PushPlus）即可，代码无需改动。

> 注意：GitHub 会**禁用 60 天无活动的仓库的定时任务**。每隔一两个月手动点一次 Run workflow，  
> 或让本地计划任务（方式 A）保持双保险——两边都有去重，不会重复推送。

### C. WorkBuddy 定时自动化（每小时）

适合希望提醒直接出现在 WorkBuddy 会话里的情况。粒度最粗（1 小时）。

---

## 四、可调的配置（脚本顶部）

```python
KEYWORD = "reset"           # 检测词，改成别的也行
MATCH_IN_QUOTED = False     # True = 连引用/转推内容也算
NTFY_TOPIC = "..."          # 手机推送 topic
ENABLE_TOAST = True         # Windows 桌面弹窗
FAIL_THRESHOLD = 3          # 连续失败几次后告警
RSS_SOURCES = [...]         # 数据源，可加备用源
```

---

## 五、数据源说明

> **2026-11-10 更新：原主源已失效，已整体换源。**

旧主源 `https://fxtwitter.com/thsottiaux/feed.xml` **已下线**，稳定返回 `404`，
监控因此连续失败 3 次后触发了「Tibo 监控源异常」告警。

同时确认（从国内网络实测）：
- `rsshub.app` 及 10 个公共实例的 twitter 路由统一返回 `503 Twitter API is not configured`
  —— RSSHub 抓推文必须配 X 官方 API Token，公益实例已不提供；
- `nitter.net` / `nitter.poast.org` / `xcancel.com` / `twiiit.com` 跳转到的镜像全部不可达；
- `x.com`、`cdn.syndication.twimg.com` 在国内直连下不通。

**当前数据源（所有源都抓，按推文 ID 合并去重）：**

| 地址 | 说明 | 现状（2026-12-26 实测） |
|---|---|---|
| `https://didreset.com/feed.xml` | 官方重置公告聚合，带推文 ID、原文和 x.com 链接；用 `include: codex` 滤掉 Claude / Grok 的公告 | **2026-12-12 起停更**，但仍返回 HTTP 200 + 76 条旧条目 |
| `https://tiboreset.com/feed.xml` | 专盯 Tibo 的重置日志（Atom） | 在更新 |

`https://toolsfordevs.app/feed.xml` 也已停服（HTTP 402 `DEPLOYMENT_DISABLED`），不再列入。

**口径在 2026-12-26 改过**：原先是「按顺序探测，取第一个成功的源」，现在改成**全部抓 + 按推文 ID 合并**。
原因是那次踩到的坑：didreset 停更后依然返回 200，旧逻辑认为源正常，永远轮不到备用源，
12-19、12-25 两次 reset 就静默漏掉了。现在日志里还会打印每个源的条数和最新条目时间，
某源最新条目比整体最新早超过 `SOURCE_STALE_HOURS`（默认 24 小时）会打一行「源滞后警告」。

**换源后必须重建一次基线**：不同源记录同一条推文可能用不同 ID，
不重建的话历史重置会被当成新推文一次性刷出来。
在 Actions 页面手动运行本 workflow 时，勾选 `reset_baseline` 即可（只记录、不推送）。

---

## 六、文件说明

```
tibo-reset-radar/
├── tibo_reset_watch.py      # 主脚本
├── state.json               # 去重状态（自动生成，别手动改）
├── watch.log                # 运行日志
├── .github/workflows/watch.yml  # 云端版本
└── README.md
```

