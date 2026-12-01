#!/usr/bin/env python3
"""生成 WireGuard 密钥与配置文件（方案 A：云服务器做 VPN 服务端）

用法：
    python gen-configs.py --endpoint 1.2.3.4
    python gen-configs.py --endpoint vpn.example.com --port 51820 --users 张工,李工,王工

生成到 out/ 目录：
    server-wg0.conf      云服务器的服务端配置
    pc-furnace.conf      工控机（烧结炉控制机）的客户端配置
    user-<名字>.conf     每个同事的客户端配置

依赖：cryptography（miniconda 自带）
"""

import argparse
import base64
import os
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")

# 网段规划
VPN_NET = "10.8.0"
SERVER_IP = f"{VPN_NET}.1"
PC_IP = f"{VPN_NET}.2"          # 工控机
USER_IP_START = 11              # 用户从 10.8.0.11 开始


def gen_keypair():
    priv = X25519PrivateKey.generate()
    priv_raw = priv.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub_raw = priv.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return base64.b64encode(priv_raw).decode(), base64.b64encode(pub_raw).decode()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint", required=True, help="云服务器的公网 IP 或域名")
    ap.add_argument("--port", type=int, default=51820)
    ap.add_argument("--users", default="user1,user2,user3", help="用户名字，逗号分隔")
    a = ap.parse_args()

    users = [u.strip() for u in a.users.split(",") if u.strip()]
    os.makedirs(OUT_DIR, exist_ok=True)

    srv_priv, srv_pub = gen_keypair()
    pc_priv, pc_pub = gen_keypair()
    user_keys = []
    for i, name in enumerate(users):
        priv, pub = gen_keypair()
        user_keys.append((name, f"{VPN_NET}.{USER_IP_START + i}", priv, pub))

    # ---- 服务端配置 ----
    lines = [
        "[Interface]",
        f"Address = {SERVER_IP}/24",
        f"ListenPort = {a.port}",
        f"PrivateKey = {srv_priv}",
        "",
        "# 工控机（烧结炉控制）",
        "[Peer]",
        f"# 工控机 {PC_IP}",
        f"PublicKey = {pc_pub}",
        f"AllowedIPs = {PC_IP}/32",
        "",
    ]
    for name, ip, _priv, pub in user_keys:
        lines += [
            f"# 用户 {name}",
            "[Peer]",
            f"PublicKey = {pub}",
            f"AllowedIPs = {ip}/32",
            "",
        ]
    server_conf = "\n".join(lines)

    # ---- 工控机配置 ----
    # 关键：AllowedIPs 只写 VPN 网段，不能写 0.0.0.0/0
    #       PersistentKeepalive 保活，防止车间 NAT 清掉映射
    pc_conf = f"""[Interface]
PrivateKey = {pc_priv}
Address = {PC_IP}/24
# 不要设 DNS，避免覆盖车间 DNS

[Peer]
PublicKey = {srv_pub}
Endpoint = {a.endpoint}:{a.port}
AllowedIPs = {VPN_NET}.0/24
PersistentKeepalive = 25
"""

    # ---- 用户配置 ----
    user_confs = {}
    for name, ip, priv, _pub in user_keys:
        user_confs[name] = f"""[Interface]
PrivateKey = {priv}
Address = {ip}/24
DNS = 223.5.5.5

[Peer]
PublicKey = {srv_pub}
Endpoint = {a.endpoint}:{a.port}
AllowedIPs = {VPN_NET}.0/24
PersistentKeepalive = 25
"""

    def write(name, content):
        path = os.path.join(OUT_DIR, name)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        print(f"  写入 {name}")

    print("生成配置：")
    write("server-wg0.conf", server_conf)
    write("pc-furnace.conf", pc_conf)
    for name, conf in user_confs.items():
        write(f"user-{name}.conf", conf)

    with open(os.path.join(OUT_DIR, "keys.txt"), "w", encoding="utf-8") as f:
        f.write(f"服务端  公钥 = {srv_pub}\n")
        f.write(f"工控机  公钥 = {pc_pub}\n")
        for name, ip, _p, pub in user_keys:
            f.write(f"{name:<8} {ip} 公钥 = {pub}\n")
    print("  写入 keys.txt")

    print()
    print(f"VPN 网段      : {VPN_NET}.0/24")
    print(f"服务端        : {SERVER_IP}  (UDP {a.port})")
    print(f"工控机        : {PC_IP}")
    for name, ip, _p, _pub in user_keys:
        print(f"用户 {name:<6}: {ip}")
    print()
    print("下一步见 README.md")


if __name__ == "__main__":
    sys.exit(main())
