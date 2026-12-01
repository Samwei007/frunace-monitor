#!/usr/bin/env python3
"""修改登录密码

用法：
    python set_password.py                      # 交互式输入
    python set_password.py --password 新密码
    python set_password.py --username admin --password 新密码

改完立即生效（新登录用新密码；已登录的会话不受影响）。
"""

import argparse
import getpass
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from sinter_api import AUTH_FILE, _hash_password, load_auth, save_json  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description="修改登录密码")
    ap.add_argument("--username", default=None, help="用户名，默认沿用现有账号")
    ap.add_argument("--password", default=None, help="新密码；不给则交互输入")
    a = ap.parse_args()

    rec = load_auth()
    if not rec:
        print("还没有账号，请先启动一次 sinter_api.py 生成默认账号")
        return 1

    username = a.username or rec.get("username", "admin")
    pw = a.password
    if not pw:
        pw1 = getpass.getpass("新密码: ")
        pw2 = getpass.getpass("再输一次: ")
        if pw1 != pw2:
            print("两次输入不一致")
            return 1
        pw = pw1

    if len(pw) < 8:
        print("密码太短，至少 8 位")
        return 1

    new = _hash_password(pw)
    new["username"] = username
    new["role"] = rec.get("role", "admin")
    new["created_at"] = rec.get("created_at")
    new["updated_at"] = __import__("datetime").datetime.now().isoformat(timespec="seconds")
    save_json(AUTH_FILE, new)

    print(f"已更新账号 {username} 的密码")
    print("注意：已登录的会话仍然有效，建议重启后端或让对方重新登录")
    return 0


if __name__ == "__main__":
    sys.exit(main())
