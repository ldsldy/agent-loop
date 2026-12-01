"""줄 린트: 저장소가 교정한 안티패턴(.agent-loop/lint.json)이 새로 생기지 않게 막는다.

새것을 먼저 막는다. 그래서 검사는 diff가 더한 줄에만 건다. 옛 위반은 audit로 세어 정리 루프(loop-refactor 스킬)가 치운다.
판정 코드의 정본은 플러그인 templates/github/scripts/의 이 파일이다. 플러그인 slice_check.py가 가져다 쓰고,
저장소 .github/scripts/의 것은 loop-init이 넣은 복사본이다. 저장소 CI는 기준 브랜치의 규칙(--rules)으로 PR diff를 검사한다.

    git -c core.quotepath=false diff -U0 --no-color --no-ext-diff --src-prefix=a/ --dst-prefix=b/ -M <base>...<head> \\
      | python3 .github/scripts/lint_rules.py new [--rules <lint.json>]      # 위반이 있으면 1
    python3 .github/scripts/lint_rules.py audit [--json]                      # 저장소 전체의 옛 위반

diff는 위 옵션으로 만든다(DIFF_OPTIONS). 저장소·사용자 git 설정(noprefix, 외부 diff, 색)이 검사를 조용히 끄지 못하게 한다.
규칙: {"id", "why"(교정 사유), "globs"(경로 글롭 목록, *는 /도 맞춘다), "pattern"(한 줄에 거는 정규식), "message"(대신 할 것),
"bad", "good", "allow"(선택, {경로 글롭: 이유})}. 예외는 규칙 안에만 둔다. 사용자가 머지하는 lint.json 하나를 조각 검사와 CI가 함께 본다.
돌 때마다 규칙부터 검사한다. bad에 걸리지 않거나 good에 걸리는 규칙은 막는다고 믿을 수 없어 종료 코드 2로 멈춘다.
"""
import ast
import fnmatch
import json
import os
import re
import subprocess
import sys

RULES_PATH = ".agent-loop/lint.json"
DIFF_OPTIONS = ["-U0", "--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/", "-M"]
TEXT_FIELDS = ("id", "why", "pattern", "message", "bad", "good")


def load_rules(root, path=None):
    """lint.json의 규칙들. 파일이 없으면 규칙이 없다."""
    path = path or os.path.join(root, RULES_PATH)
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig") as file:
        return parse_rules(file.read())


def parse_rules(text):
    """lint.json 본문 → 규칙들. 형식이 틀리면 무엇이 틀렸는지 담은 ValueError."""
    try:
        rules = json.loads(text.lstrip("﻿"))["rules"]
    except (ValueError, KeyError, TypeError) as error:
        raise ValueError(f"{RULES_PATH}를 읽지 못한다: {error!r}") from None
    if not isinstance(rules, list) or not all(isinstance(rule, dict) for rule in rules):
        raise ValueError(f"{RULES_PATH}의 rules는 규칙 객체의 목록이다")
    for rule in rules:
        name = rule.get("id", "?")
        missing = [field for field in TEXT_FIELDS if not isinstance(rule.get(field), str) or not rule[field]]
        globs, allow = rule.get("globs"), rule.get("allow", {})
        if not isinstance(globs, list) or not globs or not all(isinstance(glob, str) and glob for glob in globs):
            missing.append("globs(경로 글롭 목록)")
        if not isinstance(allow, dict) or not all(isinstance(why, str) and why.strip() for why in allow.values()):
            missing.append("allow({경로 글롭: 이유})")
        if missing:
            raise ValueError(f"{RULES_PATH} 규칙 {name}: {', '.join(missing)}가 없거나 틀렸다")
        try:
            rule["regex"] = re.compile(rule["pattern"])
        except re.error as error:
            raise ValueError(f"{RULES_PATH} 규칙 {name}: pattern이 정규식이 아니다({error})") from None
    return rules


def broken(rules):
    """bad에 걸리지 않거나 good에 걸리는 규칙의 id."""
    return [rule["id"] for rule in rules if not rule["regex"].search(rule["bad"]) or rule["regex"].search(rule["good"])]


def matches(path, globs):
    return any(fnmatch.fnmatchcase(path, glob) for glob in globs)


def header_path(line):
    """'+++ b/경로' 머리말의 경로. 지운 파일(/dev/null)은 None. 공백이 있으면 git이 끝에 탭을 붙이고, 특수 문자가 있으면 따옴표로 감싼다."""
    path = line[4:].rstrip("\t")
    if path.startswith('"'):
        path = ast.literal_eval(path)
    return path[2:] if path.startswith("b/") else None


def added_lines(diff):
    """DIFF_OPTIONS로 만든 git diff 출력 → (경로, 새 파일의 줄 번호, 줄). 지운 파일과 머리말은 건너뛴다."""
    path, number, header = None, 0, False
    # splitlines는 U+2028 같은 문자에서도 끊어 그 뒤를 놓친다. diff의 줄 끝은 \n뿐이다.
    for line in diff.replace("\r\n", "\n").split("\n"):
        if line.startswith("diff --git "):
            header = True
        elif header and line.startswith("+++ "):
            path = header_path(line)
        elif line.startswith("@@"):
            header, number = False, int(re.search(r"\+(\d+)", line).group(1))
        elif not header and line.startswith("+") and path:
            yield path, number, line[1:]
            number += 1


def violations(rules, lines):
    """(경로, 줄 번호, 줄)들 중 규칙에 걸리는 것 → (규칙, 경로, 줄 번호, 줄). 규칙의 allow에 맞는 경로는 뺀다."""
    return [(rule, path, number, text.strip()) for path, number, text in lines for rule in rules
            if matches(path, rule["globs"]) and not matches(path, rule.get("allow", {})) and rule["regex"].search(text)]


def tracked_lines(root, rules):
    """저장소 전체에서 어느 규칙이든 걸릴 수 있는 추적 파일의 줄. 작업 트리에 없는 파일과 서브모듈은 건너뛴다."""
    paths = subprocess.run(["git", "-c", "core.quotepath=false", "ls-files"], cwd=root, capture_output=True,
                           text=True, encoding="utf-8", check=True).stdout.splitlines()
    for path in paths:
        full = os.path.join(root, path)
        if os.path.isfile(full) and any(matches(path, rule["globs"]) for rule in rules):
            with open(full, encoding="utf-8", errors="replace", newline="") as file:
                for number, text in enumerate(file.read().split("\n"), 1):
                    yield path, number, text


def report(found):
    return [f"{path}:{number}: [{rule['id']}] {rule['message']} ← {text}" for rule, path, number, text in found]


def main(argv, root=None):
    root = root or os.getcwd()
    rules_path = None
    if argv[1:2] == ["--rules"] and len(argv) == 3:
        argv, rules_path = argv[:1], argv[2]
    try:
        rules = load_rules(root, rules_path)
    except ValueError as error:
        print(error)
        return 2
    bad = broken(rules)
    if bad:
        print(f"규칙이 자기 예시를 맞히지 못한다(bad에 안 걸리거나 good에 걸림): {', '.join(bad)}. 패턴이나 예시를 고친다.")
        return 2
    if argv == ["new"]:
        found = violations(rules, added_lines(sys.stdin.buffer.read().decode("utf-8", "replace")))
        print("\n".join(report(found)) if found else f"새 위반 없음(규칙 {len(rules)}개)")
        return 1 if found else 0
    if argv in (["audit"], ["audit", "--json"]) and not rules_path:
        found = violations(rules, tracked_lines(root, rules))
        if argv[1:]:
            counts = {rule["id"]: [f"{path}:{number}" for r, path, number, _ in found if r is rule] for rule in rules}
            print(json.dumps(counts, ensure_ascii=False, indent=2))
        else:
            for rule in rules:
                print(f"{rule['id']}: {sum(1 for r, *_ in found if r is rule)}건 ({rule['why']})")
            print("\n".join(report(found)))
        return 0
    print("사용법: lint_rules.py new [--rules <lint.json>] < diff | audit [--json]")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
