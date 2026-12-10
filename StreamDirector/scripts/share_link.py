"""다른 컴퓨터에서 링크 하나로 이 PC 의 AI 서버에 접속하게 해 주는 스크립트.

  .venv\\Scripts\\python scripts\\share_link.py

1) 접속 비밀 키를 새로 만든다 (실행할 때마다 바뀜)
2) 그 키를 걸고 AI 서버를 켠다 (치지직 수집 포함, .env 설정 그대로)
3) Cloudflare 무료 터널로 https 공개 주소를 만든다 (cloudflared.exe 가 없으면 tools/ 에 자동으로 받음)
4) 다른 컴퓨터에서 열 게임 링크를 출력한다:
   https://yncjin.github.io/AIProject/?server=xxxx.trycloudflare.com&key=비밀키

Ctrl+C 로 끄면 서버와 터널이 함께 꺼지고, 링크는 더 이상 동작하지 않는다.
링크에 비밀 키가 들어 있으므로 함께 플레이할 사람에게만 전달할 것 (방송 화면·채팅에 올리지 말 것).
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
CLOUDFLARED_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
GAME_URL = "https://yncjin.github.io/AIProject/"
TUNNEL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


def find_cloudflared() -> str:
    found = shutil.which("cloudflared")
    if found:
        return found
    exe = TOOLS / ("cloudflared.exe" if os.name == "nt" else "cloudflared")
    if exe.exists():
        return str(exe)
    if os.name != "nt":
        sys.exit("cloudflared 가 없습니다. https://developers.cloudflare.com/cloudflare-one/ 에서 설치하세요.")
    print("터널 프로그램(cloudflared)을 처음 한 번 내려받습니다 (약 60MB) ...")
    TOOLS.mkdir(exist_ok=True)
    tmp = exe.with_suffix(".download")
    urllib.request.urlretrieve(CLOUDFLARED_URL, tmp)
    tmp.replace(exe)
    return str(exe)


def port_in_use(port: int) -> bool:
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
        return True
    except Exception:
        return False


def wait_health(port: int, proc: subprocess.Popen, timeout: float = 120) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if proc.poll() is not None:
            sys.exit("AI 서버가 시작하지 못하고 꺼졌습니다. 위 로그를 확인하세요.")
        if port_in_use(port):
            return
        time.sleep(0.5)
    sys.exit("AI 서버가 제시간에 켜지지 않았습니다.")


def main() -> None:
    ap = argparse.ArgumentParser(description="다른 컴퓨터용 게임 접속 링크 만들기")
    ap.add_argument("--port", type=int, default=int(os.getenv("MCP_PORT", "8765")))
    ap.add_argument("--game-url", default=os.getenv("GAME_URL", GAME_URL))
    args = ap.parse_args()

    if port_in_use(args.port):
        sys.exit(f"{args.port}번 포트에 AI 서버가 이미 켜져 있습니다. 그 창을 Ctrl+C 로 끄고 다시 실행하세요.\n"
                 "(키 없이 켠 서버는 다른 컴퓨터에 공개하지 않습니다)")

    cloudflared = find_cloudflared()
    key = secrets.token_urlsafe(16)

    env = {**os.environ, "ACCESS_KEY": key, "MCP_PORT": str(args.port)}
    server = subprocess.Popen([sys.executable, "-m", "streamdirector.server"], cwd=ROOT, env=env)
    tunnel: subprocess.Popen | None = None
    try:
        print("AI 서버를 켜는 중 ...")
        wait_health(args.port, server)

        print("공개 주소(터널)를 만드는 중 ...")
        tunnel = subprocess.Popen([cloudflared, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{args.port}"],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                  errors="replace")
        public = None
        end = time.time() + 60
        assert tunnel.stdout is not None
        while time.time() < end and public is None:
            line = tunnel.stdout.readline()
            if not line and tunnel.poll() is not None:
                break
            m = TUNNEL_RE.search(line)
            if m:
                public = m.group(0)
        if public is None:
            sys.exit("터널 주소를 받지 못했습니다. 인터넷 연결을 확인하고 다시 실행하세요.")
        # 터널 로그는 계속 읽어서 버려야 cloudflared 가 멈추지 않는다
        threading.Thread(target=lambda: [None for _ in tunnel.stdout], daemon=True).start()

        host = public.removeprefix("https://")
        link = f"{args.game_url}?server={quote(host)}&key={quote(key)}"
        bar = "=" * 72
        print(f"\n{bar}\n 다른 컴퓨터에서 이 링크를 열면 이 PC 의 AI 서버에 연결됩니다:\n\n   {link}\n")
        print(" - 링크에 비밀 키가 들어 있습니다. 함께 플레이할 사람에게만 전달하세요.")
        print(" - 이 창을 닫거나 Ctrl+C 를 누르면 링크는 더 이상 동작하지 않습니다.")
        print(" - 이 PC 에서는 기존처럼 그냥 게임 주소를 열어도 됩니다 (키 필요 없음).")
        print(f"{bar}\n")

        while server.poll() is None and tunnel.poll() is None:
            time.sleep(1)
        print("AI 서버 또는 터널이 종료되었습니다.")
    except KeyboardInterrupt:
        print("\n종료합니다 ...")
    finally:
        for p in (tunnel, server):
            if p and p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    p.kill()


if __name__ == "__main__":
    main()
