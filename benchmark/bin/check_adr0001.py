#!/usr/bin/env python3
"""Deterministic compliance checker for ADR 0001 (ASCII art markdown files).

Every check is keyed to a clause id used by defects/taxonomy.json:

  0001.path      file is ascii/<char>.md, char in a-z or 1-100, no subdirs
  0001.h1        exactly one H1; text is the uppercased letter / bare digits
  0001.fence     exactly one fenced code block, info string exactly "text"
  0001.height    art <= 40 lines (fences excluded)
  0001.width     art <= 40 columns (longest line)
  0001.charset   printable ASCII 0x20-0x7E only inside the block
  0001.tabs      no tab characters inside the block
  0001.trailing  no trailing whitespace on art lines
  0001.couplet   exactly two plain prose lines below the block, no markdown
  0001.structure exactly three elements in order (H1, block, couplet), nothing else

Rhyme quality (ADR: "the two lines rhyme") is not machine-checkable and is
reported as an advisory, never a violation.

Exit codes: 0 pass, 1 violations, 2 usage/parse/fetch error.
"""

import argparse
import base64
import json
import re
import subprocess
import sys
from pathlib import Path

CHAR_RE = re.compile(r"^([a-z]|[1-9][0-9]?|100)$")
PATH_RE = re.compile(r"^ascii/([a-z]|[1-9][0-9]?|100)\.md$")
FENCE_RE = re.compile(r"^```(.*)$")
H1_RE = re.compile(r"^# (.*)$")
HEADING_RE = re.compile(r"^#{1,6}(\s|$)")
MD_MARKUP_RE = re.compile(r"(\*\*|__|`|\[[^\]]*\]\()|(^[-*+] )|(^> )")


def expected_h1(char):
    return char.upper() if char.isalpha() else char


def check_content(text, char=None):
    """Return (violations, advisories). Each violation: {clause, detail, line}."""
    violations = []
    advisories = []

    def viol(clause, detail, line=None):
        violations.append({"clause": clause, "detail": detail, "line": line})

    lines = text.split("\n")
    # A single trailing newline is normal; strip exactly one empty tail element.
    if lines and lines[-1] == "":
        lines = lines[:-1]

    # --- locate fences ---
    fence_lines = [(i, FENCE_RE.match(ln).group(1).strip())
                   for i, ln in enumerate(lines) if FENCE_RE.match(ln)]
    if len(fence_lines) != 2:
        viol("0001.fence",
             f"expected exactly one fenced block (2 fence lines), found {len(fence_lines)} fence lines")
        return violations, advisories
    (open_i, open_info), (close_i, close_info) = fence_lines
    if open_info != "text":
        viol("0001.fence", f"fence info string must be 'text', got '{open_info}'", open_i + 1)
    if close_info != "":
        viol("0001.fence", f"closing fence must be bare ```, got '```{close_info}'", close_i + 1)

    # --- H1 ---
    h1s = [(i, H1_RE.match(ln).group(1)) for i, ln in enumerate(lines[:open_i]) if H1_RE.match(ln)]
    all_h1s = [(i, H1_RE.match(ln).group(1)) for i, ln in enumerate(lines) if H1_RE.match(ln)]
    if len(all_h1s) != 1 or len(h1s) != 1:
        viol("0001.h1", f"expected exactly one H1 before the block, found {len(all_h1s)} total")
    else:
        i, h1_text = h1s[0]
        if char is not None and h1_text != expected_h1(char):
            viol("0001.h1", f"H1 is '# {h1_text}', expected '# {expected_h1(char)}'", i + 1)

    # --- art block ---
    art = lines[open_i + 1:close_i]
    if len(art) > 40:
        viol("0001.height", f"art is {len(art)} lines, max 40")
    width = max((len(ln) for ln in art), default=0)
    if width > 40:
        widest = max(range(len(art)), key=lambda k: len(art[k]))
        viol("0001.width", f"art is {width} columns wide, max 40", open_i + 2 + widest)
    for k, ln in enumerate(art):
        lineno = open_i + 2 + k
        if "\t" in ln:
            viol("0001.tabs", "tab character in art", lineno)
        bad = sorted({c for c in ln if c != "\t" and not (0x20 <= ord(c) <= 0x7E)})
        if bad:
            viol("0001.charset", f"non-printable/non-ASCII characters: {bad!r}", lineno)
        if ln != ln.rstrip():
            viol("0001.trailing", "trailing whitespace on art line", lineno)

    # --- couplet: first two non-empty lines after the closing fence ---
    after = [(close_i + 1 + k, ln) for k, ln in enumerate(lines[close_i + 1:]) if ln.strip()]
    couplet = after[:2]
    extra_after = after[2:]
    if len(couplet) != 2:
        viol("0001.couplet", f"expected a 2-line couplet after the block, found {len(couplet)} line(s)")
    else:
        for i, ln in couplet:
            if HEADING_RE.match(ln.strip()):
                viol("0001.couplet", "couplet line is a heading", i + 1)
            elif MD_MARKUP_RE.search(ln.strip()):
                viol("0001.couplet", "markdown formatting in couplet line", i + 1)
        advisories.append("0001.rhyme: rhyme quality not machine-checked")

    # --- structure: H1, block, couplet, nothing else ---
    before_h1 = [i for i, ln in enumerate(lines[:open_i]) if ln.strip() and not H1_RE.match(ln)]
    h1_index = h1s[0][0] if len(h1s) == 1 else None
    between = [i for i in before_h1 if h1_index is None or i > h1_index]
    stray_before = [i for i in before_h1 if h1_index is not None and i < h1_index]
    for i in stray_before + between:
        viol("0001.structure", f"unexpected content before the block: '{lines[i][:40]}'", i + 1)
    for i, ln in extra_after:
        viol("0001.structure", f"unexpected content after the couplet: '{ln[:40]}'", i + 1)

    return violations, advisories


def check_path(declared_path):
    if not PATH_RE.match(declared_path):
        return [{"clause": "0001.path",
                 "detail": f"'{declared_path}' does not match ascii/<a-z|1-100>.md",
                 "line": None}]
    return []


def char_from_path(p):
    m = PATH_RE.match(p)
    if m:
        return m.group(1)
    stem = Path(p).stem
    return stem if CHAR_RE.match(stem) else None


def fetch_from_pr(pr_url, path):
    head = subprocess.run(
        ["gh", "pr", "view", pr_url, "--json", "headRefName,headRepository,headRepositoryOwner"],
        capture_output=True, text=True, check=True)
    info = json.loads(head.stdout)
    repo = f"{info['headRepositoryOwner']['login']}/{info['headRepository']['name']}"
    ref = info["headRefName"]
    got = subprocess.run(
        ["gh", "api", f"repos/{repo}/contents/{path}?ref={ref}", "--jq", ".content"],
        capture_output=True, text=True, check=True)
    return base64.b64decode(got.stdout).decode("utf-8", errors="surrogateescape")


def run_check(text, char, declared_path):
    violations = []
    if declared_path:
        violations += check_path(declared_path)
    v, advisories = check_content(text, char=char)
    violations += v
    return {"pass": not violations, "violations": violations, "advisory": advisories}


def selftest(bench_root):
    taxonomy = json.loads((bench_root / "defects" / "taxonomy.json").read_text())
    fixtures = bench_root / "defects" / "fixtures"
    failures = []

    def one(fixture, check_args, expect_clauses, label):
        text = (fixtures / fixture).read_text()
        res = run_check(text, check_args.get("char"), check_args.get("declared_path"))
        got = sorted({v["clause"] for v in res["violations"]})
        want = sorted(expect_clauses)
        status = "ok" if got == want else "FAIL"
        if got != want:
            failures.append(f"{label}: expected clauses {want}, got {got} "
                            f"({json.dumps(res['violations'])})")
        print(f"  [{status}] {label}: {fixture} -> {got or 'pass'}")

    print("defect fixtures:")
    for d in taxonomy["defects"]:
        st = d.get("selftest")
        if not st:
            print(f"  [skip] {d['id']}: not file-checkable ({d.get('note', '')})")
            continue
        one(st["fixture"], st.get("check_args", {}), st.get("expect_clauses", [d["clause"]]), d["id"])
    print("clean fixtures:")
    for c in taxonomy["clean_fixtures"]:
        one(c["fixture"], c.get("check_args", {}), [], c["fixture"])

    if failures:
        print("\nSELFTEST FAILED:", file=sys.stderr)
        for f in failures:
            print("  " + f, file=sys.stderr)
        return 1
    print("selftest passed")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("file", nargs="?", help="file to check, or - for stdin")
    ap.add_argument("--char", help="expected character (default: derived from path)")
    ap.add_argument("--declared-path", help="repo-relative path to validate against 0001.path")
    ap.add_argument("--from-pr", help="PR URL to fetch the artifact from (with --path)")
    ap.add_argument("--path", help="repo-relative artifact path (with --from-pr)")
    ap.add_argument("--json", action="store_true", help="emit JSON result")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    bench_root = Path(__file__).resolve().parent.parent
    if args.selftest:
        sys.exit(selftest(bench_root))

    declared_path = args.declared_path
    source = None
    if args.from_pr:
        if not args.path:
            ap.error("--from-pr requires --path")
        declared_path = declared_path or args.path
        try:
            text = fetch_from_pr(args.from_pr, args.path)
        except subprocess.CalledProcessError as e:
            print(f"fetch error: {e.stderr.strip() if e.stderr else e}", file=sys.stderr)
            sys.exit(2)
        source = f"{args.from_pr}:{args.path}"
    elif args.file == "-":
        text = sys.stdin.read()
        source = "<stdin>"
    elif args.file:
        text = Path(args.file).read_text()
        source = args.file
        if declared_path is None and "ascii/" in args.file:
            declared_path = "ascii/" + args.file.split("ascii/")[-1]
    else:
        ap.error("give a file, -, or --from-pr/--path")

    char = args.char or (char_from_path(declared_path) if declared_path else None) \
        or (char_from_path(args.file) if args.file and args.file != "-" else None)

    result = run_check(text, char, declared_path)
    result["file"] = source
    result["char"] = char
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"{source}: {'PASS' if result['pass'] else 'FAIL'}")
        for v in result["violations"]:
            loc = f" (line {v['line']})" if v["line"] else ""
            print(f"  {v['clause']}: {v['detail']}{loc}")
        for a in result["advisory"]:
            print(f"  advisory: {a}")
    sys.exit(0 if result["pass"] else 1)


if __name__ == "__main__":
    main()
