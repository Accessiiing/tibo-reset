#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tibo Reset Radar
================
监控 @thsottiaux 的 X 推文，只要新推文正文里出现 "reset" 就立刻提醒。

设计要点：
  1. 零第三方依赖，只用 Python 标准库，任何 Python 3.8+ 都能跑。
  2. 去重：靠推文 ID 记录已处理过的推文，同一条永远不会提醒第二次。
  3. 基线：第一次运行只记录当前时间线，不推送历史推文（避免被历史含 reset 的推文轰炸）。
  4. 引用过滤：默认只匹配 Tibo 自己写的正文，不匹配他引用/转推的内容，避免误报。
  5. 失败告警：连续多次抓不到源，会主动推送"监控源异常"，防止静默失效。

用法：
  python tibo_reset_watch.py            # 正常运行（检查并推送）
  python tibo_reset_watch.py --dry-run  # 只看会匹配到什么，不推送、不写状态
  python tibo_reset_watch.py --reset    # 清空状态，重新建立基线
  python tibo_reset_watch.py --test-notify  # 发一条测试通知，验证推送通道
"""

import sys
import os
import re
import ssl
import json
import time
import html
import base64
import argparse
import subprocess
import urllib.request
import urllib.error
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

# ----------------------------------------------------------------------------
# 配置区：改这里就够了
# ----------------------------------------------------------------------------

RSS_SOURCES = [
    # 所有源都会抓，按推文 ID 合并去重（不再是「第一个成功就用谁」）。
    #
    # 为什么要改成并集：2026-12-12 起 didreset 的 feed 停更了，但依旧返回 200 + 旧的 76 条。
    # 旧逻辑「抓取不报错就算源正常」，于是永远读不到新内容，也永远不会轮到备用源，
    # 12-19 和 12-25 两次 reset 就这样静默漏掉。并集 + 新鲜度检查才防得住「活着但停更」。
    #
    # 为什么不是 fxtwitter / nitter / rsshub（2026-11 验证）：
    #   - fxtwitter 的 /<user>/feed.xml 端点已下线，稳定返回 404；
    #   - nitter 系公共镜像基本全挂；
    #   - RSSHub 公共实例抓推文必须配 X 官方 API Token，公益实例一律 "Twitter API is not configured"；
    #   - toolsfordevs.app 也已停服（HTTP 402 DEPLOYMENT_DISABLED，2026-12 确认）。
    # 所以抓「把官方重置公告转成 feed」的第三方追踪站。
    {
        "url": "https://didreset.com/feed.xml",
        # 这个源同时收录 Codex / Claude / Grok，只要 Codex 的，否则会推一堆 Claude 和 Grok 公告
        "include": r"\bcodex\b",
    },
    {
        "url": "https://tiboreset.com/feed.xml",
        "include": "",          # 专盯 Tibo 的重置日志；目前是唯一还在更新的
    },
]

HANDLE = "thsottiaux"          # 要监控的 X 账号
KEYWORD = "reset"              # 检测词（不区分大小写，子串匹配）
MATCH_IN_QUOTED = False        # True = 连他引用/转推的内容也算；False = 只看他自己写的正文

# 某个源的最新条目比「所有源里最新的那条」早超过这么多小时，就在日志里报警
# （只写日志 + 控制台，不推送：方糖免费额度一天只有 5 条，要留给 reset 本身）
SOURCE_STALE_HOURS = 24

# ----------------------------------------------------------------------------
# 推送渠道：填了哪个就用哪个，可以同时开多个（互为备份）
# 云端部署时用环境变量 / GitHub Secrets 覆盖，密钥不要硬编码进公开仓库
# ----------------------------------------------------------------------------

def _env(name, default=""):
    """读取环境变量，空值一律回退到默认值。

    这一步不能省：GitHub Actions 会把「未设置」的 Secret 注入成空字符串环境变量，
    若照单全收，SMTP_HOST / NTFY_SERVER / BARK_SERVER 会变成空字符串，
    导致渠道启用条件判定为假而静默失效（脚本照常退出 0，不报错，极难察觉）。
    """
    v = os.environ.get(name)
    return v if v else default

# 渠道 1：ntfy —— 全球通用、免费免注册。
#   注意：Android 端依赖 Google FCM，国内 ROM 大概率收不到；iOS 走 APNs 相对可靠。
#   公开仓库不能硬编码 topic：ntfy.sh 是公共服务器，谁都能往已知 topic 发消息。
#   所以默认不启用，必须在 Secrets / 环境变量里显式给 NTFY_TOPIC（随机串）才开。
ENABLE_NTFY = _env("ENABLE_NTFY", "1") != "0"
NTFY_SERVER = _env("NTFY_SERVER", "https://ntfy.sh")
NTFY_TOPIC = _env("NTFY_TOPIC", "")

# 渠道 2：Server酱 Turbo —— 微信服务号推送，免实名，国内首选
#   拿到 SendKey：https://sct.ftqq.com/ 微信扫码登录，进 sendkey 页面复制即可
#   免费额度：每天 5 条（对本场景够用，多数日子 Tibo 一条都不发）
SERVERCHAN_KEY = _env("SERVERCHAN_KEY", "")

# 渠道 3：PushPlus —— 微信公众号推送
#   ⚠️ 2024-08 起 PushPlus 强制要求实名，且实名需支付 1 元认证费。
#   不想实名就改用上面的 Server酱，效果一样但门槛低得多。
PUSHPLUS_TOKEN = _env("PUSHPLUS_TOKEN", "")

# 渠道 4：Bark —— iOS 专用，推送及时
#   iOS 装 Bark App，App 里显示的那串 key 填这里
BARK_KEY = _env("BARK_KEY", "")
BARK_SERVER = _env("BARK_SERVER", "https://api.day.app")

# 渠道 5：邮件 —— 通用兜底，任何邮箱都能收。QQ 邮箱默认已配好服务器和端口，
#   只需填 SMTP_USER（完整邮箱地址）和 SMTP_PASS（16 位授权码，不是 QQ 密码）。
#   MAIL_TO 留空则默认发给自己。
#   授权码获取：QQ 邮箱网页版 → 设置 → 账号 → 开启「IMAP/SMTP服务」→ 短信验证
SMTP_HOST = _env("SMTP_HOST", "smtp.qq.com")
SMTP_PORT = int(_env("SMTP_PORT", "465") or 465)
SMTP_USER = _env("SMTP_USER", "")
SMTP_PASS = _env("SMTP_PASS", "")
MAIL_TO = _env("MAIL_TO", "")

# 渠道 6：Telegram Bot —— 海外可用，国内需代理
TG_BOT_TOKEN = _env("TG_BOT_TOKEN", "")
TG_CHAT_ID = _env("TG_CHAT_ID", "")

# Windows 桌面通知（本机弹窗；失败会自动跳过，不影响主流程）
ENABLE_TOAST = _env("ENABLE_TOAST", "1") != "0"

# 连续失败多少次后推送"监控源异常"
FAIL_THRESHOLD = 3

NETWORK_TIMEOUT = 20           # 单次请求超时（秒）
MAX_SEEN = 500                 # 最多记住多少条已处理推文 ID

# ----------------------------------------------------------------------------

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(BASE_DIR, "state.json")
LOG_FILE = os.path.join(BASE_DIR, "watch.log")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


def log(msg):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = "[%s] %s" % (ts, msg)
    print(line)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


# ----------------------------------------------------------------------------
# 抓取与解析
# ----------------------------------------------------------------------------

def fetch(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/rss+xml, application/xml, text/xml, */*",
        "Accept-Language": "en-US,en;q=0.9",
    })
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=NETWORK_TIMEOUT, context=ctx) as resp:
        raw = resp.read()
    if not raw or len(raw) < 200:
        raise ValueError("响应内容过短，疑似空 feed (%d bytes)" % len(raw))
    return raw


def strip_html(text):
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def extract_tweet_id(link):
    """从各种形态的条目里抠出推文 ID。

    追踪站的写法不统一：x.com 是 /status/<id>，didreset 是 #event-<id>，
    tiboreset 是 /r/<id>。这三种里的数字都是同一条推文的 ID，
    统一抠出来才能保证「换源后同一条推文不会被重复推送」。
    """
    m = re.search(r"(?:/status/|#event-|/r/)(\d{8,})", link or "")
    return m.group(1) if m else None


def extract_tweet_url(text):
    m = re.search(r"https?://(?:www\.)?(?:x|twitter)\.com/[A-Za-z0-9_]+/status/\d{8,}", text or "")
    return m.group(0) if m else None


def _atom_child(el, name):
    """Atom 里取子节点文本，忽略命名空间前缀。"""
    for child in el:
        if child.tag == name or child.tag.endswith("}" + name):
            return (child.text or "").strip()
    return ""


def parse_feed(raw, source=None):
    """解析 feed，同时兼容 RSS 2.0(<item>) 和 Atom(<entry>)。"""
    root = ET.fromstring(raw)
    nodes = list(root.iter("item"))
    is_atom = False
    if not nodes:
        nodes = [e for e in root.iter() if e.tag.endswith("entry")]
        is_atom = True

    include = (source or {}).get("include") or ""
    items = []
    for it in nodes:
        if is_atom:
            link, cats = "", ""
            for child in it:
                tag = child.tag.split("}")[-1]
                if tag == "link":
                    if child.get("rel") in (None, "alternate") and child.get("href"):
                        link = child.get("href")
                    elif child.get("rel") == "alternate" and child.get("href"):
                        link = child.get("href")
                elif tag == "category":
                    cats += " " + (child.get("term") or "")
            title = strip_html(_atom_child(it, "title"))
            desc_raw = _atom_child(it, "summary") or _atom_child(it, "content")
            pub = _atom_child(it, "published") or _atom_child(it, "updated")
        else:
            def field(tag):
                el = it.find(tag)
                return (el.text or "").strip() if el is not None and el.text else ""
            link = field("link") or field("guid")
            title = strip_html(field("title"))
            desc_raw = field("description")
            pub = field("pubDate")
            cats = " ".join((c.text or "") for c in it.findall("category"))

        # 按源指定的规则过滤（例如 didreset 只看 Codex，滤掉 Claude / Grok）
        if include and not re.search(include, "%s %s %s" % (title, desc_raw, cats), re.I):
            continue

        # 正文优先：只取被引用内容(blockquote)之前的部分，避免转推他人内容造成误报
        if MATCH_IN_QUOTED:
            body_src = desc_raw
        else:
            body_src = desc_raw.split("<blockquote>")[0]
        body = strip_html(body_src)
        # 追踪站会在正文尾巴拼一句 "Original post: https://..."，推送里已经有链接了，去掉更清爽
        body = re.sub(r"\s*Original post:\s*\S+\s*$", "", body).strip()

        tid = extract_tweet_id(link) or extract_tweet_id(desc_raw) or link
        if not tid:
            continue

        # 推送里的「打开原推文」优先指向 x.com 原始推文，指向追踪站没有意义
        target = extract_tweet_url(desc_raw) or (link if "/status/" in (link or "") else "")
        # tiboreset 的正文只带 t.co 短链、条目链接是 tiboreset.com/r/<id>，
        # 但那个 <id> 就是推文 ID，可以直接拼回 x.com 原推地址
        if not target and tid.isdigit():
            target = "https://x.com/%s/status/%s" % (HANDLE, tid)

        items.append({
            "id": tid,
            "title": title,
            "body": body or title,
            "link": target or link,
            "pub": pub,
        })
    return items


def matches(item):
    hay = ("%s %s" % (item["title"], item["body"])).lower()
    return KEYWORD.lower() in hay


def parse_pub(text):
    """把 pubDate(RFC 822) / published(ISO 8601) 统一解析成 UTC datetime；解析不了返回 None。"""
    s = (text or "").strip()
    if not s:
        return None
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:
        return None


def collect():
    """所有源都抓，按推文 ID 合并去重。

    返回 (合并后的条目列表, 各源状态列表)。单个源挂了不影响其它源；
    只有全部源都失败时调用方才算「抓取失败」。
    """
    merged = {}
    status = []
    for src in RSS_SOURCES:
        src = src if isinstance(src, dict) else {"url": src}
        url = src["url"]
        try:
            raw = fetch(url)
            got = parse_feed(raw, src)
            if not got:
                raise ValueError("feed 解析后 0 条，源可能改版或过滤过严")
        except Exception as e:
            log("抓取失败: %s -> %s" % (url, e))
            status.append({"url": url, "ok": False, "err": str(e), "n": 0, "newest": None})
            continue

        times = [t for t in (parse_pub(it["pub"]) for it in got) if t]
        newest = max(times) if times else None
        status.append({"url": url, "ok": True, "err": "", "n": len(got), "newest": newest})
        log("抓取成功: %s (%d 条)" % (url, len(got)))
        for it in got:
            # setdefault：RSS_SOURCES 里排前面的源正文更干净（didreset 剥掉了 Original post），优先用它
            merged.setdefault(it["id"], it)
    return list(merged.values()), status


def report_sources(sources):
    """打印各源条数与最新时间；某个源明显落后于整体最新就在日志里报警。

    这一条正是 2026-12 那次漏推能提前暴露的地方：didreset 停更后仍返回 200，
    只有比较「最新条目时间」才看得出它已经不更新了。
    """
    known = [s["newest"] for s in sources if s["ok"] and s["newest"]]
    freshest = max(known) if known else None
    for s in sources:
        if not s["ok"]:
            continue
        newest = s["newest"]
        desc = newest.strftime("%m-%d %H:%M UTC") if newest else "未知"
        note = ""
        if freshest and newest:
            lag_h = (freshest - newest).total_seconds() / 3600.0
            if lag_h > SOURCE_STALE_HOURS:
                note = "  <-- 滞后 %.0f 小时" % lag_h
                log("源滞后警告: %s 最新条目停在 %s，比整体最新早 %.1f 小时，疑似停更；已由其他源兜底"
                    % (s["url"], desc, lag_h))
        log("源状态: %s -> %d 条，最新 %s%s" % (s["url"], s["n"], desc, note))


# ----------------------------------------------------------------------------
# 状态（去重）
# ----------------------------------------------------------------------------

def load_state():
    if not os.path.exists(STATE_FILE):
        return None
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def save_state(state):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATE_FILE)


# ----------------------------------------------------------------------------
# 通知渠道
# ----------------------------------------------------------------------------

def _hdr(value):
    """HTTP header 必须是 latin-1 可表示的；含中文时用 RFC 2047 base64 编码，ntfy 支持解析。"""
    try:
        value.encode("latin-1")
        return value
    except UnicodeEncodeError:
        return "=?utf-8?B?%s?=" % base64.b64encode(value.encode("utf-8")).decode("ascii")


def notify_ntfy(title, body, link):
    if not (ENABLE_NTFY and NTFY_TOPIC):
        return False, "ntfy 未启用"
    try:
        url = "%s/%s" % (NTFY_SERVER.rstrip("/"), NTFY_TOPIC)
        data = body.encode("utf-8")
        headers = {
            "Title": _hdr(title),
            "Priority": "high",
            "Tags": "rotating_light",
            "Content-Type": "text/plain; charset=utf-8",
        }
        if link:
            headers["Click"] = _hdr(link)
            headers["Actions"] = _hdr("view, 打开原推文, %s" % link)
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=NETWORK_TIMEOUT) as r:
            r.read()
        return True, "ntfy 已推送"
    except Exception as e:
        return False, "ntfy 失败: %s" % e


def notify_toast(title, body):
    if not ENABLE_TOAST or sys.platform != "win32":
        return False, "toast 未启用/非 Windows"
    ps = r"""
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$texts = $xml.GetElementsByTagName('text')
$texts.Item(0).AppendChild($xml.CreateTextNode($env:TOAST_T)) | Out-Null
$texts.Item(1).AppendChild($xml.CreateTextNode($env:TOAST_B)) | Out-Null
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Tibo Reset Radar').Show($toast)
"""
    env = dict(os.environ)
    env["TOAST_T"] = title[:120]
    env["TOAST_B"] = body[:200]
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps],
            env=env, capture_output=True, timeout=30,
        )
        if r.returncode == 0:
            return True, "桌面通知已弹出"
        return False, "toast 失败: %s" % (r.stderr.decode("utf-8", "ignore")[:120])
    except Exception as e:
        return False, "toast 异常: %s" % e


def _post_json(url, payload, headers=None):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    h = {"Content-Type": "application/json; charset=utf-8"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method="POST")
    with urllib.request.urlopen(req, timeout=NETWORK_TIMEOUT) as r:
        return r.read().decode("utf-8", "ignore")


def notify_serverchan(title, body, link):
    """Server酱 Turbo / Server酱³：微信服务号推送。

    两个必须处理的坑：
    1. Server酱³ 的 SendKey 以 sctp 开头时，域名不同（需从中取出 uid）。
    2. 额度用完、SendKey 错误时 HTTP 仍返回 200，真实结果藏在 JSON 的 code 里。
       不检查就会再次出现"日志显示成功、实际没收到"。
    """
    try:
        key = SERVERCHAN_KEY
        if key.startswith("sctp"):
            m = re.match(r"sctp(\d+)t", key)
            if not m:
                return False, "SendKey 格式异常（sctp 开头但取不到 uid）"
            url = "https://%s.push.ft07.com/send/%s.send" % (m.group(1), key)
        else:
            url = "https://sctapi.ftqq.com/%s.send" % key

        desp = body + ("\n\n[打开原推文](%s)" % link if link else "")
        # title 不能包含换行符
        clean_title = re.sub(r"\s+", " ", title).strip()[:32]
        data = urllib.parse.urlencode({"title": clean_title, "desp": desp}).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST")
        with urllib.request.urlopen(req, timeout=NETWORK_TIMEOUT) as r:
            raw = r.read().decode("utf-8", "ignore")

        try:
            resp = json.loads(raw)
        except ValueError:
            return False, "返回非 JSON: %s" % raw[:80]
        if isinstance(resp, dict) and resp.get("code") != 0:
            msg = resp.get("message") or raw[:80]
            hint = "（免费额度每天 5 条，可能已用尽）" if "额度" in str(msg) or "quota" in str(msg).lower() else ""
            return False, "失败: %s%s" % (msg, hint)
        return True, "已推送"
    except Exception as e:
        return False, "失败: %s" % e


def notify_pushplus(title, body, link):
    """PushPlus：微信公众号推送"""
    try:
        content = body.replace("\n", "<br>")
        if link:
            content += '<br><br><a href="%s">打开原推文</a>' % link
        _post_json("https://www.pushplus.plus/send", {
            "token": PUSHPLUS_TOKEN, "title": title,
            "content": content, "template": "html",
        })
        return True, "已推送"
    except Exception as e:
        return False, "失败: %s" % e


def notify_bark(title, body, link):
    """Bark：iOS 推送"""
    try:
        payload = {"title": title, "body": body, "group": "TiboReset", "level": "timeSensitive"}
        if link:
            payload["url"] = link
        _post_json("%s/%s" % (BARK_SERVER.rstrip("/"), BARK_KEY), payload)
        return True, "已推送"
    except Exception as e:
        return False, "失败: %s" % e


def notify_mail(title, body, link):
    """邮件：通用兜底渠道"""
    try:
        import smtplib
        from email.mime.text import MIMEText
        from email.utils import formatdate

        recipient = MAIL_TO or SMTP_USER
        text = body + ("\n\n" + link if link else "")
        msg = MIMEText(text, "plain", "utf-8")
        msg["Subject"] = title
        msg["From"] = SMTP_USER
        msg["To"] = recipient
        msg["Date"] = formatdate(localtime=True)

        if SMTP_PORT == 465:
            srv = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=NETWORK_TIMEOUT)
        else:
            srv = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=NETWORK_TIMEOUT)
            srv.starttls()
        try:
            srv.login(SMTP_USER, SMTP_PASS)
            srv.sendmail(SMTP_USER, [recipient], msg.as_string())
        finally:
            try:
                srv.quit()
            except Exception:
                pass
        return True, "已发送"
    except Exception as e:
        return False, "失败: %s" % e


def notify_telegram(title, body, link):
    """Telegram Bot"""
    try:
        text = "%s\n\n%s" % (title, body)
        if link:
            text += "\n\n%s" % link
        data = urllib.parse.urlencode({
            "chat_id": TG_CHAT_ID, "text": text,
            "disable_web_page_preview": "false",
        }).encode("utf-8")
        url = "https://api.telegram.org/bot%s/sendMessage" % TG_BOT_TOKEN
        req = urllib.request.Request(url, data=data, method="POST")
        with urllib.request.urlopen(req, timeout=NETWORK_TIMEOUT) as r:
            r.read()
        return True, "已推送"
    except Exception as e:
        return False, "失败: %s" % e


def _dispatch(title, body, link):
    """向所有已启用的渠道推送，返回 [(渠道名, 成功?, 说明), ...]"""
    out = []
    if ENABLE_NTFY and NTFY_TOPIC:
        out.append(("ntfy",) + notify_ntfy(title, body, link))
    if SERVERCHAN_KEY:
        out.append(("Server酱",) + notify_serverchan(title, body, link))
    if PUSHPLUS_TOKEN:
        out.append(("PushPlus",) + notify_pushplus(title, body, link))
    if BARK_KEY:
        out.append(("Bark",) + notify_bark(title, body, link))
    if SMTP_HOST and SMTP_USER and SMTP_PASS:
        out.append(("邮件",) + notify_mail(title, body, link))
    if TG_BOT_TOKEN and TG_CHAT_ID:
        out.append(("Telegram",) + notify_telegram(title, body, link))
    if ENABLE_TOAST and sys.platform == "win32":
        out.append(("桌面通知",) + notify_toast(title, body))
    return out


def alert(item=None, source_down=False, test=False):
    """统一的告警出口：控制台 + 所有已启用的推送渠道"""
    prefix = "[测试] " if test else ""
    if source_down:
        title = prefix + "Tibo 监控源异常"
        body = "已连续 %d 次抓不到 RSS，监控可能已失效，请检查网络或源地址。" % FAIL_THRESHOLD
        link = "https://x.com/%s" % HANDLE
    else:
        text = item["body"] or item["title"]
        title = prefix + "Tibo 提到 reset"
        body = (text[:300] + ("..." if len(text) > 300 else "")) + "\n" + (item["pub"] or "")
        link = item["link"]

    print("\n" + "=" * 62)
    print(">>> %s" % title)
    print(body)
    if link:
        print("链接: %s" % link)
    print("=" * 62 + "\n")

    results = _dispatch(title, body, link)
    if not results:
        log("警告：没有任何推送渠道被启用，本次告警只输出到了日志")
    for name, ok, msg in results:
        log("  [%s] %s -> %s" % ("OK" if ok else "!!", name, msg))
    ok_count = sum(1 for _, ok, _ in results if ok)
    log("推送完成：%d/%d 个渠道成功" % (ok_count, len(results)))
    return ok_count > 0


# ----------------------------------------------------------------------------
# 主流程
# ----------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只显示匹配结果，不推送也不写状态")
    ap.add_argument("--reset", action="store_true", help="清空去重状态，重新建立基线")
    ap.add_argument("--test-notify", action="store_true", help="发送一条测试通知")
    args = ap.parse_args()

    if args.test_notify:
        ok = alert({"id": "test", "title": "测试", "body": "这是一条来自 Tibo Reset Radar 的测试通知，收到说明推送通道正常。",
                    "link": "https://x.com/%s" % HANDLE, "pub": ""}, test=True)
        # 4 = 至少一个渠道推送失败。云端测试模式下据此让 workflow 显示红色，避免被绿色勾骗过。
        return 0 if ok else 4

    if args.reset and os.path.exists(STATE_FILE):
        os.remove(STATE_FILE)
        log("已清空状态文件，下次运行将重建基线")

    state = load_state()
    first_run = state is None
    if first_run:
        state = {"seen": [], "fail_streak": 0, "last_success": None, "created": time.time()}

    # seen 必须保持「从旧到新」的顺序，截断时才丢得掉真正最旧的记录。
    # 曾经这里用 set 去重导致顺序被破坏：list(set)[-N:] 截掉的是随机若干个，
    # 一旦把仍在 feed 里的 ID 丢掉，下次就会把老推文当成新的重复推送。
    seen_order = list(state.get("seen", []))
    seen = set(seen_order)

    # 所有源都抓、按推文 ID 合并（见 RSS_SOURCES 上方注释）
    items, sources = collect()
    ok_sources = [s for s in sources if s["ok"]]

    if not ok_sources:
        state["fail_streak"] = state.get("fail_streak", 0) + 1
        log("全部源失败 (连续 %d 次)" % state["fail_streak"])
        if not args.dry_run:
            save_state(state)
            if state["fail_streak"] >= FAIL_THRESHOLD:
                alert(source_down=True)
        print("RESULT:FETCH_FAILED streak=%d" % state["fail_streak"])
        return 2

    report_sources(sources)

    state["fail_streak"] = 0
    state["last_success"] = datetime.now(timezone.utc).isoformat()

    # 首次运行：建立基线，不推送
    if first_run:
        ids = [it["id"] for it in items]
        state["seen"] = ids[:MAX_SEEN]
        if not args.dry_run:
            save_state(state)
        hit_hist = sum(1 for it in items if matches(it))
        log("首次运行，已建立基线：记录 %d 条已知推文（其中 %d 条历史推文含 '%s'，不会被推送）"
            % (len(ids), hit_hist, KEYWORD))
        print("RESULT:BASELINE_OK items=%d historical_hits=%d" % (len(ids), hit_hist))
        return 0

    # 正常检查：只看新推文
    new_items = [it for it in items if it["id"] not in seen]
    hits = [it for it in new_items if matches(it)]

    if not new_items:
        log("无新推文（时间线最新 %d 条均已处理）" % len(items))
        print("RESULT:NO_NEW")
        return 0

    log("发现 %d 条新推文，其中 %d 条命中 '%s'" % (len(new_items), len(hits), KEYWORD))

    if args.dry_run:
        for it in new_items:
            flag = "[命中]" if matches(it) else "[  --]"
            print("%s %s | %s" % (flag, it["id"], (it["body"] or it["title"])[:120]))
        print("RESULT:DRY_RUN new=%d hits=%d" % (len(new_items), len(hits)))
        return 0

    for it in hits:
        alert(item=it)

    # 更新已处理集合（命中和未命中的都记，避免下次重复判断）
    for it in new_items:
        seen_order.append(it["id"])
        seen.add(it["id"])
    state["seen"] = seen_order[-MAX_SEEN:]
    save_state(state)

    if hits:
        print("RESULT:HIT count=%d" % len(hits))
        return 1
    print("RESULT:NO_HIT new=%d" % len(new_items))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        log("未捕获异常: %s" % e)
        print("RESULT:ERROR %s" % e)
        sys.exit(3)
