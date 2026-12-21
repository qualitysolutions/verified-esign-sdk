#!/usr/bin/env python3
"""Dependency gate: pip-audit on the pinned requirements, before the image build.

Fails when a dependency has a known vulnerability that has a fixed release,
unless the vulnerability is accepted in .pip-audit-ignore.toml. Vulnerabilities
without any fixed release are printed but do not fail (same rule as the Trivy
image gate's ignore-unfixed). An accepted entry needs an id, a statement and an
expires date; an expired entry fails the gate until it is renewed or removed.

    python .github/scripts/pip_audit_gate.py requirements.lock.txt [more files]
    python .github/scripts/pip_audit_gate.py .     # a pyproject.toml project

Fully pinned files (every requirement ==, as in a pip-compile lock) are audited
as written, without resolution. Anything else is resolved by pip first.
Needs pip-audit installed in the same interpreter. Stdlib only otherwise.
The same file is used in every Python repo; keep the copies identical.
"""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

IGNORE_FILE = Path(".pip-audit-ignore.toml")


def load_ignores(path: Path, today: dt.date) -> tuple[dict[str, dict], list[str]]:
    """Return (active entries by id, errors). A missing file means no entries."""
    if not path.exists():
        return {}, []
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    active: dict[str, dict] = {}
    errors: list[str] = []
    for i, entry in enumerate(data.get("ignore", [])):
        vid = entry.get("id")
        statement = (entry.get("statement") or "").strip()
        expires = entry.get("expires")
        if not vid or not statement or not isinstance(expires, dt.date):
            errors.append(f"{path} entry {i}: needs id, statement and expires (a TOML date)")
            continue
        if expires < today:
            errors.append(f"{path}: {vid} expired on {expires}; renew with a new review or remove it")
            continue
        active[vid] = entry
    return active, errors


def evaluate(report: dict, active: dict[str, dict]) -> tuple[list[str], list[str], list[str]]:
    """Split findings into (failures, accepted, unfixed) lines."""
    failures: list[str] = []
    accepted: list[str] = []
    unfixed: list[str] = []
    for dep in report.get("dependencies", []):
        for vuln in dep.get("vulns", []):
            ids = [vuln["id"], *vuln.get("aliases", [])]
            fixes = vuln.get("fix_versions") or []
            line = f"{dep['name']} {dep.get('version', '?')}: {vuln['id']}"
            if fixes:
                line += f" (fixed in {', '.join(fixes)})"
            hit = next((i for i in ids if i in active), None)
            if hit:
                accepted.append(f"{line}; accepted until {active[hit]['expires']}: {active[hit]['statement']}")
            elif fixes:
                failures.append(line)
            else:
                unfixed.append(f"{line}; no fixed release yet")
    return failures, accepted, unfixed


def is_fully_pinned(path: Path) -> bool:
    """True when every requirement line pins an exact version (==)."""
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-") or raw[:1].isspace():
            continue  # blank, comment, option (--hash, -r ...) or continuation line
        if "==" not in line.split(";", 1)[0]:  # ignore environment markers
            return False
    return True


def run_pip_audit(targets: list[str]) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "report.json"
        cmd = [sys.executable, "-m", "pip_audit", "--strict",
               "--progress-spinner", "off", "--format", "json", "--output", str(out)]
        if len(targets) == 1 and Path(targets[0]).is_dir():
            cmd.append(targets[0])
        else:
            if all(is_fully_pinned(Path(f)) for f in targets):
                cmd += ["--no-deps", "--disable-pip"]
            for f in targets:
                cmd += ["--requirement", f]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        # pip-audit exits 1 when it finds vulnerabilities; any other failure leaves no report.
        if not out.exists():
            sys.stderr.write(proc.stdout + proc.stderr)
            raise SystemExit(f"pip-audit failed (exit {proc.returncode}) without a report")
        return json.loads(out.read_text(encoding="utf-8"))


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    active, errors = load_ignores(IGNORE_FILE, dt.date.today())
    report = run_pip_audit(argv)
    failures, accepted, unfixed = evaluate(report, active)
    for line in accepted:
        print(f"ACCEPTED  {line}")
    for line in unfixed:
        print(f"UNFIXED   {line}")
    for line in errors:
        print(f"ERROR     {line}")
    for line in failures:
        print(f"VULNERABLE {line}")
    n = len(report.get("dependencies", []))
    if failures or errors:
        print(f"pip-audit gate FAILED: {len(failures)} fixable vulnerabilities, "
              f"{len(errors)} ignore-file errors ({n} packages audited)")
        return 1
    print(f"pip-audit gate passed ({n} packages audited)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
