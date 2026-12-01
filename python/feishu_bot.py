#!/usr/bin/env python3
"""飞书机器人（方案二：企业自建应用 + 长连接）

特点：
    - 用 WebSocket 长连接接收事件，**不需要公网 IP / 端口映射**
    - 群里 @机器人 或私聊发命令，机器人查本地系统并回复
    - 同时提供 /notify 接口，供 sinter_api.py 推送报警/事件

启动：
    python feishu_bot.py

前置：
    1. python/feishu.json 里填好 app_id / app_secret
    2. 飞书开放平台已开通「接收消息」事件，订阅方式选【长连接】
    3. 应用已发布，且机器人已加入群聊

命令：
    帮助            列出命令
    状态 / 温度      8 台炉概况
    3号 / 3号炉      单炉详情
    记录            最近烧结记录
    报警            当前报警情况
"""

import http.cookiejar
import json
import os
import sys

# 服务模式下 stdout 是管道，编码跟系统区域（GBK）走，
# 打印 ✔ / → 这类字符会 UnicodeEncodeError，导致日志丢行甚至任务中断。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
CONF_FILE = os.path.join(HERE, "feishu.json")
CONF = {}
API_BASE = "http://127.0.0.1:8010"     # 由 feishu.json 的 api_base 覆盖
NOTIFY_PORT = 8020

_cj = http.cookiejar.CookieJar()
_opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_cj))
_api_lock = threading.Lock()

try:
    import lark_oapi as lark
    from lark_oapi.api.im.v1 import (
        CreateMessageRequest,
        CreateMessageRequestBody,
        ReplyMessageRequest,
        ReplyMessageRequestBody,
    )
except ImportError:
    print("[错误] 缺少 lark-oapi，请执行：python -m pip install lark-oapi")
    sys.exit(1)


# ---------------------------------------------------------------- 配置

def load_conf():
    if not os.path.exists(CONF_FILE):
        return None
    try:
        with open(CONF_FILE, encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return None


# ---------------------------------------------------------------- 本地 API

def _login():
    """登录本地系统，拿到会话 Cookie"""
    user = CONF.get("api_username") or "admin"
    pw = CONF.get("api_password") or ""
    if not pw:
        print("[提示] feishu.json 里没配 api_password，查接口会被拒绝")
        return False
    body = json.dumps({"username": user, "password": pw}).encode()
    req = urllib.request.Request(API_BASE + "/api/auth/login", data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with _opener.open(req, timeout=8) as r:
            ok = r.status == 200
            print(f"[登录] {user} {'成功' if ok else '失败'}")
            return ok
    except Exception as e:  # noqa: BLE001
        print(f"[登录] 失败: {e}")
        return False


def api_get(path, timeout=8, retry=True):
    try:
        with _opener.open(API_BASE + path, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        if e.code == 401 and retry:
            with _api_lock:
                if _login():
                    return api_get(path, timeout, retry=False)
        return None
    except Exception:
        return None


def furnace_lines():
    d = api_get("/api/furnaces")
    if not d or not d.get("ok"):
        return "读取炉温失败（后端 8010 没响应？）"
    lines = []
    for f in d["furnaces"]:
        if f.get("online"):
            lines.append(f"{f.get('furnace', '?')}  {f['pv']:>7.1f}℃  {f.get('run_text', '')}")
        else:
            lines.append(f"{f.get('furnace', '?')}  离线")
    return "当前炉温：\n" + "\n".join(lines)


def one_furnace(n):
    d = api_get("/api/furnaces")
    if not d or not d.get("ok"):
        return "读取失败"
    for f in d["furnaces"]:
        if str(f.get("furnace", "")).startswith(f"{n}号"):
            if not f.get("online"):
                return f"{n} 号炉离线"
            parts = [
                f"{f.get('furnace')}（地址 {f['addr']}）",
                f"温度 PV：{f.get('pv')}℃",
                f"设定 SV：{f.get('sv')}℃",
            ]
            if f.get("mv") is not None:
                parts.append(f"输出 MV：{f['mv']}%")
            if f.get("step") is not None:
                parts.append(f"程序段：{f['step']}")
            parts.append(f"状态：{f.get('run_text', '-')}")
            return "\n".join(parts)
    return f"没有找到 {n} 号炉"


def recent_records(k=5):
    d = api_get("/api/records")
    if not d or not d.get("ok"):
        return "读取记录失败"
    recs = d.get("records", [])[:k]
    if not recs:
        return "还没有烧结记录"
    lines = []
    for r in recs:
        state = "记录中" if r.get("recording") else "已结束"
        lines.append(f"{r['furnace']}  {r['duration_min']} 分钟  {r['samples']} 点  {state}")
    return "最近烧结记录：\n" + "\n".join(lines)


def alarm_summary():
    d = api_get("/api/furnaces")
    if not d or not d.get("ok"):
        return "读取失败"
    hot = [f for f in d["furnaces"] if f.get("online") and f["pv"] >= 80]
    off = [f for f in d["furnaces"] if not f.get("online")]
    if not hot and not off:
        return "✅ 当前没有异常：全部在线，温度正常"
    out = []
    if hot:
        out.append("⚠ 高温：" + "，".join(f"{f.get('furnace')}={f['pv']}℃" for f in hot))
    if off:
        out.append("⚠ 离线：" + "，".join(f.get("furnace", "?") for f in off))
    return "\n".join(out)



# ---------------------------------------------------------------- 用户与烧结

USERS_FILE = os.path.join(HERE, "feishu_users.json")
_pending = {}          # open_id -> 待确认的烧结请求


def load_users():
    try:
        with open(USERS_FILE, encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return {}


def save_users(d):
    try:
        with open(USERS_FILE, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def user_name(open_id):
    return load_users().get(open_id, {}).get("name")


def bind_user(open_id, name):
    d = load_users()
    d[open_id] = {"name": name, "bound_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    save_users(d)


def api_post(path, body, timeout=30):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(API_BASE + path, data=data,
                                 headers={"Content-Type": "application/json"})
    try:
        with _opener.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        if e.code == 401:
            with _api_lock:
                if _login():
                    return api_post(path, body, timeout)
        try:
            return e.code, json.loads(e.read().decode())
        except Exception:
            return e.code, {"error": "unknown"}
    except Exception as e:  # noqa: BLE001
        return 0, {"error": str(e)}


def furnace_to_addr(n):
    m = api_get("/api/map") or {}
    return m.get("furnace_to_addr", {}).get(f"{n}号")


def cmd_sinter(text, open_id):
    """烧结 3号 25 2 700 240  →  起始 升温速率 目标 保温"""
    name = user_name(open_id)
    if not name:
        return "请先绑定身份，发送：我是 张三"

    parts = text.replace("，", " ").replace(",", " ").split()
    nums = [p for p in parts if any(ch.isdigit() for ch in p)]
    if len(nums) < 5:
        return ("格式不对。用法：\n"
                "烧结 3号 25 2 700 240\n"
                "依次是：炉号 起始温度 升温速率 目标温度 保温分钟")

    try:
        furnace = int("".join(ch for ch in nums[0] if ch.isdigit()))
        start, rate, target, hold = (float(x) for x in nums[1:5])
    except ValueError:
        return "数字解析失败，请检查格式"

    if not (1 <= furnace <= 8):
        return "炉号必须是 1-8"
    if rate <= 0:
        return "升温速率必须大于 0"

    addr = furnace_to_addr(furnace)
    if addr is None:
        return f"找不到 {furnace} 号炉的地址，请检查映射表"

    profile = [{"start": start, "rate": rate, "target": target, "hold": hold}]
    code, res = api_post("/api/tasks", {
        "furnace": f"{furnace}号",
        "addrs": [addr],
        "profile": profile,
        "operator": name,
        "operator_id": open_id,
    })
    if code != 201:
        return f"创建任务失败：{res.get('error') or res}"

    task = res["task"]
    minutes = (abs(target - start) / rate) + hold
    _pending[open_id] = {"task_id": task["id"], "furnace": furnace, "addr": addr}

    return (f"待确认：{furnace} 号炉（地址 {addr}）\n"
            f"  {start}℃ → {target}℃，{rate}℃/min\n"
            f"  保温 {hold} 分钟，合计约 {minutes:.0f} 分钟\n"
            f"  峰值 {target}℃\n\n"
            f"回复「确认」开始，或「取消」放弃")


def cmd_confirm(open_id):
    name = user_name(open_id) or "unknown"
    p = _pending.pop(open_id, None)
    if not p:
        return "没有待确认的烧结任务"

    tid, furnace, addr = p["task_id"], p["furnace"], p["addr"]

    code, res = api_post(f"/api/tasks/{tid}/upload", {"confirm": True, "execute": True})
    if code != 200 or not res.get("ok"):
        return f"下发失败：{res}"

    code, res = api_post(f"/api/tasks/{tid}/start", {"confirm": True, "execute": True})
    if code != 200 or not res.get("ok"):
        return f"启动失败：{res}"

    return (f"✅ 已启动：{furnace} 号炉（地址 {addr}）\n"
            f"任务 #{tid}，操作人：{name}")


def cmd_my_tasks(open_id):
    d = api_get(f"/api/tasks?operator_id={open_id}")
    if not d:
        return "查询失败"
    tasks = d.get("tasks", [])
    if not tasks:
        return "你还没有启动过烧结任务"
    lines = []
    for t in tasks[-10:][::-1]:
        lines.append(f"#{t['id']} {t.get('furnace')} {t.get('status')} "
                     f"峰值{t.get('peak_temp')}℃ {t.get('total_minutes')}分")
    return "你的任务：\n" + "\n".join(lines)


def cmd_all_tasks():
    d = api_get("/api/tasks")
    if not d:
        return "查询失败"
    tasks = d.get("tasks", [])
    if not tasks:
        return "还没有任务"
    lines = []
    for t in tasks[-15:][::-1]:
        lines.append(f"#{t['id']} {t.get('furnace')} {t.get('status')} "
                     f"{t.get('peak_temp')}℃  操作人:{t.get('operator', '?')}")
    return "全部任务（最近 15 条）：\n" + "\n".join(lines)


def cmd_task_detail(text):
    import re
    m = re.search(r"#?(\d+)", text)
    if not m:
        return "用法：任务 12"
    tid = m.group(1)
    t = api_get(f"/api/tasks/{tid}")
    if not t or "id" not in t:
        return f"没有找到任务 #{tid}"
    return (f"任务 #{t['id']}\n"
            f"炉子：{t.get('furnace')}（地址 {t.get('addr')}）\n"
            f"状态：{t.get('status')}\n"
            f"峰值：{t.get('peak_temp')}℃  合计 {t.get('total_minutes')} 分钟\n"
            f"操作人：{t.get('operator', '?')}\n"
            f"创建：{t.get('created_at')}")


HELP_TEXT = """可用命令：

【查询】
  状态 / 温度     8 台炉概况
  3号 / 3号炉     单炉详情
  记录            最近烧结记录
  报警            当前异常

【烧结】
  我是 张三                     绑定身份（首次必做）
  烧结 3号 25 2 700 240         炉号 起始 速率 目标 保温
  确认 / 取消
  我的任务                      查自己启动的
  全部任务                      查所有人
  任务 12                       看详情

【其他】
  帮助"""


def handle_text(text, open_id=None):
    t = (text or "").strip()
    low = t.lower()
    if not t:
        return None

    # 身份绑定
    if t.startswith("我是"):
        nickname = t[2:].strip()
        if not nickname:
            return "用法：我是 张三"
        if open_id:
            bind_user(open_id, nickname)
            return f"已绑定：{nickname}"
        return "无法识别你的飞书身份"

    # 烧结相关
    if t.startswith("烧结"):
        return cmd_sinter(t, open_id)
    if t in ("确认", "确定", "开始"):
        return cmd_confirm(open_id)
    if t in ("取消", "放弃"):
        _pending.pop(open_id, None)
        return "已取消"
    if t.startswith("我的任务") or t in ("我的", "我的烧结"):
        return cmd_my_tasks(open_id)
    if t.startswith("全部任务") or t in ("所有任务", "任务列表"):
        return cmd_all_tasks()
    if t.startswith("任务"):
        return cmd_task_detail(t)
    if "帮助" in t or low in ("help", "?"):
        return HELP_TEXT
    if "报警" in t or "异常" in t:
        return alarm_summary()
    if "记录" in t:
        return recent_records()
    if "状态" in t or "温度" in t:
        return furnace_lines()
    # 形如 3号 / 3号炉 / 3
    digits = "".join(ch for ch in t if ch.isdigit())
    if digits and ("号" in t or t.isdigit()):
        return one_furnace(digits)
    return None


# ---------------------------------------------------------------- 发送

class Feishu:
    def __init__(self, app_id, app_secret):
        self.client = lark.Client.builder().app_id(app_id).app_secret(app_secret).build()

    def send_text(self, receive_id, text, id_type="chat_id"):
        body = (
            CreateMessageRequestBody.builder()
            .receive_id(receive_id)
            .msg_type("text")
            .content(json.dumps({"text": text}, ensure_ascii=False))
            .build()
        )
        req = (
            CreateMessageRequest.builder()
            .receive_id_type(id_type)
            .request_body(body)
            .build()
        )
        resp = self.client.im.v1.message.create(req)
        if not resp.success():
            print(f"[飞书] 发送失败 code={resp.code} msg={resp.msg}")

    def send_card(self, receive_id, card, id_type="chat_id"):
        body = (
            CreateMessageRequestBody.builder()
            .receive_id(receive_id)
            .msg_type("interactive")
            .content(json.dumps(card, ensure_ascii=False))
            .build()
        )
        req = (
            CreateMessageRequest.builder()
            .receive_id_type(id_type)
            .request_body(body)
            .build()
        )
        resp = self.client.im.v1.message.create(req)
        if not resp.success():
            print(f"[飞书] 卡片发送失败 code={resp.code} msg={resp.msg}")

    def reply_text(self, message_id, text):
        body = (
            ReplyMessageRequestBody.builder()
            .msg_type("text")
            .content(json.dumps({"text": text}, ensure_ascii=False))
            .build()
        )
        req = ReplyMessageRequest.builder().message_id(message_id).request_body(body).build()
        resp = self.client.im.v1.message.reply(req)
        if not resp.success():
            print(f"[飞书] 回复失败 code={resp.code} msg={resp.msg}")


# ---------------------------------------------------------------- 事件

def build_handler(bot: Feishu, conf):
    allowed = set(conf.get("allowed_open_ids") or [])
    prefix = conf.get("reply_prefix", "")

    def do_message(data) -> None:
        try:
            msg = data.event.message
            if msg.message_type != "text":
                return
            if allowed and data.event.sender.sender_id.open_id not in allowed:
                print("[飞书] 忽略未授权用户")
                return
            print(f"[飞书] 收到消息 chat_id={msg.chat_id} "
                  f"open_id={data.event.sender.sender_id.open_id} 类型={msg.chat_type}")
            content = json.loads(msg.content or "{}")
            text = content.get("text", "")
            # 群里 @机器人 会带 @_user_1 之类，剥掉
            text = " ".join(w for w in text.split() if not w.startswith("@_user"))
            reply = handle_text(text, data.event.sender.sender_id.open_id)
            if reply is None:
                reply = "没看懂这个命令。\n\n" + HELP_TEXT
            bot.reply_text(msg.message_id, prefix + reply)
        except Exception as e:  # noqa: BLE001
            print(f"[飞书] 处理消息异常: {e}")

    return (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(do_message)
        .build()
    )


# ---------------------------------------------------------------- 对外推送接口

def build_notify_server(bot: Feishu, conf):
    default_chat = conf.get("default_chat_id", "")

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            if self.path != "/notify":
                self.send_response(404)
                self.end_headers()
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except Exception:
                body = {}

            chat = body.get("chat_id") or default_chat
            text = body.get("text")
            card = body.get("card")
            if chat and card:
                bot.send_card(chat, card)
            elif chat and text:
                bot.send_text(chat, text)

            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

    return ThreadingHTTPServer(("127.0.0.1", NOTIFY_PORT), H)


# ---------------------------------------------------------------- main

def main():
    conf = load_conf()
    if not conf:
        print(f"[提示] 没有配置文件：{CONF_FILE}")
        print("请复制 feishu.json.example 为 feishu.json 并填入 app_id / app_secret")
        return 1

    app_id = conf.get("app_id", "").strip()
    app_secret = conf.get("app_secret", "").strip()
    if not app_id or not app_secret:
        print("[提示] feishu.json 里 app_id / app_secret 还没填")
        return 1

    global API_BASE
    API_BASE = conf.get("api_base") or API_BASE
    CONF.update(conf)
    print(f"[飞书] 本地接口: {API_BASE}")
    _login()

    bot = Feishu(app_id, app_secret)

    # 本地推送接口
    srv = build_notify_server(bot, conf)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"[飞书] 推送接口已启动：http://127.0.0.1:{NOTIFY_PORT}/notify")

    handler = build_handler(bot, conf)
    ws = lark.ws.Client(
        app_id,
        app_secret,
        event_handler=handler,
        log_level=lark.LogLevel.INFO,
    )
    print("[飞书] 正在建立长连接（Ctrl+C 退出）…")
    try:
        ws.start()          # 阻塞，内部自动重连
    except KeyboardInterrupt:
        print("\n[飞书] 已停止")
    return 0


if __name__ == "__main__":
    sys.exit(main())
