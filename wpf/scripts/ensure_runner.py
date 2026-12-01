"""After a PR is created, checks that the self-hosted CI runner is up and, if not, starts it through a Windows logon task.

Called by the PostToolUse (Bash) hook (hooks/hooks.json). Does nothing if the command in the hook input (stdin JSON) has no `gh pr create`,
or if the repo's .agent-loop/config.json has no runner.task. To check by hand: python -I ensure_runner.py --now
The result goes to the user in Korean (systemMessage) and to the agent in English (additionalContext). A failure never blocks.
"""
import json
import os
import socket
import subprocess
import sys
import time

LISTENER = "Runner.Listener.exe"
WAIT_S = 60


def runners():
    done = subprocess.run(["gh", "api", "repos/{owner}/{repo}/actions/runners", "--jq", ".runners"],
                          capture_output=True, text=True, encoding="utf-8")
    return json.loads(done.stdout) if done.returncode == 0 and done.stdout.strip() else None


def listener_running():
    # tasklist's messages use the console code page (cp949), so decoding as UTF-8 raises. The name is ASCII, so search the bytes.
    done = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {LISTENER}", "/NH"], capture_output=True)
    return LISTENER.lower().encode() in done.stdout.lower()


def local_online(listed, host):
    return any(r["name"].lower() == host.lower() and r["status"] == "online" for r in listed)


def should_start(listed, host, running):
    # Look only at this PC's runner. Starting because another PC's runner is offline would make a second Listener stop the existing one.
    return not running and not local_online(listed, host)


def busy(listed, host):
    return any(r["name"].lower() == host.lower() and r.get("busy") for r in listed)


def local_busy():
    """Whether this PC's CI runner is busy now. Running Unity on the same PC at the same time conflicts with CI. False if the state cannot be read (never blocks)."""
    return busy(runners() or [], socket.gethostname())


def describe(listed):
    return ", ".join(f"{r['name']} {r['status']}{' (busy)' if r.get('busy') else ''}" for r in listed) or "no registered runners"


def repo_root(cwd=None):
    done = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd or os.getcwd(), capture_output=True, text=True, encoding="utf-8")
    return os.path.normpath(done.stdout.strip()) if done.returncode == 0 else None


def runner_task(root):
    """The runner logon task name in the repo's config.json. None for a repo with no loop settings or one that uses no runner.
    Reads the file directly: loopconfig exits when the settings are missing, and the hooks run in every repo."""
    path = os.path.join(root, ".agent-loop", "config.json")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as file:
        return (json.load(file).get("runner") or {}).get("task")


def check(task):
    """-> (message for the user in Korean, message for the agent in English)."""
    listed = runners()
    if listed is None:
        return ("CI 실행기 상태를 읽지 못했다(gh api 실패). 직접 확인한다.",
                "Could not read the CI runner state (gh api failed). Check it manually.")
    host = socket.gethostname()
    if not should_start(listed, host, listener_running()):
        return f"CI 실행기 켜져 있음: {describe(listed)}", f"CI runner is up: {describe(listed)}"
    started = subprocess.run(["schtasks", "/run", "/tn", task], capture_output=True, text=True)
    if started.returncode != 0:
        return (f"CI 실행기가 꺼져 있고({describe(listed)}) 로그온 작업 {task}를 실행하지 못했다. 직접 켠다.",
                f"The CI runner is down ({describe(listed)}) and logon task {task} could not be run. Start it manually.")
    deadline = time.monotonic() + WAIT_S
    while time.monotonic() < deadline:
        time.sleep(5)
        listed = runners() or []
        if local_online(listed, host):
            return f"CI 실행기가 꺼져 있어 켰다: {describe(listed)}", f"The CI runner was down; started it: {describe(listed)}"
    return (f"CI 실행기를 켰지만 {WAIT_S}초 안에 온라인이 되지 않았다: {describe(listed)}. 직접 확인한다.",
            f"Tried to start the CI runner but it did not come online within {WAIT_S} seconds: {describe(listed)}. Check it manually.")


def main(argv):
    if "--now" not in argv:
        try:
            command = json.load(sys.stdin).get("tool_input", {}).get("command", "")
        except ValueError:
            return 0
        if "gh pr create" not in command:
            return 0
    root = repo_root()
    task = root and runner_task(root)
    if not task:
        return 0
    for_user, for_agent = check(task)
    print(json.dumps({"systemMessage": for_user,
                      "hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": for_agent}},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
