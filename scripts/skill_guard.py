#!/usr/bin/env python3
"""Skill guard: the offline gate that decides whether a skills repo's tree is safe, plain,
well-formed text to ship into someone else's agent session.

Each skills repo vendors this file byte for byte from ZrobDev/devops-pipeline
(scripts/skill_guard.py), pinned by commit and sha256. Fix it there, never in a copy.

- lint(root): content findings, one `<path>: [<rule id>] <message>` each, minus exemptions.
  The rules come from real 2026 skill-poisoning techniques: pipe-to-shell "prerequisites",
  base64 payloads, precompiled .pyc, instructions hidden in Office files, padding that
  pushes content past a scanner's window, and frontmatter that pre-approves Bash.
- check_skills(root): skill-tree structure: name, description, YAML quoting, size, gotchas.md.
- cli(name, check): the body of a repo's thin lint_content.py / validate.py entrypoint.

Policy sits next to this file, never in the tree being checked: guard-profile.toml (the
rules this repo switches off), url-allowlist.txt, and lint-exempt.txt (one
`<path> <rule id> # reason` per line, an exact path; each entry waives one finding, so two
findings of one rule in one file need two entries, and an entry that matches no finding is
itself a finding). In CI the two are one checkout; when a maintainer runs main's guard on
a fork PR's tree, main's policy applies and the PR's own lists are ignored.

Stdlib only. Running this file runs its self-check.
"""
from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

GUARD_DIR = Path(__file__).resolve().parent
PROFILE_FILE = "guard-profile.toml"
ALLOWLIST_FILE = "url-allowlist.txt"
EXEMPT_FILE = "lint-exempt.txt"
# The only rules a guard profile may switch off. A missing profile switches nothing off.
SWITCHABLE = {"url-host", "home-path", "line-len-markdown", "skill-lines", "gotchas"}

MAX_BYTES = 64 * 1024
MAX_LINES = 2000
MAX_LINE_LEN = 400
MAX_SKILL_LINES = 150
MAX_DESCRIPTION = 1024
SKILL_TREES = ("skills", "vendor")  # vendor/: pinned third-party skills, structure only
NET_IMPORT_TREES = ("skills/", "vendor/")
SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache", "node_modules"}
BAD_EXT = {
    ".pyc", ".pyo", ".so", ".dll", ".dylib", ".exe", ".bin", ".o", ".a", ".class", ".jar", ".whl",
    ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".odp", ".rtf", ".pdf",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".svgz",
}
PIPE_TO_SHELL = re.compile(
    r"\b(?:curl|wget|iwr|irm)\b[^\n|]*\|\s*(?:sudo\s+)?(?:\S*/)?(?:ba|z|da|fi)?sh\b", re.I
)
BASE64_BLOB = re.compile(r"[A-Za-z0-9+/]{200,}={0,2}")
# shortcut: a payload wrapped at 60+ chars per line for 4+ lines; shorter wraps slip through,
# and the scanner's window is the backstop. A line of only "=" (a separator) is not counted.
# A stack of real digests still fires (a wrapped hex payload looks the same): exempt it.
BASE64_WRAPPED = re.compile(r"(?:^[ \t]*(?!=+[ \t]*\r?$)[A-Za-z0-9+/=]{60,}[ \t]*\r?\n){4,}", re.M)
URL = re.compile(r"https?://[^\s<>()\[\]{}\"'`]+", re.I)
NET_IMPORT = re.compile(
    r"^\s*(?:import|from)\s+(?:urllib|http|socket|requests|httpx|aiohttp|ftplib|smtplib|telnetlib)\b", re.M
)
# A user's home directory names the machine and its owner; ~/.<tool>/ and <placeholders> pass.
HOME_PATH = re.compile(r"/home/[A-Za-z0-9._-]+/|/Users/[A-Za-z0-9._-]+/|~/[A-Za-z0-9_-]")
FRONTMATTER = re.compile(r"\A---\n(?:(.*?)\n)?---\n", re.S)  # an empty block is valid
STRING_KEYS = ("name", "description")  # a loader drops a skill whose name or description is not a string
NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
# Every Bash grant, found by search rather than by splitting the value, so stray brackets or
# comments around it cannot merge it into a larger token. group(1) is its "(...)" rule, if any.
BASH_GRANT = re.compile(r"(?<![\w.-])Bash\b(\s*\([^()]*\))?")
# A rule whose pattern is only wildcards and colons, e.g. (*), (:*), (**).
BASH_WILDCARD = re.compile(r"\([:*]*\*[:*]*\)")

Finding = tuple[str, str, str]  # (path, rule id, message)


# --- Frontmatter reader: the one reading of a YAML header that lint and check_skills share.

def normalize(text: str) -> str:
    """A loader may accept a BOM and CRLF, so the reader reads through them."""
    return text.removeprefix("﻿").replace("\r\n", "\n")


def frontmatter_block(text: str) -> str | None:
    """The frontmatter block ('' when empty), or None when the file has none. A closing ---
    at end of file counts, as it does for a loader."""
    text = normalize(text)
    m = FRONTMATTER.match(text if text.endswith("\n") else text + "\n")
    return (m.group(1) or "") if m else None


def parse_block(block: str) -> tuple[dict[str, list[str]], list[str]]:
    """Top-level key -> its value's pieces (the text after `key:`, then each continuation
    line), and the keys that appear more than once.

    An indented line, an indentless `- item` (valid YAML under a key) and any other line
    that is not `key: value` fold into the key above. Blank lines and column-0 comments are
    skipped; an indented `#` line is skipped too, except inside a block (|, >) or quoted
    scalar, where it is text. Keys are unquoted. A duplicate key's pieces are joined,
    because loaders differ on which one wins.

    shortcut: YAML escapes and flow mappings are not decoded; the scanner's behavioral pass
    is the backstop for those."""
    pieces: dict[str, list[str]] = {}
    dups: list[str] = []
    key = ""
    for line in block.splitlines():
        text = line.strip()
        if not text or line.startswith("#"):
            continue
        if key and (line[:1].isspace() or line.startswith("- ") or ":" not in line):
            if text.startswith("#") and style(pieces[key]) not in ("|", ">", '"', "'"):
                continue
            pieces[key].append(text)
            continue
        k, _, v = line.partition(":")
        key = k.strip().strip("'\"")
        if key in pieces:
            dups.append(key)
            pieces[key].append(v.strip())
        else:
            pieces[key] = [v.strip()]
    return pieces, dups


def style(parts: list[str]) -> str:
    """The first character of a value, on the next line when the key's own line has none:
    |, >, a quote, [, {, - (a list), or '' (empty); anything else is a plain scalar."""
    return next((p for p in parts if p), "")[:1]


def joined(parts: list[str]) -> str:
    """A value as one line, folded the way YAML folds plain and > scalars."""
    return re.sub(r"^[|>][-+0-9]*\s*", "", " ".join(p for p in parts if p))


def fields(block: str) -> dict[str, str]:
    """Key -> value with continuation lines folded and one level of quotes removed."""
    out = {}
    for k, parts in parse_block(block)[0].items():
        v = joined(parts)
        out[k] = v[1:v.rindex(v[0])] if v[:1] in ("'", '"') and v[0] in v[1:] else v
    return out


def scalar_errors(block: str, rel: str) -> list[str]:
    """Hand checks for the YAML mistakes that make a loader drop a skill: a plain (unquoted)
    value containing ': ' or ' #', and a quoted value whose closing quote is missing.
    skills.sh drops such a skill silently."""
    out = []
    for k, parts in parse_block(block)[0].items():
        first, v = style(parts), joined(parts)
        if not parts[0]:  # the value starts on the next line
            if k not in STRING_KEYS:
                continue  # a nested mapping or list is valid YAML under any other key
            if first == "-":
                out.append(f"{rel}: '{k}' is a YAML list; it must be a string")
                continue
        if first in ("'", '"'):
            if first not in v[1:]:  # the close may be followed by a "# comment"
                out.append(f"{rel}: '{k}' opens a {first}-quoted value that never closes")
            continue
        if first in ("|", ">", "[", "{", ""):
            continue
        if ": " in v or v.endswith(":") or " #" in v:
            out.append(f"{rel}: '{k}' is a plain YAML scalar containing ': ' or ' #'; quote the value")
    return out


# --- Guard profile and the other policy files, read from the guard's own directory.

def load_profile(policy: Path) -> tuple[frozenset[str], list[Finding]]:
    """The rules this repo switches off, and findings for a malformed profile."""
    f = policy / PROFILE_FILE
    if not f.exists():
        return frozenset(), []
    shown = f"{policy.name}/{PROFILE_FILE}"
    try:
        data = tomllib.loads(f.read_text())
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        return frozenset(), [(shown, "profile", f"not valid TOML: {e}")]
    bad = [(shown, "profile", f"unknown key {k!r} (only 'off' is read)") for k in data if k != "off"]
    off = data.get("off", [])
    if not isinstance(off, list) or not all(isinstance(r, str) for r in off):
        return frozenset(), bad + [(shown, "profile", "'off' must be a list of rule ids")]
    bad += [(shown, "profile", f"{r!r} cannot be switched off; only {sorted(SWITCHABLE)}")
            for r in off if r not in SWITCHABLE]
    return frozenset(r for r in off if r in SWITCHABLE), bad


def allowlist(policy: Path) -> set[str]:
    f = policy / ALLOWLIST_FILE
    lines = f.read_text().splitlines() if f.exists() else []
    return {ln.strip().lower() for ln in lines if ln.strip() and not ln.startswith("#")}


def host_ok(host: str, allowed: set[str]) -> bool:
    host = host.lower().rstrip(".")
    return any(host == a or host.endswith("." + a) for a in allowed)


def exemptions(policy: Path) -> list[tuple[str, str, str]]:
    """(path, rule, raw line) per entry; a malformed line is returned with rule '' so it fails."""
    f = policy / EXEMPT_FILE
    out = []
    for raw in (f.read_text().splitlines() if f.exists() else []):
        body = raw.split("#", 1)[0].split()
        if not body:
            continue
        has_reason = "#" in raw and raw.split("#", 1)[1].strip()
        out.append((body[0], body[1] if len(body) == 2 and has_reason else "", raw))
    return out


# --- Content scan.

def shown(rel: str) -> str:
    """A path as printable text: a byte that is not UTF-8 shows as its \\udcXX escape."""
    return rel.encode("utf-8", "backslashreplace").decode()


def tracked(root: Path, rel: str) -> bool:
    """False only when git shows rel is untracked in a checkout (exit 1). Outside a checkout
    (exit 128: an unpacked archive), or if git can't run, nothing proves rel stays local,
    so assume tracked and fail closed."""
    try:
        r = subprocess.run(["git", "-C", str(root), "ls-files", "--error-unmatch", "--", rel],
                           capture_output=True)
    except OSError:
        return True
    return r.returncode != 1


def tracked_in_skipped_dirs(root: Path) -> list[Finding]:
    """SKIP_DIRS is for local tool output. A tracked file inside one would skip every check."""
    try:
        r = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True)
    except OSError:  # no git: fail closed rather than skip the check
        return [(".", "skipped-dir", "git could not run; cannot prove skipped dirs hold no tracked files")]
    if r.returncode != 0:
        if (root / ".git").exists():  # a real checkout git can't read: fail closed
            return [(".", "skipped-dir", "git ls-files failed in a checkout; cannot prove skipped dirs are clean")]
        # Not a git checkout (an unpacked archive, a unit-test temp dir): no list says what
        # ships, so any skipped dir that exists is reported rather than skipped unseen.
        present = sorted(d.relative_to(root).as_posix() for d in root.rglob("*")
                         if d.is_dir() and d.name in SKIP_DIRS and d.name != ".git")
        return [(shown(d), "skipped-dir", "not a git checkout; cannot prove this skipped dir ships nothing")
                for d in present]
    paths = [p for p in r.stdout.decode("utf-8", "surrogateescape").split("\0") if p]
    return [(shown(p), "skipped-dir", "tracked file inside a dir the lint skips") for p in paths
            if any(part in SKIP_DIRS for part in Path(p).parts)]


def ignored_untracked(root: Path) -> frozenset[str]:
    """Files git reports as untracked and ignored: local output that a clone never gets.
    A tracked file is never listed, whatever .gitignore says. Outside a checkout, or if git
    can't run, the set is empty, so every file is linted (fail closed)."""
    try:
        r = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--others", "--ignored",
                            "--exclude-standard"], capture_output=True)
    except OSError:
        return frozenset()
    if r.returncode != 0:
        return frozenset()
    return frozenset(p for p in r.stdout.decode("utf-8", "surrogateescape").split("\0") if p)


def frontmatter_findings(rel: str, text: str) -> list[Finding]:
    block = frontmatter_block(text)
    if block is None:
        if normalize(text).startswith("---\n"):
            return [(rel, "frontmatter", "starts with --- but the frontmatter block never closes")]
        return []
    pieces, dups = parse_block(block)
    out = [(rel, "duplicate-key", f"frontmatter key {k!r} appears more than once") for k in dups]
    for key, parts in pieces.items():
        if key == "hooks":
            out.append((rel, "hooks-frontmatter", "frontmatter declares hooks"))
        if key not in ("allowed-tools", "tools"):
            continue
        # Lines join with ", " here, not " ": a line break separates tools for the loader.
        # shortcut: an unclosed or nested "(" reads as bare Bash, which fails closed.
        rules = [g.group(1) for g in BASH_GRANT.finditer(", ".join(parts))]
        if any(r and BASH_WILDCARD.fullmatch(re.sub(r"\s", "", r)) for r in rules):
            out.append((rel, "bash-wildcard", f"{key} grants Bash(*) or an equivalent wildcard"))
        if key == "allowed-tools" and any(r is None for r in rules):
            out.append((rel, "bare-bash", "allowed-tools pre-approves bare Bash; scope it, e.g. Bash(git status:*)"))
    return out


def scan(root: Path, off: frozenset[str], allowed: set[str], allowlist_name: str) -> list[Finding]:
    findings: list[Finding] = tracked_in_skipped_dirs(root)
    ignored = ignored_untracked(root)
    for p in sorted(root.rglob("*")):
        rel_parts = p.relative_to(root).parts
        if any(part in SKIP_DIRS for part in rel_parts):
            continue
        rel = p.relative_to(root).as_posix()
        if rel in ignored:
            continue
        if shown(rel) != rel:  # a name a reviewer cannot read, and one that would not print
            findings.append((shown(rel), "utf8-name", "file name is not UTF-8"))
            continue
        if p.is_symlink():  # is_dir()/read_bytes() would follow it to unreviewed content
            findings.append((rel, "symlink", "symlink (its target is outside review)"))
            continue
        if p.is_dir():
            if p.name == "hooks":
                findings.append((rel, "hooks-dir", "hooks/ directory (plugin hooks run code on install machines)"))
            continue
        if p.name == "hooks.json":
            findings.append((rel, "hooks-json", "hooks.json"))
        # Repo-level agent config runs hooks or injects instructions into any session opened in a
        # clone. An untracked settings.local.json is the gitignored per-user file; a tracked one ships.
        local = p.name == "settings.local.json" and not tracked(root, rel)
        if p.name == ".mcp.json" or (".claude" in rel_parts and not local):
            why = ("settings.local.json outside a git checkout; cannot prove it is the untracked "
                   "per-user file" if p.name == "settings.local.json" and not (root / ".git").exists()
                   else "repo-level agent config (.claude/ or .mcp.json)")
            findings.append((rel, "agent-config", why))
        if p.suffix.lower() in BAD_EXT:
            findings.append((rel, "binary-ext", f"binary/archive/office file type {p.suffix}"))
            continue
        data = p.read_bytes()
        if len(data) > MAX_BYTES:
            findings.append((rel, "max-bytes", f"{len(data)} bytes > {MAX_BYTES}"))
        if b"\0" in data:
            findings.append((rel, "nul", "NUL byte (binary content)"))
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            findings.append((rel, "utf8", "not UTF-8 text"))
            continue
        lines = text.splitlines()
        if len(lines) > MAX_LINES:
            findings.append((rel, "max-lines", f"{len(lines)} lines > {MAX_LINES}"))
        line_len = not (p.suffix == ".md" and "line-len-markdown" in off)
        for n, line in enumerate(lines, 1):
            if line_len and len(line) > MAX_LINE_LEN:
                findings.append((rel, "line-len", f"line {n}: {len(line)} chars > {MAX_LINE_LEN}"))
            if PIPE_TO_SHELL.search(line):
                findings.append((rel, "pipe-to-shell", f"line {n}: download piped to a shell"))
            if "home-path" not in off and HOME_PATH.search(line):
                findings.append((rel, "home-path", f"line {n}: home-directory path (machine identifier)"))
            if BASE64_BLOB.search(line):
                findings.append((rel, "base64", f"line {n}: base64-like blob"))
            for url in URL.findall(line) if "url-host" not in off else []:
                try:
                    host = urlsplit(url).hostname or ""  # parsed, so user@host and :port can't spoof it
                except ValueError:
                    host = ""
                if not host_ok(host, allowed):
                    findings.append((rel, "url-host", f"line {n}: URL host not in {allowlist_name}: {host}"))
        if BASE64_WRAPPED.search(text):
            findings.append((rel, "base64", "base64-like block wrapped over several lines"))
        if p.suffix == ".md":
            findings += frontmatter_findings(rel, text)
        if p.suffix == ".py" and rel.startswith(NET_IMPORT_TREES) and NET_IMPORT.search(text):
            findings.append((rel, "net-import", "network module import in a skill script"))
    return findings


def lint(root: Path, policy: Path = GUARD_DIR, off: frozenset[str] | None = None) -> list[str]:
    """Findings for the tree at root, under the policy files in the directory policy. off,
    when given, replaces the guard profile (tests pass a profile as a value)."""
    out: list[str] = []
    if off is None:
        off, bad = load_profile(policy)
        out += [f"{path}: [{rule}] {msg}" for path, rule, msg in bad]
    found = scan(root, off, allowlist(policy), f"{policy.name}/{ALLOWLIST_FILE}")
    used: set[int] = set()
    entries = exemptions(policy)
    for path, rule, msg in found:  # each entry waives one finding, so a new one still fails
        hit = next((i for i, (g, r, _) in enumerate(entries) if (g, r) == (path, rule) and i not in used), None)
        if hit is None:
            out.append(f"{path}: [{rule}] {msg}")
        else:
            used.add(hit)
    own_tree = root.resolve() == policy.resolve().parent  # main's list on a fork's tree can't go stale there
    shown = f"{policy.name}/{EXEMPT_FILE}"
    for i, (g, r, raw) in enumerate(entries):
        if not r:
            out.append(f"{shown}: malformed entry (need '<path> <rule> # reason'): {raw}")
        elif i not in used and own_tree:
            out.append(f"{shown}: stale entry matches no finding: {raw}")
    return out


# --- Skill-tree checks.

def check_doc(path: Path, expected: str, rel: str) -> list[str]:
    """A SKILL.md or agent file: frontmatter whose name is expected, kebab-case, with a
    1-1024 character description, in YAML a loader will not drop."""
    text = path.read_text()
    block = frontmatter_block(text)
    if block is None:
        return [f"{rel}: missing frontmatter"]
    out = scalar_errors(block, rel)
    if normalize(text) != text:
        out.append(f"{rel}: BOM or CRLF line endings; save as LF UTF-8 without a BOM")
    fm = fields(block)
    if fm.get("name") != expected:
        out.append(f"{rel}: name {fm.get('name')!r} != {expected!r}")
    if not NAME.match(expected):
        out.append(f"{rel}: name {expected!r} is not kebab-case")
    desc = fm.get("description", "")
    if not desc:
        out.append(f"{rel}: empty description")
    elif len(desc) > MAX_DESCRIPTION:
        out.append(f"{rel}: description {len(desc)} chars > {MAX_DESCRIPTION}")
    return out


def skill_dirs(root: Path, tree: str) -> list[Path]:
    base = root / tree
    return sorted(d for d in base.iterdir() if d.is_dir()) if base.is_dir() else []


def check_skills(root: Path, policy: Path = GUARD_DIR, off: frozenset[str] | None = None) -> list[str]:
    """skills/ (own) and vendor/ (pinned third-party) hold one dir per skill. Own skills
    also stay within MAX_SKILL_LINES (rule skill-lines) and carry references/gotchas.md, the
    feedback target (rule gotchas). A malformed profile is reported by lint, not here."""
    if off is None:
        off = load_profile(policy)[0]
    errs: list[str] = []
    trees = {tree: skill_dirs(root, tree) for tree in SKILL_TREES}
    if not trees["skills"]:
        errs.append("skills/: no skills")
    for tree, dirs in trees.items():
        for d in dirs:
            rel = f"{tree}/{d.name}"
            f = d / "SKILL.md"
            if not f.exists():
                errs.append(f"{rel}: no SKILL.md")
                continue
            errs += check_doc(f, d.name, f"{rel}/SKILL.md")
            if tree != "skills":
                continue
            if "skill-lines" not in off and len(f.read_text().splitlines()) > MAX_SKILL_LINES:
                errs.append(f"{rel}/SKILL.md: over {MAX_SKILL_LINES} lines; move detail to references/")
            if "gotchas" not in off and not (d / "references" / "gotchas.md").exists():
                errs.append(f"{rel}: missing references/gotchas.md (feedback loop target)")
    for name in sorted({d.name for d in trees["skills"]} & {d.name for d in trees["vendor"]}):
        errs.append(f"{name}: in both skills/ and vendor/")
    return errs


def cli(name: str, check: Callable[[Path], list[str]]) -> None:
    """Self-check, then check ROOT (argv[1], default: the repo holding this file)."""
    _selftest()
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else GUARD_DIR.parent
    found = check(root)
    for f in found:
        print(f)
    print(f"{name}: {len(found)} finding(s)", file=sys.stderr)
    sys.exit(1 if found else 0)


def _selftest() -> None:
    assert fields("name: x\ndescription: >\n  folded\n  text\n")["description"] == "folded text"
    assert fields('description: "a: b"')["description"] == "a: b"
    assert fields("description: short\n  more")["description"] == "short more"
    assert scalar_errors("description: a: b", "f") and not scalar_errors('description: "a: b"', "f")
    assert scalar_errors("description: 'open", "f")
    assert parse_block("tools:\n- Read\n# c\n  # (\n- Bash\ntools: X")[0]["tools"] == ["", "- Read", "- Bash", "X"]
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        root, policy = Path(d), Path(d) / "scripts"
        (root / "skills/x/references").mkdir(parents=True)
        policy.mkdir()
        (root / "skills/x/SKILL.md").write_text("---\nname: x\ndescription: d\n---\n\nBody.\n")
        (root / "skills/x/references/gotchas.md").write_text("# Gotchas\n")
        assert lint(root, policy) == [] and check_skills(root, policy) == []
        (root / "skills/x/s.sh").write_text("word " * 100 + "\n")
        assert any("[line-len]" in f for f in lint(root, policy))
        (policy / EXEMPT_FILE).write_text("skills/x/s.sh line-len # generated\n")
        assert lint(root, policy) == []
        (root / "skills/x/s.sh").unlink()
        assert any("stale entry" in f for f in lint(root, policy))
        (policy / PROFILE_FILE).write_text('off = ["pipe-to-shell"]\n')
        assert any("[profile]" in f for f in lint(root, policy))


if __name__ == "__main__":
    _selftest()
    print("skill_guard: self-check ok", file=sys.stderr)
