"""读取本机网卡地址（不调用 PowerShell）

原理：直接调 Windows 的 GetAdaptersAddresses API（通过 ctypes），
      拿到所有网卡的 IPv6 地址，以及它是「DHCP 分配」「MAC 派生」还是「随机隐私地址」。

比调用 PowerShell 快 1000 倍左右（~1 毫秒 vs ~1-2 秒）。
非 Windows 平台会退回 socket.getaddrinfo。
"""

import ctypes
import socket
import sys
from ctypes import POINTER, Structure, byref, c_void_p, c_wchar_p, sizeof
from ctypes import wintypes

AF_INET6 = 23
AF_UNSPEC = 0

# GetAdaptersAddresses 的 Flags
GAA_FLAG_SKIP_ANYCAST = 0x0002
GAA_FLAG_SKIP_MULTICAST = 0x0004
GAA_FLAG_SKIP_DNS_SERVER = 0x0008

# IP_SUFFIX_ORIGIN
SUFFIX_OTHER = 0
SUFFIX_MANUAL = 1
SUFFIX_WELLKNOWN = 2
SUFFIX_DHCP = 3
SUFFIX_LINK = 4
SUFFIX_RANDOM = 5

SUFFIX_NAME = {
    0: "Other", 1: "Manual", 2: "WellKnown",
    3: "Dhcp", 4: "Link", 5: "Random",
}

# IP_DAD_STATE
DAD_INVALID = 0
DAD_TENTATIVE = 1
DAD_DUPLICATE = 2
DAD_DEPRECATED = 3
DAD_PREFERRED = 4


class SOCKADDR_IN6(Structure):
    _fields_ = [
        ("sin6_family", ctypes.c_ushort),
        ("sin6_port", ctypes.c_ushort),
        ("sin6_flowinfo", ctypes.c_ulong),
        ("sin6_addr", ctypes.c_ubyte * 16),
        ("sin6_scope_id", ctypes.c_ulong),
    ]


class SOCKET_ADDRESS(Structure):
    _fields_ = [("lpSockaddr", c_void_p), ("iSockaddrLength", ctypes.c_int)]


class IP_ADAPTER_UNICAST_ADDRESS(Structure):
    pass


IP_ADAPTER_UNICAST_ADDRESS._fields_ = [
    ("Length", ctypes.c_ulong),
    ("Flags", wintypes.DWORD),
    ("Next", POINTER(IP_ADAPTER_UNICAST_ADDRESS)),
    ("Address", SOCKET_ADDRESS),
    ("PrefixOrigin", ctypes.c_int),
    ("SuffixOrigin", ctypes.c_int),
    ("DadState", ctypes.c_int),
    ("ValidLifetime", ctypes.c_ulong),
    ("PreferredLifetime", ctypes.c_ulong),
    ("LeaseLifetime", ctypes.c_ulong),
    ("OnLinkPrefixLength", ctypes.c_ubyte),
]


class IP_ADAPTER_ADDRESSES(Structure):
    pass


IP_ADAPTER_ADDRESSES._fields_ = [
    ("Length", ctypes.c_ulong),
    ("IfIndex", wintypes.DWORD),
    ("Next", POINTER(IP_ADAPTER_ADDRESSES)),
    ("AdapterName", ctypes.c_char_p),
    ("FirstUnicastAddress", POINTER(IP_ADAPTER_UNICAST_ADDRESS)),
    ("FirstAnycastAddress", c_void_p),
    ("FirstMulticastAddress", c_void_p),
    ("FirstDnsServerAddress", c_void_p),
    ("DnsSuffix", c_wchar_p),
    ("Description", c_wchar_p),
    ("FriendlyName", c_wchar_p),
]


def _is_windows():
    return sys.platform.startswith("win")


def _ipv6_list_windows():
    """返回 [{addr, iface, suffix, suffix_name, dad_state, prefix_len}]"""
    flags = GAA_FLAG_SKIP_ANYCAST | GAA_FLAG_SKIP_MULTICAST | GAA_FLAG_SKIP_DNS_SERVER
    size = ctypes.c_ulong(64 * 1024)
    buf = ctypes.create_string_buffer(size.value)

    ret = ctypes.windll.iphlpapi.GetAdaptersAddresses(
        AF_UNSPEC, flags, None, buf, byref(size)
    )
    if ret != 0:
        # 缓冲区不够时按返回的 size 重试一次
        buf = ctypes.create_string_buffer(size.value)
        ret = ctypes.windll.iphlpapi.GetAdaptersAddresses(
            AF_UNSPEC, flags, None, buf, byref(size)
        )
        if ret != 0:
            raise OSError(f"GetAdaptersAddresses 失败: {ret}")

    out = []
    adapter = ctypes.cast(buf, POINTER(IP_ADAPTER_ADDRESSES))
    while adapter:
        a = adapter.contents
        iface = a.FriendlyName or ""
        ua = a.FirstUnicastAddress
        while ua:
            u = ua.contents
            sa = u.Address
            if sa.lpSockaddr and sa.iSockaddrLength >= sizeof(SOCKADDR_IN6):
                sock6 = ctypes.cast(sa.lpSockaddr, POINTER(SOCKADDR_IN6)).contents
                if sock6.sin6_family == AF_INET6:
                    raw = bytes(sock6.sin6_addr)
                    try:
                        addr = socket.inet_ntop(socket.AF_INET6, raw)
                    except OSError:
                        addr = ""
                    if addr:
                        out.append({
                            "addr": addr.split("%")[0],
                            "iface": iface,
                            "suffix": u.SuffixOrigin,
                            "suffix_name": SUFFIX_NAME.get(u.SuffixOrigin, "?"),
                            "dad_state": u.DadState,
                            "prefix_len": u.OnLinkPrefixLength,
                        })
            ua = u.Next
        adapter = a.Next
    return out


def _ipv6_list_socket():
    out = []
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET6)
    except OSError:
        return out
    for info in infos:
        addr = info[4][0].split("%")[0]
        if addr:
            out.append({
                "addr": addr, "iface": "", "suffix": SUFFIX_OTHER,
                "suffix_name": "?", "dad_state": DAD_PREFERRED, "prefix_len": 0,
            })
    return out


def ipv6_addresses():
    """所有网卡的 IPv6（含链路本地）"""
    if _is_windows():
        try:
            return _ipv6_list_windows()
        except Exception:
            pass
    return _ipv6_list_socket()


def _usable(item):
    addr = item["addr"].lower()
    if addr.startswith("fe80") or addr == "::" or addr == "::1":
        return False
    if item.get("dad_state") == DAD_DUPLICATE:
        return False
    return True


def global_ipv6(prefer_iface=None):
    """取本机对外的公网 IPv6；优先稳定的（DHCP / MAC 派生），避开会轮换的随机地址"""
    items = [x for x in ipv6_addresses() if _usable(x)]
    if not items:
        return None

    if prefer_iface:
        same = [x for x in items if x.get("iface") == prefer_iface]
        if same:
            items = same

    def rank(x):
        s = x["suffix"]
        if s in (SUFFIX_LINK, SUFFIX_DHCP):
            group = 0
        elif s == SUFFIX_MANUAL:
            group = 1
        elif s == SUFFIX_RANDOM:
            group = 2
        else:
            group = 3
        return (group, x.get("dad_state") != DAD_PREFERRED)

    items.sort(key=rank)
    return items[0]["addr"]


def describe():
    """带优先级的完整列表，给 net_info.py 用"""
    items = [x for x in ipv6_addresses() if _usable(x)]
    items.sort(key=lambda x: (
        0 if x["suffix"] in (SUFFIX_LINK, SUFFIX_DHCP) else
        1 if x["suffix"] == SUFFIX_MANUAL else
        2 if x["suffix"] == SUFFIX_RANDOM else 3,
        x["iface"],
    ))
    return items


if __name__ == "__main__":
    print("本机 IPv6 地址：")
    for i, x in enumerate(describe()):
        mark = "★" if i == 0 else " "
        print(f"  {mark} {x['addr']:<46} 网卡={x['iface']:<10} 来源={x['suffix_name']}")
    print()
    print("选定:", global_ipv6())
