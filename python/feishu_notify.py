#!/usr/bin/env python3
"""飞书消息推送（应用身份，不需要常驻机器人）

和 feishu_bot.py 的区别：
    feishu_bot.py    长连接机器人，负责【收】消息、回命令
    feishu_notify.py 只用应用凭证【发】消息，可以在 sinter_api 里直接调用

前提：飞书开放平台给应用开通
    im:message:send_as_bot   以机器人身份发消息
并重新发布版本。

用法：
    from feishu_notify import send_text, send_card
    send_text("ou_xxx", "你好", id_type="open_id")
"""

import json
import os
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CONF_FILE = os.path.join(HERE, "feishu.json")

_token_cache = {"token": "", "exp": 0.0}
_lock = threading.Lock()


def load_conf():
    try:
        with open(CONF_FILE, encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return {}


def tenant_token(force=False):
    """获取 tenant_access_token（缓存到过期前 5 分钟）"""
    with _lock:
        now = time.time()
        if not force and _token_cache["token"] and _token_cache["exp"] > now + 300:
            return _token_cache["token"]

        conf = load_conf()
        app_id = conf.get("app_id", "").strip()
        app_secret = conf.get("app_secret", "").strip()
        if not app_id or not app_secret:
            raise RuntimeError("feishu.json 缺少 app_id / app_secret")

        body = json.dumps({"app_id": app_id, "app_secret": app_secret}).encode()
        req = urllib.request.Request(
            "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
            data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            d = json.loads(r.read().decode())
        if d.get("code") != 0:
            raise RuntimeError(f"获取 token 失败: {d.get('code')} {d.get('msg')}")

        _token_cache["token"] = d["tenant_access_token"]
        _token_cache["exp"] = now + int(d.get("expire", 7200))
        return _token_cache["token"]


def _post_message(receive_id, msg_type, content_obj, id_type="open_id", retry=True):
    """发消息；token 失效时自动重取一次"""
    tok = tenant_token()
    body = json.dumps({
        "receive_id": receive_id,
        "msg_type": msg_type,
        "content": json.dumps(content_obj, ensure_ascii=False),
    }, ensure_ascii=False).encode()

    req = urllib.request.Request(
        f"https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type={id_type}",
        data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {tok}"})

    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            d = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            d = json.loads(raw)
        except Exception:
            raise RuntimeError(f"HTTP {e.code}: {raw[:200]}")

    if d.get("code") == 0:
        return True, d.get("data") or {}

    # token 过期 → 重试一次
    if retry and d.get("code") in (99991661, 99991663, 99991668):
        tenant_token(force=True)
        return _post_message(receive_id, msg_type, content_obj, id_type, retry=False)

    msg = d.get("msg") or ""
    if "scope" in msg or d.get("code") == 99991672:
        raise RuntimeError(
            "应用缺少发消息权限：请在开放平台开通 im:message:send_as_bot 并重新发布版本")
    raise RuntimeError(f"{d.get('code')}: {msg}")


def send_text(receive_id, text, id_type="open_id"):
    return _post_message(receive_id, "text", {"text": text}, id_type)


def send_card(receive_id, card, id_type="open_id"):
    return _post_message(receive_id, "interactive", card, id_type)


def card(title, template, fields, note=""):
    """构造一张简单卡片：title + 若干「名: 值」+ 备注"""
    els = [{
        "tag": "div",
        "fields": [{"is_short": True,
                    "text": {"tag": "lark_md", "content": f"**{k}**\n{v}"}}
                   for k, v in fields],
    }]
    if note:
        els += [{"tag": "hr"},
                {"tag": "note", "elements": [{"tag": "plain_text", "content": note}]}]
    return {
        "config": {"wide_screen_mode": True, "enable_forward": False},
        "header": {"title": {"tag": "plain_text", "content": title}, "template": template},
        "elements": els,
    }


def send_to_user(open_id, text=None, card_obj=None):
    """发给某个人（私聊）"""
    if not open_id:
        raise RuntimeError("缺少 open_id")
    if card_obj:
        return _post_message(open_id, "interactive", card_obj, "open_id")
    return _post_message(open_id, "text", {"text": text or ""}, "open_id")


def send_to_chat(chat_id, text=None, card_obj=None):
    """发到群"""
    if not chat_id:
        raise RuntimeError("缺少 chat_id")
    if card_obj:
        return _post_message(chat_id, "interactive", card_obj, "chat_id")
    return _post_message(chat_id, "text", {"text": text or ""}, "chat_id")


if __name__ == "__main__":
    import sys
    try:
        t = tenant_token()
        print("tenant_access_token 获取成功，长度:", len(t))
        print("app_id:", load_conf().get("app_id"))
    except Exception as e:  # noqa: BLE001
        print("失败:", e)
        sys.exit(1)
