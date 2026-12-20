"""이 컴퓨터의 Codex(OpenAI): 찾기 · 로그인 상태 · 화면 없이 한 번 실행하기.

Claude Code 대신 Codex 로 논문을 읽게 할 때 쓴다 (설정의 '논문을 읽을 프로그램'). 사용량은 사용자의 ChatGPT 요금제에서
쓰이고, 이 프로그램은 로그인 정보를 다루지 않는다 (로그인은 Codex 가 한다).

Claude Code 와 다른 점: Codex 의 파일 도구는 컴퓨터마다 되기도 하고 막히기도 한다 (Windows 샌드박스). 그래서 파일 도구를
쓰지 않는다. 논문의 글을 지시문과 함께 표준 입력으로 주고, 정해 둔 JSON 형식(--output-schema)으로 답을 받는다.

맡길 때의 안전장치:
- 명령 실행 도구와 웹 검색을 끈다. 샌드박스는 읽기 전용이다.
- `--ignore-user-config` · `--ignore-rules`: 사용자의 Codex 설정(MCP 서버 · 훅 등)을 쓰지 않는다. 모델 이름만 따로 읽어 준다.
- `--ephemeral`: 대화 기록을 남기지 않는다.
- 답은 프로그램이 형식을 검사한 뒤에만 검토안 · 학습 자료가 된다.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

NAME = "Codex"
INSTALL_URL = "https://developers.openai.com/codex/cli"
MAX_INPUT = 1_000_000  # Codex 가 한 번에 받는 글자 수 한도(1,048,576)보다 조금 작게

# 끄는 기능: 명령 실행 · 앱 연결 · 다른 에이전트 · 브라우저 등. 이 버전에 없는 이름은 Codex 가 무시한다.
OFF = ("shell_tool", "unified_exec", "apps", "plugins", "multi_agent", "browser_use", "browser_use_external", "in_app_browser", "computer_use", "image_generation", "hooks", "goals")

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _newest(paths) -> str | None:
    files = [p for p in paths if p.is_file()]
    return str(max(files, key=lambda p: p.stat().st_mtime)) if files else None


def exe() -> str | None:
    """이 컴퓨터의 Codex 실행 파일. 데스크톱 앱 · npm · VS Code 확장이 설치한 것도 찾는다."""
    found = shutil.which("codex")
    if sys.platform != "win32":
        if found:
            return found
        fixed = ["/opt/homebrew/bin/codex", "/usr/local/bin/codex", "/Applications/Codex.app/Contents/Resources/codex", Path.home() / ".local" / "bin" / "codex"]
        for path in map(Path, fixed):
            if path.is_file():
                return str(path)
        return _newest(Path.home().glob(".vscode/extensions/openai.chatgpt-*/bin/*/codex"))
    if found and found.lower().endswith(".exe"):
        return found
    if found:  # npm 이 만든 codex.cmd: 그 뒤의 진짜 실행 파일을 쓴다 (cmd 를 거치면 인자의 따옴표가 깨질 수 있다)
        native = _newest((Path(found).parent / "node_modules" / "@openai").glob("**/vendor/*/codex/codex.exe"))
        if native:
            return native
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return (
        _newest((local / "OpenAI" / "Codex" / "bin").glob("*/codex.exe"))  # 데스크톱 앱 (폴더 이름은 판마다 다르다)
        or _newest([local / "Programs" / "OpenAI" / "Codex" / "bin" / "codex.exe"])
        or _newest(Path.home().glob(".vscode/extensions/openai.chatgpt-*/bin/*/codex.exe"))
        or found
    )


# ── 로그인 ────────────────────────────────────────────────────────────────

_auth_cache: tuple[float, dict] | None = None


def auth_status(refresh: bool = False) -> dict:
    """{"installed", "logged_in": bool | None, "email": "", "plan": "ChatGPT" | "API 키" | ""}. `codex login status` 가 알려 주는 것만 본다."""
    global _auth_cache
    now = time.monotonic()
    if _auth_cache and not refresh:
        age, data = now - _auth_cache[0], _auth_cache[1]
        if age < (30 if data.get("logged_in") else 4):
            return data
    path = exe()
    data = {"installed": bool(path), "logged_in": False if not path else None, "email": "", "plan": ""}
    if path:
        try:
            r = subprocess.run([path, "login", "status"], capture_output=True, stdin=subprocess.DEVNULL, timeout=25, creationflags=_NO_WINDOW)
            text = (r.stdout + b"\n" + r.stderr).decode("utf-8", errors="replace").lower()
            if "not logged in" in text:
                data["logged_in"] = False
            elif "logged in" in text:
                data["logged_in"] = True
                data["plan"] = "ChatGPT" if "chatgpt" in text else "API 키" if "api key" in text else ""
        except (OSError, subprocess.TimeoutExpired):
            pass
    _auth_cache = (now, data)
    return data


def forget_auth() -> None:
    global _auth_cache
    _auth_cache = None


def login_command() -> str:
    path = exe() or "codex"
    return f'"{path}" login' if " " in path else f"{path} login"


# ── 모델 ──────────────────────────────────────────────────────────────────


def normalize_model(value: str) -> str:
    """모델 이름을 다듬는다. 빈 값은 'Codex 에서 쓰는 모델 그대로'라는 뜻이다."""
    text = (value or "").strip()
    if text.lower() in ("", "default", "inherit"):
        return ""
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/\-]{0,79}", text) and not text.lower().startswith(("claude", "sonnet", "opus", "haiku")):
        return text
    raise ValueError(f"쓸 수 없는 모델 이름입니다: {value!r}. Codex 의 모델 이름을 적거나, 비워 두면 Codex 에서 쓰는 모델을 그대로 씁니다.")


def user_setting(key: str) -> str:
    """사용자의 Codex 설정(config.toml) 맨 위에 적힌 값 하나 (model · model_reasoning_effort). 없으면 빈 값."""
    try:
        text = (home() / "config.toml").read_text(encoding="utf-8-sig")
    except (OSError, ValueError):
        return ""
    top = re.split(r"(?m)^\s*\[", text, maxsplit=1)[0]  # 첫 표([...]) 앞까지가 맨 위 설정이다
    m = re.search(rf"(?m)^\s*{re.escape(key)}\s*=\s*[\"']([^\"'\n]+)[\"']", top)
    return m.group(1).strip() if m else ""


def model() -> str:
    """쓸 모델: Paper Wiki 설정 → 사용자의 Codex 설정 → (빈 값) Codex 의 기본 모델."""
    from . import config

    try:
        chosen = normalize_model(config.load().get("codex_model") or "")
    except ValueError:
        chosen = ""
    return chosen or user_setting("model")


# ── 실행 ──────────────────────────────────────────────────────────────────


def command(path: str, cwd: Path, schema: Path | None = None, images: list[Path] | tuple = (), effort: str = "") -> list[str]:
    args = [path, "exec", "--json", "-s", "read-only", "--ephemeral", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check", "-C", str(cwd)]
    for name in OFF:
        args += ["-c", f"features.{name}=false"]
    args += ["-c", "web_search=disabled"]
    if model():
        args += ["-m", model()]
    effort = effort or user_setting("model_reasoning_effort")  # 옮겨 적기만 하는 일에는 낮은 값을 준다
    if effort:
        args += ["-c", f"model_reasoning_effort={effort}"]
    if schema:
        args += ["--output-schema", str(schema)]
    args += [f"--image={p}" for p in images]
    return [*args, "-"]  # 지시문은 표준 입력으로 준다 (명령줄 길이 한도를 넘는다)


def parse_events(stdout: str) -> dict:
    """`codex exec --json` 이 한 줄에 하나씩 내놓는 사건에서 마지막 답과 오류를 뽑는다."""
    reply, error, failed, usage = "", "", False, {}
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        kind, item = event.get("type"), event.get("item") or {}
        if kind == "item.completed" and item.get("type") == "agent_message":
            reply = str(item.get("text") or "")
        elif kind == "error":
            error = str(event.get("message") or error)
        elif kind == "turn.failed":
            failed, error = True, str((event.get("error") or {}).get("message") or error)
        elif kind == "turn.completed":
            failed, usage = False, event.get("usage") or {}
    return {"reply": reply, "error": error, "failed": failed, "done": bool(usage), "usage": usage}


def schema_object(properties: dict) -> dict:
    """--output-schema 가 요구하는 꼴: 모든 항목이 필수이고 다른 항목은 없다."""
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}
