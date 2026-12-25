"""zcode hook -> 桌宠事件桥。zcode 每次触发 hook 事件时调用（注册见 hooks/hooks.json）。

用法:
  python pet_hook.py --event Stop [--sid <会话id>]   记录一个事件
  python pet_hook.py --ensure-running                 桌宠没在跑就后台拉起一个

事件往 ~/.zcode/pet/events.jsonl 追加一行 JSON，桌宠轮询该文件。
sid 标识"是哪个任务"（zcode 展开 ${CLAUDE_SESSION_ID} 模板/环境变量），
name 取会话所在项目目录名，桌宠气泡据此区分并行的多个任务。
"""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

PET_DIR = Path.home() / ".zcode" / "pet"
EVENTS_FILE = PET_DIR / "events.jsonl"
HEARTBEAT = PET_DIR / "heartbeat"
HEARTBEAT_STALE = 5.0  # 心跳超过这么多秒没更新，视为桌宠已不在


def session_id(arg_sid: str) -> str:
    """--sid 模板参数优先（安装时写入 ${CLAUDE_SESSION_ID}），缺省回退环境变量；
    模板未被展开（旧版 zcode 原样透传 "${...}"）视为拿不到。"""
    if arg_sid and not arg_sid.startswith("${"):
        return arg_sid
    return (os.environ.get("CLAUDE_SESSION_ID")
            or os.environ.get("ZCODE_SESSION_ID") or "")


def task_name() -> str:
    """项目目录名：多任务并行时区分"哪个任务在干活"。"""
    root = (os.environ.get("ZCODE_PROJECT_DIR")
            or os.environ.get("CLAUDE_PROJECT_DIR")
            or os.getcwd())
    return Path(root).name or "任务"


def append_event(path: Path, event: str, ts: float, sid: str = "", name: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps({"event": event, "ts": ts, "sid": sid, "name": name},
                           ensure_ascii=False) + "\n")


def pet_running(now: float = None) -> bool:
    """靠心跳文件判断桌宠是否在跑：pet.py 存活期间每 2 秒刷新它一次。"""
    now = time.time() if now is None else now
    try:
        return now - HEARTBEAT.stat().st_mtime < HEARTBEAT_STALE
    except OSError:
        return False


def ensure_running() -> bool:
    """桌宠没在跑就后台拉起一个，返回是否发起了启动。

    先写心跳再启动：两个会话同时启动时，后者看到新鲜心跳就不会再拉一个；
    启动失败的话心跳过期后，下次会话启动会重试。"""
    if pet_running():
        return False
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    PET_DIR.mkdir(parents=True, exist_ok=True)
    HEARTBEAT.touch()
    subprocess.Popen(
        [str(pythonw if pythonw.exists() else sys.executable),
         str(Path(__file__).with_name("pet.py"))],
        cwd=str(PET_DIR), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    return True


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="zcode hook -> 桌宠事件桥")
    ap.add_argument("--event", help="hook 事件名，记录到 events.jsonl")
    ap.add_argument("--sid", default="")
    ap.add_argument("--ensure-running", action="store_true", help="桌宠没在跑就后台拉起一个")
    a = ap.parse_args()
    if a.ensure_running:
        ensure_running()
    elif a.event:
        append_event(EVENTS_FILE, a.event, time.time(), session_id(a.sid), task_name())
