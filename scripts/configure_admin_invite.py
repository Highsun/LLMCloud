"""Install a fresh six-digit administrator invite in the private CPU service environment."""

import argparse
from getpass import getpass
import os
from pathlib import Path
import re
from secrets import token_hex
import sys
from tempfile import NamedTemporaryFile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=Path("/etc/llmcloud/cpu.env"))
    args = parser.parse_args()
    path = args.env_file
    if not sys.stdin.isatty():
        parser.error("Run this command in an interactive terminal.")
    if path.is_symlink() or not path.is_file():
        parser.error("The existing CPU service environment file is required.")

    code = getpass("请输入新的六位数字管理员注册码：")
    if not re.fullmatch(r"[0-9]{6}", code):
        parser.error("注册码须为六位数字。")
    lines = []
    for line in path.read_text(encoding="utf-8").splitlines():
        name, _, value = line.partition("=")
        if name.strip() == "COMPUTE_ADMIN_INVITE":
            if value.strip().strip("'\"").endswith(f":{code}"):
                parser.error("请使用与现有注册码不同的六位数字。")
        else:
            lines.append(line)
    lines.append(f"COMPUTE_ADMIN_INVITE={token_hex(16)}:{code}")

    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write("\n".join(lines) + "\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    print("管理员注册码已写入。重启 CPU API 后生效。")


if __name__ == "__main__":
    main()
