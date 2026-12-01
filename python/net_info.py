#!/usr/bin/env python3
"""查看本机当前可用于外网访问的 IPv6 地址

用法：
    python net_info.py
    python net_info.py --json
"""

import json
import sys


def global_ipv6():
    """返回 [(地址, 前缀长度, 接口, 后缀来源, 是否稳定)]"""
    try:
        import netinfo
        out = []
        for x in netinfo.describe():
            stable = x["suffix"] in (netinfo.SUFFIX_LINK, netinfo.SUFFIX_DHCP)
            out.append((x["addr"], x.get("prefix_len") or 64, x.get("iface") or "",
                        x.get("suffix_name") or "?", stable))
        return out
    except Exception:
        return []


def main():
    as_json = "--json" in sys.argv
    addrs = global_ipv6()

    if as_json:
        best = addrs[0][0] if addrs else None
        print(json.dumps({"ipv6": best, "all": [
            {"addr": a[0], "iface": a[2], "suffix": a[3], "stable": a[4]} for a in addrs
        ]}, ensure_ascii=False))
        return 0

    if not addrs:
        print("没有找到公网 IPv6 地址")
        print("可能原因：网络不支持 IPv6，或热点没有下发 IPv6")
        return 1

    print("可用的公网 IPv6：\n")
    for addr, plen, iface, suffix, stable in addrs:
        tag = "★ 推荐" if stable else "  临时（会变）"
        print(f"  {tag}  {addr}/{plen}")
        print(f"          接口 {iface}  来源 {suffix}")
        print(f"          访问 http://[{addr}]:8010")
        print()

    best = addrs[0][0]
    print("=" * 60)
    print(f"外网访问地址： http://[{best}]:8010")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
