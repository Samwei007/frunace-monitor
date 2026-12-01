#!/usr/bin/env bash
# WireGuard 服务端一键部署（Ubuntu 20.04/22.04、Debian 11/12）
#
# 用法（在云服务器上，用 root 或 sudo）：
#   1. 把 server-wg0.conf 上传到 /etc/wireguard/wg0.conf（脚本同目录也行）
#   2. sudo bash server-setup.sh
#
# 做的事：
#   - 安装 wireguard
#   - 开启 IPv4 转发（wg 内部互通需要）
#   - 安装并启动 wg-quick@wg0
#   - 放行 UDP 端口（ufw / firewalld / iptables 都兼容）

set -euo pipefail

WG_DIR="/etc/wireguard"
CONF_SRC="$(cd "$(dirname "$0")" && pwd)/server-wg0.conf"
PORT="51820"

echo "== 1) 安装 WireGuard =="
if command -v apt-get >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y wireguard iptables
elif command -v dnf >/dev/null 2>&1; then
  dnf install -y wireguard-tools
elif command -v yum >/dev/null 2>&1; then
  yum install -y epel-release && yum install -y wireguard-tools
else
  echo "不认识的包管理器，请手动安装 wireguard" >&2
  exit 1
fi

echo "== 2) 开启 IPv4 转发 =="
cat > /etc/sysctl.d/99-wireguard.conf <<'EOF'
net.ipv4.ip_forward = 1
EOF
sysctl --system >/dev/null

echo "== 3) 安装配置 =="
mkdir -p "$WG_DIR"
chmod 700 "$WG_DIR"

if [ ! -f "$CONF_SRC" ]; then
  echo "找不到 $CONF_SRC，请把 server-wg0.conf 放在脚本同目录" >&2
  exit 1
fi

if [ -f "$WG_DIR/wg0.conf" ]; then
  echo "已存在 $WG_DIR/wg0.conf，备份为 wg0.conf.bak.$(date +%s)"
  cp "$WG_DIR/wg0.conf" "$WG_DIR/wg0.conf.bak.$(date +%s)"
fi

cp "$CONF_SRC" "$WG_DIR/wg0.conf"
chmod 600 "$WG_DIR/wg0.conf"

echo "== 4) 放行 UDP $PORT =="
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow "$PORT"/udp || true
elif command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
  firewall-cmd --permanent --add-port="$PORT"/udp
  firewall-cmd --reload
else
  iptables -C INPUT -p udp --dport "$PORT" -j ACCEPT 2>/dev/null || \
    iptables -I INPUT -p udp --dport "$PORT" -j ACCEPT
  echo "已插入 iptables 规则（重启后失效，建议用 ufw/firewalld 或云安全组）"
fi

echo "== 5) 启动服务 =="
systemctl enable wg-quick@wg0
systemctl restart wg-quick@wg0
sleep 1
systemctl --no-pager --lines=0 status wg-quick@wg0 || true

echo
echo "== 6) 当前状态 =="
wg show || true

cat <<EOF

----------------------------------------------------------------
部署完成。还需要做两件事：

1. 在云厂商控制台的【安全组】里放行 UDP $PORT
   （这一步脚本做不了，必须去网页控制台点）

2. 确认公网 IP 和配置里的 Endpoint 一致：
   curl -s ifconfig.me ; echo

检查命令：
   wg show                       # 看 peer 是否握手成功
   ss -lunp | grep $PORT         # 看端口是否监听

----------------------------------------------------------------
EOF
