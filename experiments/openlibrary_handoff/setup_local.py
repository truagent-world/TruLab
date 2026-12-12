"""One-time, interactive local environment setup; never calls a model.

Run in the user's terminal so the macOS administrator password is entered
directly into getpass, not in chat. Uses the platform's existing local cache.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

from maslab.runtime.environment import RunEnvironment
from .common import ROOT, write_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsh-source", type=Path,
                        default=Path.home() / ".local/share/truagent-runtime/lib/node_modules/@deepseek-ai/dsh",
                        help="已安装的 @deepseek-ai/dsh 包目录")
    parser.add_argument("--node-root", type=Path,
                        default=Path.home() / ".local/share/truagent-runtime/node-v24.22.3-darwin-arm64",
                        help="包含 bin/node 的本机 Node 安装目录")
    args = parser.parse_args()
    if sys.platform != "darwin":
        raise SystemExit("此一次性安装入口适用于当前 macOS 环境")
    if not sys.stdin.isatty():
        raise SystemExit("请在本机终端运行，以便安全输入管理员密码")
    destination = Path("/opt/deepseek-harness")
    source = args.dsh_source.expanduser().resolve()
    node_root = args.node_root.expanduser().resolve()
    meta = json.loads((source / "package.json").read_text())
    if meta["name"] != "@deepseek-ai/dsh" or not (node_root / "bin/node").is_file():
        raise SystemExit("缺少已安装并验证过的本地 dsh / Node 包")
    marker = destination / "maslab-install.json"
    if destination.exists() and not marker.is_file():
        raise SystemExit("目标位置已有其他安装，本脚本不会覆盖")
    print("将安装 dsh 到 /opt/deepseek-harness，并配置 TruAgent 的隔离账号管理程序。", flush=True)
    print("接下来请输入本机管理员密码，不会回显。不要将密码发送到聊天。", flush=True)
    print("沿用平台机制：管理员凭据仅保存在本机 state/admin-password，权限 0600。", flush=True)
    env = RunEnvironment(ROOT / "runs/OLHandoffEnv", ROOT / "state")
    env.ensure_admin()

    def sudo(*args):
        subprocess.run(["/usr/bin/sudo", "-A", "-k", "-p", "", *map(str, args)], check=True)

    if not marker.is_file():
        stage = Path("/opt") / (".deepseek-handoff-" + uuid4().hex[:10])
        sudo("/bin/mkdir", "-p", stage / "bin", stage / "lib")
        print("正在复制本地 dsh 和 Node（不下载、不读取模型 Key）……", flush=True)
        sudo("/bin/cp", "-cR", source, stage / "lib/dsh")
        sudo("/bin/cp", "-cR", node_root, stage / "node")
        payload = ROOT / "tmp/handoff-setup"
        payload.mkdir(parents=True, exist_ok=True)
        launcher = payload / "dsh"
        launcher.write_text('#!/bin/sh\nexec /opt/deepseek-harness/node/bin/node /opt/deepseek-harness/lib/dsh/lib/bin.js "$@"\n')
        launcher.chmod(0o755)
        write_json(payload / "install.json", {"package": meta["name"], "version": meta["version"],
                                               "source": str(source), "node": str(node_root)})
        sudo("/usr/bin/install", "-m", "755", launcher, stage / "bin/dsh")
        sudo("/usr/bin/install", "-m", "644", payload / "install.json", stage / "maslab-install.json")
        sudo("/usr/sbin/chown", "-R", "root:wheel", stage)
        sudo("/bin/chmod", "-R", "a+rX,go-w", stage)
        sudo("/bin/mv", stage, destination)
    os.environ["PATH"] = str(destination / "bin") + ":" + os.environ.get("PATH", "")
    subprocess.run([str(destination / "bin/dsh"), "--version"], check=True)
    from .run import runtime_preflight
    info = runtime_preflight()
    write_json(ROOT / "tmp/handoff-setup/ready.json", {"ready": True, "runtime": info})
    print("基础环境配置完成。此步骤未启动模型实验。可返回聊天继续。", flush=True)


if __name__ == "__main__":
    main()
