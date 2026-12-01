#!/usr/bin/env python3
"""IPv6 动态域名（DDNS）更新

为什么需要：
    移动网络每次重连，IPv6 前缀（/64）会变，
    所以要把当前 IPv6 自动同步到一个固定域名。

支持两种免费服务：

    duckdns   —— 免费，不用买域名，注册即得 xxx.duckdns.org
    cloudflare—— 需要自己有一个域名（可托管在 Cloudflare）

配置：python/ddns.json
    {
      "provider": "duckdns",
      "duckdns": { "domain": "myshop", "token": "xxxx" },
      "interface": "WLAN"
    }

用法：
    python ddns.py                # 更新一次
    python ddns.py --dry-run      # 只显示要更新的地址
    python ddns.py --check        # 只看当前 IPv6

定时任务（每 5 分钟）：
    schtasks /create /tn "FurnaceDDNS" /tr "C:\\ProgramData\\miniconda3\\python.exe D:\\hukaijia\\code\\furnace\\python\\ddns.py" /sc minute /mo 5 /ru SYSTEM
"""

import argparse
import io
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

import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CONF_FILE = os.path.join(HERE, "ddns.json")
LOG_FILE = os.path.join(HERE, "..", "data", "ddns.log")


def log(msg):
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line)
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def global_ipv6(prefer_iface=None):
    """取当前公网 IPv6（优先稳定的非隐私地址）

    只调 Windows API（netinfo，约 2 毫秒），不启动 PowerShell。
    """
    try:
        import netinfo
        return netinfo.global_ipv6(prefer_iface)
    except Exception as e:  # noqa: BLE001
        log(f"读取网卡地址失败: {e}")
        return None


def update_duckdns(conf, ipv6):
    domain = conf.get("domain", "").strip()
    token = conf.get("token", "").strip()
    if not domain or not token:
        log("duckdns 配置不完整")
        return False
    url = (
        "https://www.duckdns.org/update?"
        + urllib.parse.urlencode({"domains": domain, "token": token, "ipv6": ipv6, "verbose": "true"})
    )
    try:
        body = urllib.request.urlopen(url, timeout=15).read().decode().strip()
    except Exception as e:  # noqa: BLE001
        log(f"duckdns 请求失败: {e}")
        return False
    ok = body.upper().startswith("OK")
    log(f"duckdns {domain} → {ipv6}  结果: {body[:80]}  {'✔' if ok else '✘'}")
    return ok


def update_cloudflare(conf, ipv6):
    token = conf.get("token", "").strip()
    zone = conf.get("zone", "").strip()        # 例如 example.com
    name = conf.get("record", "").strip()      # 例如 furnace
    if not (token and zone and name):
        log("cloudflare 配置不完整（需要 token / zone / record）")
        return False

    fqdn = name if name.endswith(zone) else f"{name}.{zone}"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def api(method, path, body=None):
        req = urllib.request.Request(
            "https://api.cloudflare.com/client/v4" + path,
            method=method,
            data=json.dumps(body).encode() if body else None,
            headers=headers,
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode())

    try:
        zones = api("GET", f"/zones?name={zone}")
        if not zones.get("result"):
            log(f"找不到 zone {zone}")
            return False
        zid = zones["result"][0]["id"]

        recs = api("GET", f"/zones/{zid}/dns_records?type=AAAA&name={fqdn}")
        if not recs.get("result"):
            log(f"没有 {fqdn} 的 AAAA 记录，请先在 Cloudflare 后台手动加一条")
            return False
        rid = recs["result"][0]["id"]

        res = api("PATCH", f"/zones/{zid}/dns_records/{rid}",
                  {"type": "AAAA", "name": fqdn, "content": ipv6, "ttl": 120, "proxied": False})
        ok = res.get("success", False)
        log(f"cloudflare {fqdn} → {ipv6}  {'✔' if ok else '✘ ' + str(res.get('errors'))}")
        return ok
    except Exception as e:  # noqa: BLE001
        log(f"cloudflare 请求失败: {e}")
        return False



def _http_form(url, data, timeout=15):
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/x-www-form-urlencoded",
        "User-Agent": "FurnaceDDNS/1.0 (python)",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def update_dnspod(conf, ipv6):
    """DNSPod（腾讯云）：支持一次更新多条子域名（@ / www / furnace ...）"""
    token = conf.get("token", "").strip()        # 格式 "ID,Token"
    domain = conf.get("domain", "").strip()      # 例如 matpilot.top
    subs = conf.get("sub_domains")
    if not subs:
        subs = [conf.get("sub_domain", "") or "@"]
    subs = [s for s in subs if s is not None]
    if not (token and domain):
        log("dnspod 配置不完整（需要 token 和 domain）")
        return False

    all_ok = True
    for sub in subs:
        base = {
            "login_token": token,
            "format": "json",
            "domain": domain,
            "sub_domain": sub,
        }
        try:
            lst = _http_form("https://dnsapi.cn/Record.List",
                             {**base, "record_type": "AAAA"})
            if str(lst.get("status", {}).get("code")) != "1":
                log(f"dnspod[{sub}] 查询失败: {lst.get('status', {}).get('message')}")
                all_ok = False
                continue
            records = lst.get("records") or []
            if not records:
                log(f"dnspod[{sub}] 没有 AAAA 记录，跳过")
                all_ok = False
                continue

            rec = records[0]
            if rec.get("value") == ipv6:
                log(f"dnspod[{sub}] 地址未变化（{ipv6}），跳过")
                continue

            res = _http_form("https://dnsapi.cn/Record.Modify", {
                **base,
                "record_id": rec["id"],
                "record_type": "AAAA",
                "record_line": rec.get("line") or "默认",
                "value": ipv6,
                "ttl": str(rec.get("ttl") or 600),   # 免费版最低 600，沿用原值最稳
            })
            ok = str(res.get("status", {}).get("code")) == "1"
            if not ok:
                all_ok = False
            log(f"dnspod[{sub}] → {ipv6}  {'✔' if ok else '✘ ' + str(res.get('status', {}).get('message'))}")
        except Exception as e:  # noqa: BLE001
            log(f"dnspod[{sub}] 请求失败: {e}")
            all_ok = False
    return all_ok


def update_feishu(conf, ipv6):
    """不用域名：把当前地址推到飞书群（需要 feishu_bot 在跑）"""
    port = conf.get("notify_port") or 8020
    url = conf.get("url_template") or f"http://[{ipv6}]:8010"
    text = (f"烧结炉监控外网地址已更新\n{url}\n"
            f"（IPv6 变化时自动推送）")
    data = json.dumps({"text": text}, ensure_ascii=False).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}/notify", data=data,
                                 headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=8).read()
        log(f"飞书推送完成: {url}")
        return True
    except Exception as e:  # noqa: BLE001
        log(f"飞书推送失败（机器人没启动？）: {e}")
        return False



# ---------------------------------------------------------------- 腾讯云 API v3（TC3 签名）

import hashlib
import hmac as _hmac
import datetime as _dt

TC_HOST = "dnspod.tencentcloudapi.com"
TC_SERVICE = "dnspod"
TC_VERSION = "2021-03-23"


def _tc3_headers(secret_id, secret_key, action, payload_obj):
    payload = json.dumps(payload_obj, separators=(",", ":"), ensure_ascii=False)
    ts = int(time.time())
    date = _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).strftime("%Y-%m-%d")

    ct = "application/json; charset=utf-8"
    canonical_headers = f"content-type:{ct}\nhost:{TC_HOST}\n"
    signed_headers = "content-type;host"
    hashed_payload = hashlib.sha256(payload.encode()).hexdigest()
    canonical_request = (
        f"POST\n/\n\n{canonical_headers}\n{signed_headers}\n{hashed_payload}"
    )

    scope = f"{date}/{TC_SERVICE}/tc3_request"
    string_to_sign = (
        f"TC3-HMAC-SHA256\n{ts}\n{scope}\n"
        f"{hashlib.sha256(canonical_request.encode()).hexdigest()}"
    )

    def _sign(key, msg):
        return _hmac.new(key, msg.encode(), hashlib.sha256).digest()

    k_date = _sign(("TC3" + secret_key).encode(), date)
    k_service = _sign(k_date, TC_SERVICE)
    k_signing = _sign(k_service, "tc3_request")
    signature = _hmac.new(k_signing, string_to_sign.encode(), hashlib.sha256).hexdigest()

    return {
        "Authorization": (
            f"TC3-HMAC-SHA256 Credential={secret_id}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        ),
        "Content-Type": ct,
        "Host": TC_HOST,
        "X-TC-Action": action,
        "X-TC-Version": TC_VERSION,
        "X-TC-Timestamp": str(ts),
    }, payload


def _tc3_call(secret_id, secret_key, action, payload_obj):
    headers, payload = _tc3_headers(secret_id, secret_key, action, payload_obj)
    req = urllib.request.Request(f"https://{TC_HOST}/", data=payload.encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read().decode())
    resp = data.get("Response", {})
    if "Error" in resp:
        raise RuntimeError(f"{resp['Error'].get('Code')}: {resp['Error'].get('Message')}")
    return resp


def update_tencentcloud(conf, ipv6):
    """用腾讯云 API 密钥（SecretId/SecretKey）更新 DNSPod 记录"""
    sid = conf.get("secret_id", "").strip()
    skey = conf.get("secret_key", "").strip()
    domain = conf.get("domain", "").strip()
    subs = conf.get("sub_domains") or [conf.get("sub_domain", "") or "@"]
    if not (sid and skey and domain):
        log("腾讯云密钥配置不完整（需要 secret_id / secret_key / domain）")
        return False

    all_ok = True
    for sub in subs:
        try:
            res = _tc3_call(sid, skey, "DescribeRecordList", {
                "Domain": domain,
                "Subdomain": sub,
                "RecordType": "AAAA",
            })
            records = res.get("RecordList") or []
            if not records:
                log(f"腾讯云[{sub}] 没有 AAAA 记录，跳过")
                all_ok = False
                continue

            rec = records[0]
            if rec.get("Value") == ipv6:
                log(f"腾讯云[{sub}] 地址未变化（{ipv6}），跳过")
                continue

            _tc3_call(sid, skey, "ModifyRecord", {
                "Domain": domain,
                "RecordId": rec["RecordId"],
                "RecordType": "AAAA",
                "RecordLine": rec.get("Line") or "默认",
                "Value": ipv6,
                "TTL": int(rec.get("TTL") or 600),
            })
            log(f"腾讯云[{sub}] → {ipv6}  ✔")
        except Exception as e:  # noqa: BLE001
            log(f"腾讯云[{sub}] 更新失败: {e}")
            all_ok = False
    return all_ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()

    if not os.path.exists(CONF_FILE):
        print(f"没有配置文件 {CONF_FILE}")
        print("请复制 ddns.json.example 并填写")
        return 1

    with io.open(CONF_FILE, encoding="utf-8-sig") as f:
        conf = json.load(f)

    iface = conf.get("interface") or None
    ipv6 = global_ipv6(iface)
    if not ipv6:
        log("没有可用的公网 IPv6")
        return 1

    if a.check:
        print(f"当前 IPv6: {ipv6}")
        return 0
    if a.dry_run:
        print(f"[dry-run] 将把 {conf.get('provider')} 更新为 {ipv6}")
        return 0

    provider = (conf.get("provider") or "").lower()
    if provider == "duckdns":
        ok = update_duckdns(conf.get("duckdns", {}), ipv6)
    elif provider == "cloudflare":
        ok = update_cloudflare(conf.get("cloudflare", {}), ipv6)
    elif provider == "dnspod":
        d = conf.get("dnspod", {})
        if d.get("secret_id"):
            ok = update_tencentcloud(d, ipv6)
        else:
            ok = update_dnspod(d, ipv6)
    elif provider == "feishu":
        ok = update_feishu(conf.get("feishu", {}), ipv6)
    else:
        log(f"不支持的 provider: {provider}")
        return 1
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
