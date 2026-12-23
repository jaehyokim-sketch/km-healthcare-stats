# -*- coding: utf-8 -*-
"""
update_hira_key.py — 공공데이터포털(data.go.kr) HIRA 인증키를 이 PC에 등록·교체한다(Windows).

키는 화면에 표시되지 않는 입력란으로만 받고, 어디에도 출력하지 않는다. 채팅·문서·커밋에 키를 붙이지 않는다.

하는 일
  1. 새 키를 입력받아(입력 내용 비표시) 형식을 확인하고 HIRA 질병정보 API로 실제 동작을 확인한다.
  2. 사용자 환경변수 HIRA_API_KEY에 저장한다(새로 여는 프로그램부터 적용).
  3. Antigravity(~/.gemini/config/mcp_config.json) hira-health의 HIRA_API_KEY 값을 새 키로 바꾼다.
  4. Claude Code(~/.claude.json) hira-health가 키를 직접 갖고 있으면 ${HIRA_API_KEY} 참조로 다시 등록한다.
  5. 이전 키가 막혔는지(재발급으로 폐기됐는지) 확인한다.

사용법
  python update_hira_key.py           # 새 키 등록
  python update_hira_key.py --check   # 입력 없이 현재 키·설정 상태만 점검
  python update_hira_key.py --force   # 새 키가 아직 '등록되지 않음'이어도 저장(발급 직후 반영 대기 중일 때)

끝나면 Claude Code와 Antigravity를 다시 시작한다.
"""
import argparse
import ctypes
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import time
import winreg

import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ENV_NAME = "HIRA_API_KEY"
CHECK_URL = "https://apis.data.go.kr/B551182/diseaseInfoService1/getDissNameCodeList1"
CHECK_QUERY = "&sickType=1&medTp=1&diseaseType=SICK_CD&searchText=G44&numOfRows=1&pageNo=1&_type=json"
TIMEOUT = (10, 45)
ANTIGRAVITY_CONFIG = os.path.expanduser(r"~\.gemini\config\mcp_config.json")
CLAUDE_CONFIG = os.path.expanduser(r"~\.claude.json")
SERVER_NAME = "hira-health"
REFERENCE = "${" + ENV_NAME + "}"
KEY_PATTERN = re.compile(r"[A-Za-z0-9%+/=]{32,}")


def read_user_env():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return str(winreg.QueryValueEx(k, ENV_NAME)[0]).strip()
    except OSError:
        return ""


def write_user_env(value):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, ENV_NAME, 0, winreg.REG_SZ, value)
    # 새로 여는 프로그램이 바뀐 환경변수를 읽도록 알린다(WM_SETTINGCHANGE).
    result = ctypes.c_ulong()
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 5000, ctypes.byref(result))
    os.environ[ENV_NAME] = value


def check_key(key):
    """('ok'|'not_registered'|'error', 설명). 키는 결과에 넣지 않는다."""
    for attempt in range(3):
        try:
            r = requests.get(f"{CHECK_URL}?serviceKey={key}{CHECK_QUERY}", timeout=TIMEOUT)
        except Exception as e:
            return "error", f"연결 실패({type(e).__name__})"
        body = r.text
        if "SERVICE_KEY_IS_NOT_REGISTERED" in body:
            return "not_registered", "등록되지 않은 서비스키"
        m = re.search(r'"resultCode"\s*:\s*"?(\d+)', body)
        code = m.group(1).zfill(2) if m else ""
        if r.status_code == 200 and code == "00":
            return "ok", "정상 응답"
        if code == "99" and attempt < 2:  # HIRA 서버 일시 장애(DB 연결 풀 부족)
            time.sleep(2 * (attempt + 1))
            continue
        return "error", f"HTTP {r.status_code}, resultCode {code or '?'}"
    return "error", "HIRA 일시 장애(resultCode 99)가 계속됨"


def antigravity_value():
    try:
        with open(ANTIGRAVITY_CONFIG, encoding="utf-8") as fh:
            return json.load(fh)["mcpServers"][SERVER_NAME]["env"].get(ENV_NAME, "")
    except (OSError, KeyError, ValueError):
        return None


def update_antigravity(new_key):
    if not os.path.exists(ANTIGRAVITY_CONFIG):
        return "Antigravity 설정 파일 없음(건너뜀)"
    with open(ANTIGRAVITY_CONFIG, encoding="utf-8", newline="") as fh:
        text = fh.read()
    data = json.loads(text)
    server = data.get("mcpServers", {}).get(SERVER_NAME)
    if server is None:
        return f"Antigravity에 {SERVER_NAME} 서버 없음(건너뜀)"
    old = server.setdefault("env", {}).get(ENV_NAME, "")
    if old == new_key:
        return "Antigravity: 이미 새 키"
    old_json = json.dumps(old)[1:-1]
    if old and text.count(old_json) == 1:
        text = text.replace(old_json, new_key)  # 서식을 그대로 두고 값만 바꾼다
    else:
        server["env"][ENV_NAME] = new_key
        text = json.dumps(data, ensure_ascii=False, indent=2)
    json.loads(text)
    tmp = ANTIGRAVITY_CONFIG + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    os.replace(tmp, ANTIGRAVITY_CONFIG)
    return "Antigravity: 새 키로 교체"


def claude_server():
    try:
        with open(CLAUDE_CONFIG, encoding="utf-8") as fh:
            return json.load(fh).get("mcpServers", {}).get(SERVER_NAME)
    except (OSError, ValueError):
        return None


def update_claude():
    server = claude_server()
    if server is None:
        return f"Claude Code에 {SERVER_NAME}(user) 없음 — 등록은 워크스페이스 지침의 MCP 절을 따른다"
    if server.get("env", {}).get(ENV_NAME) == REFERENCE:
        return f"Claude Code: 이미 {REFERENCE} 참조"
    claude = shutil.which("claude")
    if not claude:
        return f"Claude Code: claude CLI를 찾지 못함 — 설정의 {ENV_NAME}를 {REFERENCE}로 직접 바꾼다"
    cmd = [server["command"], *server.get("args", [])]
    env_args = []
    for name, value in server.get("env", {}).items():
        env_args += ["-e", f"{name}={REFERENCE if name == ENV_NAME else value}"]
    subprocess.run([claude, "mcp", "remove", SERVER_NAME, "-s", "user"], capture_output=True)
    r = subprocess.run([claude, "mcp", "add", "-s", "user", SERVER_NAME, *env_args, "--", *cmd],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    after = claude_server() or {}
    if after.get("env", {}).get(ENV_NAME) == REFERENCE:
        return f"Claude Code: {REFERENCE} 참조로 다시 등록"
    return "Claude Code: 다시 등록 실패 — " + KEY_PATTERN.sub("<KEY>", (r.stderr or r.stdout or "").strip())[:200]


def status_report(current):
    print("\n[현재 상태]")
    if not current:
        print(f"  사용자 환경변수 {ENV_NAME}: 없음")
    else:
        state, note = check_key(current)
        print(f"  사용자 환경변수 {ENV_NAME}: 있음({len(current)}자) — HIRA 확인: {note}")
    ag = antigravity_value()
    if ag is None:
        print("  Antigravity hira-health: 설정 없음")
    else:
        print(f"  Antigravity hira-health: {'환경변수와 같음' if ag == current else '환경변수와 다름'}")
    cs = claude_server()
    if cs is None:
        print("  Claude Code hira-health: 설정 없음")
    else:
        v = cs.get("env", {}).get(ENV_NAME, "")
        print(f"  Claude Code hira-health: {'참조 ' + REFERENCE if v == REFERENCE else ('환경변수와 같은 값' if v == current else '다른 값(옛 키일 수 있음)')}")


def main():
    ap = argparse.ArgumentParser(description="HIRA 인증키 등록·교체(키는 출력하지 않음)")
    ap.add_argument("--check", action="store_true", help="입력 없이 현재 상태만 점검")
    ap.add_argument("--force", action="store_true", help="새 키가 아직 등록되지 않음이어도 저장")
    args = ap.parse_args()

    old_key = read_user_env()
    if args.check:
        status_report(old_key)
        return 0

    print("공공데이터포털 마이페이지에서 재발급한 HIRA 일반 인증키를 붙여 넣으세요.")
    print("  · 입력 내용은 화면에 표시되지 않습니다. 붙여 넣은 뒤 Enter.")
    print("  · Encoding 키와 Decoding 키가 따로 보이면 Encoding 키(%가 들어 있는 쪽)를 씁니다.")
    if sys.stdin is not None and sys.stdin.isatty():
        new_key = getpass.getpass("새 HIRA 인증키: ")
    else:
        # 파이프 입력일 때. Windows getpass는 표준입력이 아닌 콘솔을 직접 읽어 멈추므로 표준입력에서 한 줄 읽는다.
        print("새 HIRA 인증키(표준입력): ")
        new_key = sys.stdin.readline() if sys.stdin is not None else ""
    new_key = new_key.strip().strip('"').strip("'")
    if not new_key:
        print("[중단] 입력이 비어 있습니다.")
        return 1
    if not KEY_PATTERN.fullmatch(new_key):
        print(f"[중단] 키 형식이 아닙니다(길이 {len(new_key)}자, 영문·숫자·% + / = 외 문자 포함 여부 확인).")
        return 1
    if new_key == old_key:
        print("[안내] 지금 등록된 키와 같습니다. 재발급한 새 키인지 확인하세요.")
        status_report(old_key)
        return 1

    print("\n[1/5] 새 키 확인 중(HIRA 응답에 최대 수십 초 걸릴 수 있음)...")
    state, note = check_key(new_key)
    print(f"  결과: {note}")
    if state != "ok":
        if state == "not_registered" and not args.force:
            print("[중단] 새 키가 아직 등록되지 않았습니다. 재발급 직후라면 잠시 뒤 다시 실행하거나 --force로 저장합니다.")
            return 1
        if state == "error" and not args.force:
            print("[중단] HIRA 확인에 실패했습니다. 잠시 뒤 다시 실행하거나 --force로 저장합니다.")
            return 1
        print("  --force: 확인 결과와 관계없이 저장합니다.")

    print(f"[2/5] 사용자 환경변수 {ENV_NAME} 저장")
    write_user_env(new_key)
    print(f"  저장함({len(new_key)}자)")

    print("[3/5] Antigravity 설정")
    try:
        print("  " + update_antigravity(new_key))
    except Exception as e:
        print(f"  실패: {type(e).__name__} — {KEY_PATTERN.sub('<KEY>', str(e))[:150]}")

    print("[4/5] Claude Code 설정")
    try:
        print("  " + update_claude())
    except Exception as e:
        print(f"  실패: {type(e).__name__} — {KEY_PATTERN.sub('<KEY>', str(e))[:150]}")

    print("[5/5] 이전 키 폐기 확인")
    if old_key:
        state, note = check_key(old_key)
        if state == "not_registered":
            print("  이전 키: 막힘(정상)")
        elif state == "ok":
            print("  이전 키: 아직 동작함 — 재발급이 끝났는지, 같은 계정의 키인지 확인하세요.")
        else:
            print(f"  이전 키: 확인 불가({note})")
    else:
        print("  이전 키 없음(처음 등록)")

    print("\n완료. Claude Code와 Antigravity를 다시 시작해야 새 키가 적용됩니다.")
    print("키를 채팅·문서에 붙이지 마세요. 상태 점검: python update_hira_key.py --check")
    return 0


if __name__ == "__main__":
    sys.exit(main())
