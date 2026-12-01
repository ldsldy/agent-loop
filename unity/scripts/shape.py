"""Shape check: checks that the C# files and types a slice newly created keep the file, type, inheritance and folder rules. Does not launch Unity.

    python -I shape.py report --base <rev>    # End-of-loop report: how files, types and folders changed since that commit
    python -I shape.py audit [--json]         # Treat the whole project as new code and apply the rules. Used to find places to refactor (loop-refactor skill)

The slice check (slice_check.py) calls it before launching Unity. The rules apply only to the files and types this slice newly created (the cleanup loop fixes old code).
If the violating target is in the slice's allow ({target: reason}), it passes and is recorded. A target is a type name, type.member, file path, or folder name.
Config is shape in .agent-loop/config.json: {"roots": [code folders], "max_depth": 3, "folder_names": [allowed folder names]}.
Without folder_names, folder names are not checked.

Rules (rationale in DESIGN.md):
- New .cs files are created only if the design listed them in the slice's files.
- Do not create a file for a single enum, struct or delegate. If several places use it, put it in the area's shared types file; if one class uses it, put it in that class's file.
- Create an interface only when there are currently two or more different implementations.
- A base class has two or more children right now. Inheritance depth within the project goes up to max_depth. An abstract class name ends with ...Base.
- A virtual or abstract member must have an override somewhere. A class nobody inherits from is closed with sealed.
- Unity objects: if a base and a child declare the same message (Awake, Start, etc.), the base is virtual and the child overrides and calls base.
  A field that serializes a plain C# class hierarchy as its base type uses SerializeReference. A child does not reuse a serialized field name from its base.
- A new file's folder is at most max_depth levels deep and its name is in folder_names.
"""
import collections
import json
import os
import re
import subprocess
import sys

STRIP = re.compile(r'//[^\n]*|/\*.*?\*/|@"(?:[^"]|"")*"|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])+\'', re.S)
MODS = r"(?:(?:public|internal|private|protected|sealed|abstract|static|partial|readonly|ref|new|unsafe)\s+)*"
TYPE = re.compile(rf"^\s*(?:\[[^\]]*\]\s*)*({MODS})(class|struct|interface|enum|record)\s+(\w+)\s*(?:<[^>]*>)?\s*(?::\s*([^{{]*?))?\s*(?:where\b[^{{]*)?(?:\{{.*)?$")
DELEGATE = re.compile(rf"^\s*(?:\[[^\]]*\]\s*)*({MODS})delegate\s+[\w<>\[\],.?]+(?:\s+[\w<>\[\],.?]+)*?\s+(\w+)\s*(?:<[^>]*>)?\s*\(")
NAMESPACE = re.compile(r"^\s*namespace\s+[\w.]+\s*(;?)")
MEMBER = r"[\w<>\[\],.?]+(?:\s+[\w<>\[\],.?]+)*?\s+(\w+)\s*(?:\(|\{|;|=>)"
VIRTUAL = re.compile(rf"\b(?:virtual|abstract)\s+(?!class\b|partial\b){MEMBER}")
OVERRIDE = re.compile(rf"\boverride\s+{MEMBER}")
MESSAGES = "Awake|OnEnable|Start|Update|LateUpdate|FixedUpdate|OnDisable|OnDestroy"
MESSAGE = re.compile(rf"(?:^|[;{{}}\]])\s*((?:(?:public|private|protected|internal|virtual|override|new|async)\s+)*)(?:void|IEnumerator)\s+({MESSAGES})\s*\(", re.M)
SERIALIZED = re.compile(r"\[\s*(SerializeField|SerializeReference)\b[^\]]*\]\s*(?:\[[^\]]*\]\s*)*(?:(?:private|protected|internal|public|readonly)\s+)*([\w<>\[\],.?]+)\s+(\w+)\s*[;=]")
UNITY_OBJECTS = {"MonoBehaviour", "ScriptableObject", "Component", "Behaviour", "Object", "EditorWindow", "Editor"}
SMALL_TYPES = ("enum", "struct", "delegate")
SMALL_FILE = 30


def clean(text):
    """Strip comments and strings (line count unchanged), so braces and words inside them are not read as declarations."""
    return STRIP.sub(lambda match: "\n" * match.group().count("\n"), text)


def parse(path, text):
    """The type declarations of one file: kind, name, mods, bases, top (is it top level), path, body."""
    found, opened, depth, top_level = [], [], 0, 0
    for line in clean(text).split("\n"):
        namespace = NAMESPACE.match(line)
        if namespace and not namespace.group(1):
            top_level = depth + 1  # One level inside a block namespace is top level
        declared = TYPE.match(line)
        delegate = None if declared else DELEGATE.match(line)
        if declared:
            bases = [re.sub(r"<.*", "", base).strip().split(".")[-1] for base in (declared.group(4) or "").split(",") if base.strip()]
            entry = {"kind": declared.group(2), "name": declared.group(3), "mods": declared.group(1).split(), "bases": bases,
                     "top": depth == top_level, "path": path, "body": [], "at": depth, "seen_brace": False}
            found.append(entry)
            opened.append(entry)
        elif delegate:
            found.append({"kind": "delegate", "name": delegate.group(2), "mods": delegate.group(1).split(), "bases": [],
                          "top": depth == top_level, "path": path, "body": []})
        for entry in opened:
            entry["body"].append(line)
            entry["seen_brace"] = entry["seen_brace"] or "{" in line
        depth += line.count("{") - line.count("}")
        opened = [entry for entry in opened if not (entry["seen_brace"] and depth <= entry["at"])]
    for entry in found:
        entry["body"] = "\n".join(entry["body"])
    return found


class Project:
    """Type relations across all the code. files = {path: source} (tests excluded)."""

    def __init__(self, files):
        self.text = {path: clean(text) for path, text in files.items()}
        self.types = [entry for path, text in files.items() for entry in parse(path, text)]
        self.by_name = {entry["name"]: entry for entry in self.types}
        interfaces = {entry["name"] for entry in self.types if entry["kind"] == "interface"}
        self.parent, self.children, self.implementations = {}, collections.Counter(), collections.Counter()
        for entry in self.types:
            if entry["kind"] not in ("class", "struct", "record"):
                continue
            for position, base in enumerate(entry["bases"]):
                external_interface = base not in self.by_name and re.match(r"I[A-Z]", base)
                if base in interfaces or external_interface:
                    self.implementations[base] += 1
                elif position == 0 and entry["kind"] != "struct":
                    self.parent[entry["name"]] = base
                    self.children[base] += 1
        self.overrides = {name for text in self.text.values() for name in OVERRIDE.findall(text)}

    def ancestors(self, name):
        """Ancestor types inside the project (nearest first)."""
        chain = []
        while self.parent.get(name) in self.by_name and self.parent[name] not in chain:
            name = self.parent[name]
            chain.append(self.by_name[name])
        return chain

    def engine_root(self, name):
        """The type outside the project that the topmost ancestor inherits from (None if none)."""
        chain = self.ancestors(name)
        return self.parent.get(chain[-1]["name"] if chain else name)

    def users(self, entry):
        """Other files where this type name appears."""
        word = re.compile(rf"\b{re.escape(entry['name'])}\b")
        return [path for path, text in self.text.items() if path != entry["path"] and word.search(text)]


def serialized(entry):
    return [(attribute, re.sub(r"(?:List|IList|IReadOnlyList)<(.*)>|\[\]", r"\1", kind), name) for attribute, kind, name in SERIALIZED.findall(entry["body"])]


def type_rules(project, entry, max_depth):
    """The rules one new type violates: (rule, target, explanation)."""
    name, kind, mods = entry["name"], entry["kind"], entry["mods"]
    if kind == "interface":
        count = project.implementations[name]
        if count < 2:
            yield "interface", name, f"It has {count} implementations. Create an interface only when there are currently two or more different implementations. If it is an external boundary (network, file, time), write the reason in the slice's allow"
    if kind in SMALL_TYPES and entry["top"]:
        home = [other for other in project.types if other["path"] == entry["path"] and other["top"]]
        users = project.users(entry)
        if all(other["kind"] in SMALL_TYPES for other in home) and len(users) == 1:
            yield "single-use type", name, f"Only {users[0]} uses it. Put it in that file"
    if kind != "class":
        return
    children = project.children[name]
    if "abstract" in mods and not name.endswith("Base"):
        yield "base name", name, "An abstract class name ends with ...Base"
    if ("abstract" in mods or children == 1) and children < 2:
        yield "base class", name, f"It has {children} children. Create a base only when there are currently two or more variants of the same thing"
    chain = project.ancestors(name)
    if len(chain) + 1 > max_depth:
        yield "inheritance depth", name, f"{' → '.join(reversed([name] + [a['name'] for a in chain]))}: {len(chain) + 1} levels inside the project (limit {max_depth})"
    if not children and not {"sealed", "static", "abstract"} & set(mods):
        yield "unsealed class", name, "A class nobody inherits from is closed with sealed"
    for member in dict.fromkeys(VIRTUAL.findall(entry["body"])):
        if member not in project.overrides:
            yield "unused extension point", f"{name}.{member}", "It is virtual or abstract but nothing overrides it"
    # Unity object inheritance: three things that compile but break at runtime
    for modifiers, message in MESSAGE.findall(entry["body"]):
        above = next((a for a in chain if re.search(rf"\b{message}\s*\(", a["body"]) and MESSAGE.search(a["body"])), None)
        hidden = above and next((m for m, n in MESSAGE.findall(above["body"]) if n == message), None)
        if hidden is not None and not ({"virtual", "override"} & set(hidden.split()) and "override" in modifiers.split()
                                       and re.search(rf"\bbase\.{message}\s*\(", entry["body"])):
            yield "hidden Unity message", f"{name}.{message}", f"{above['name']}'s {message} is never called. The base is protected virtual; the child overrides and calls base.{message}()"
    inherited = {field for ancestor in chain for _, _, field in serialized(ancestor)}
    for attribute, field_type, field in serialized(entry):
        target = project.by_name.get(field_type)
        plain = target and target["kind"] == "class" and project.engine_root(field_type) not in UNITY_OBJECTS and project.parent.get(field_type) not in UNITY_OBJECTS
        if attribute == "SerializeField" and plain and ("abstract" in target["mods"] or project.children[field_type]):
            yield "polymorphic serialization", f"{name}.{field}", f"If you put a child of {field_type} in, the child's fields are not saved. Use [SerializeReference]"
        if field in inherited:
            yield "serialized field name clash", f"{name}.{field}", "It has the same name as a serialized field of the base"


def check(files, before, added, declared, allow, config):
    """The slice's shape violations and allowed exceptions -> ([(rule, target, explanation)], [(rule, target, reason)]).
    files is all the code now, before is the earlier source of the changed files, added is the new files, declared is the slice's files (None if absent)."""
    project, max_depth = Project(files), config["max_depth"]
    found = []
    old_names = {path: {entry["name"] for entry in parse(path, text)} for path, text in before.items()}
    for entry in project.types:
        if entry["path"] in added or (entry["path"] in old_names and entry["name"] not in old_names[entry["path"]]):
            found += list(type_rules(project, entry, max_depth))
    for path in sorted(added):
        if declared is not None and path not in declared:
            found.append(("new file", path, "A new file the design did not list in the slice's files. Put it in an existing file, or if you need it, stop and get a ruling"))
        tops = [entry for entry in project.types if entry["path"] == path and entry["top"]]
        if len(tops) == 1 and tops[0]["kind"] in SMALL_TYPES:
            found.append(("single-type file", path, f"It holds only {tops[0]['kind']} {tops[0]['name']}. If several places use it, put it in the area's shared types file; if one class uses it, put it in that class's file"))
        root = next((r.rstrip("/") + "/" for r in config["roots"] if path.startswith(r.rstrip("/") + "/")), None)
        folders = path[len(root):].split("/")[:-1] if root else []
        if len(folders) > max_depth:
            found.append(("folder depth", path, f"{'/'.join(folders)}: {len(folders)} levels (limit {max_depth})"))
        for folder in folders if config.get("folder_names") else ():
            if folder not in config["folder_names"]:
                found.append(("folder name", folder, f"Not one of the allowed folder names ({path})"))
    found = list(dict.fromkeys(found))
    return ([item for item in found if item[1] not in allow],
            [(rule, subject, allow[subject]) for rule, subject, _ in found if subject in allow])


def measure(files):
    """Numbers for the report: file count, type count by kind, small file count, folders."""
    kinds = collections.Counter(entry["kind"] for path, text in files.items() for entry in parse(path, text))
    small = sum(1 for text in files.values() if sum(1 for line in clean(text).split("\n") if line.strip()) <= SMALL_FILE)
    return {"files": len(files), "types": dict(kinds), "small": small, "folders": sorted({os.path.dirname(path) for path in files})}


def code_now(root, roots, is_test):
    files = {}
    for top in roots:
        for folder, _, names in os.walk(os.path.join(root, top)):
            for name in names:
                path = os.path.relpath(os.path.join(folder, name), root).replace("\\", "/")
                if name.endswith(".cs") and not is_test(path):
                    with open(os.path.join(folder, name), encoding="utf-8-sig", errors="replace") as file:
                        files[path] = file.read()
    return files


def code_at(root, rev, paths):
    """The file sources at that commit. Files that do not exist are left out."""
    files = {}
    for path in paths:
        done = subprocess.run(["git", "show", f"{rev}:{path}"], cwd=root, capture_output=True)
        if done.returncode == 0:
            files[path] = done.stdout.decode("utf-8-sig", errors="replace")
    return files


def slice_report(root, fork, rows, piece, config, is_test):
    """Called by the slice check -> (violation lines, allowed exception lines). rows are the (status, path) pairs changed since the fork point."""
    def code(path):
        return path.endswith(".cs") and not is_test(path) and any(path.startswith(r.rstrip("/") + "/") for r in config["roots"])
    added = {path for status, path in rows if status == "A" and code(path)}
    before = code_at(root, fork, [path for status, path in rows if status == "M" and code(path)])
    violations, allowed = check(code_now(root, config["roots"], is_test), before, added,
                                piece["files"] if "files" in piece else None, piece.get("allow", {}), config)
    return ([f"- [{rule}] {subject}: {why}" for rule, subject, why in violations],
            [f"{subject}({rule}: {why})" for rule, subject, why in allowed])


def report(root, base, config, is_test):
    listed = subprocess.run(["git", "ls-tree", "-r", "--name-only", base, "--", *config["roots"]], cwd=root, capture_output=True, text=True, encoding="utf-8").stdout.split("\n")
    old = measure(code_at(root, base, [path for path in listed if path.endswith(".cs") and not is_test(path)]))
    new = measure(code_now(root, config["roots"], is_test))
    kinds = sorted(set(old["types"]) | set(new["types"]))
    lines = [f"files {old['files']} → {new['files']}, files of {SMALL_FILE} lines or fewer {old['small']} → {new['small']}",
             "types " + ", ".join(f"{kind} {old['types'].get(kind, 0)} → {new['types'].get(kind, 0)}" for kind in kinds)]
    lines += [f"new folder: {folder}" for folder in new["folders"] if folder not in old["folders"]]
    lines += [f"removed folder: {folder}" for folder in old["folders"] if folder not in new["folders"]]
    return lines


def audit(files, config):
    """Treat all the code as new code and apply the shape rules -> {rule: [(target, explanation)]}. The new-file declaration rule is not applied (there is no slice)."""
    violations, _ = check(files, {}, set(files), None, {}, config)
    grouped = collections.defaultdict(list)
    for rule, subject, why in violations:
        grouped[rule].append((subject, why))
    return dict(sorted(grouped.items(), key=lambda item: -len(item[1])))


def main(argv):
    from loopconfig import CONFIG, ROOT
    from scope import is_test
    if argv in (["audit"], ["audit", "--json"]):
        found = audit(code_now(ROOT, CONFIG["shape"]["roots"], is_test), CONFIG["shape"])
        if "--json" in argv:
            print(json.dumps(found, ensure_ascii=False, indent=1))
        else:
            for rule, items in found.items():
                print(f"## {rule} ({len(items)} items)")
                print("\n".join(f"- {subject}: {why}" for subject, why in items))
            print(f"{sum(len(items) for items in found.values())} items in all")
        return 0
    if len(argv) != 3 or argv[:2] != ["report", "--base"]:
        sys.exit("Usage: python -I shape.py report --base <rev> | audit [--json]")
    print("\n".join(report(ROOT, argv[2], CONFIG["shape"], is_test)))
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.exit(main(sys.argv[1:]))
