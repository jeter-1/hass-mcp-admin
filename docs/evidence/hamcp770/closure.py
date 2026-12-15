"""HAMCP-770: same-component import closure of the radio-health Core handlers.

The handlers are system_health, otbr, zeroconf, zwave_js, zha and matter
(matter/api.py, matter/network_topology; Cursor #757 r1 R1-01).

Offline and deterministic. The archive is verified against its committed
release provenance before any member is read; members are read, never
extracted. Core 2026.12 uses Python 3.14 syntax that older interpreters cannot
parse, so imports are found by text match on `from X import ...` and
`import X` statements, with comments stripped. Relative imports resolve
against the importing file's package; absolute imports of the same component
resolve against the component root; importing a.b also counts the package
`__init__.py` files it executes. Imports of other components are reported as
CROSS on stderr and not followed.

Prints the sorted closure, one repository-relative path per line.
"""
import argparse
import hashlib
import json
from pathlib import Path
import posixpath
import re
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[3]
C = "homeassistant/components/"
SEEDS = tuple(C + p for p in (
    "system_health/__init__.py", "system_health/manifest.json",
    "otbr/websocket_api.py", "otbr/manifest.json",
    "zeroconf/__init__.py", "zeroconf/websocket_api.py", "zeroconf/manifest.json",
    "zwave_js/api.py", "zwave_js/manifest.json",
    "zha/websocket_api.py", "zha/manifest.json",
    "matter/api.py", "matter/manifest.json"))
FROM = re.compile(r"^[ \t]*from[ \t]+(\.+[\w.]*|homeassistant\.components\.[\w.]+)[ \t]+import[ \t]+"
                  r"(\([^)]*\)|[^\n]+)", re.M)
IMPORT = re.compile(r"^[ \t]*import[ \t]+(homeassistant\.components\.[\w.]+)", re.M)


def members(version, archive):
    sys.path.insert(0, str(ROOT / "scripts"))
    from core_lane_bindings import provenance_name
    fixture = json.loads((ROOT / "tests/fixtures" / provenance_name(version)).read_text())
    if hashlib.sha256(archive.read_bytes()).hexdigest() != fixture["source_archive_sha256"]:
        raise ValueError(version + ": archive SHA-256 does not match committed provenance")
    prefix = "core-" + fixture["source_commit"] + "/"
    files = {}
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            if member.isreg() and member.name.startswith(prefix + C):
                name = member.name[len(prefix):]
                if name.endswith((".py", "/manifest.json")):
                    files[name] = tar.extractfile(member).read()
    return files


def resolve(files, package, dotted):
    base = posixpath.join(package, *dotted.split(".")) if dotted else package
    for candidate in (base + ".py", base + "/__init__.py"):
        if candidate in files:
            return candidate
    return None


def imports(path, text):
    root = C + path.split("/")[2]
    found, cross = [], set()
    for module, names in FROM.findall(text):
        names = [n.split(" as ")[0].strip() for n in names.strip("()").replace("\\", " ").split(",")]
        names = [n for n in names if n and n != "*"]
        if module.startswith("."):
            package = posixpath.dirname(path)
            for _ in range(len(module) - len(module.lstrip(".")) - 1):
                package = posixpath.dirname(package)
            if not (package + "/").startswith(root + "/"):
                raise ValueError(path + ": relative import leaves the component: " + module)
            rest = module.lstrip(".")
        else:
            parts = module.split(".")
            if C + parts[2] != root:
                cross.add(module)
                continue
            package, rest = root, ".".join(parts[3:])
        found.append((package, rest))
        found += [(package, (rest + "." if rest else "") + n) for n in names]
    for module in IMPORT.findall(text):
        parts = module.split(".")
        if C + parts[2] != root:
            cross.add(module)
        else:
            found.append((root, ".".join(parts[3:])))
    return found, cross


def closure(files, seeds):
    seen, todo, cross = set(), list(seeds), set()
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        if path not in files:
            raise ValueError("seed or import target missing: " + path)
        seen.add(path)
        if not path.endswith(".py"):
            continue
        found, outside = imports(path, re.sub(r"#[^\n]*", "", files[path].decode()))
        cross |= outside
        for package, dotted in found:
            segments = dotted.split(".") if dotted else []
            for i in range(len(segments) + 1):  # a.b also executes a/__init__.py
                target = resolve(files, package, ".".join(segments[:i]))
                if target and target != path:
                    todo.append(target)
    return sorted(seen), sorted(cross)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--archive", required=True, metavar="VERSION=PATH", help="exact Core source archive")
    args = parser.parse_args()
    version, _, path = args.archive.partition("=")
    paths, cross = closure(members(version, Path(path)), SEEDS)
    print("\n".join(paths))
    for module in cross:
        print("CROSS " + module, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
