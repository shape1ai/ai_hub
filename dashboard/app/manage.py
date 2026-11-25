"""儀表板帳號管理（命令列）。第一個管理者帳號用這個建立，之後可在網頁「設定」頁管理。

用法（在主機上，透過 scripts/dashboard-add-user.ps1 呼叫）：
    python -m app.manage add-user <帳號> --role admin|viewer   # 密碼從標準輸入讀一行
    python -m app.manage list-users
"""

import argparse
import sys

from . import store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.manage")
    sub = parser.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add-user", help="新增帳號或重設既有帳號的密碼")
    add.add_argument("username")
    add.add_argument("--role", choices=sorted(store.ROLES), default="viewer")
    sub.add_parser("list-users", help="列出帳號")
    args = parser.parse_args(argv)

    store.init()
    if args.cmd == "list-users":
        for u in store.list_users():
            print(f"{u['username']}\t{u['role']}\t{u['created_at']}")
        return 0

    # Windows PowerShell 5.1 透過管線傳文字時會在最前面加上 BOM（﻿），要去掉
    password = sys.stdin.readline().lstrip("﻿").rstrip("\r\n")
    problem = store.password_problem(password)
    if problem:
        print(f"錯誤：{problem}", file=sys.stderr)
        return 2
    store.upsert_user(args.username.strip(), password, args.role)
    print(f"已設定帳號 {args.username.strip()}（{store.ROLES[args.role]}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
