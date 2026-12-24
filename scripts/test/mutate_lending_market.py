"""Small mutation-testing runner for LendingMarket.sol.

Run from contracts/cross-chain. Each mutant takes about 20 s with the reduced settings:

    FOUNDRY_INVARIANT_RUNS=16 FOUNDRY_INVARIANT_DEPTH=50 FOUNDRY_FUZZ_RUNS=64 \
      python3 ../../scripts/test/mutate_lending_market.py

ONLY=6,7,15 runs just those mutant numbers. The source file is always restored.

Operators: relational (ROR), arithmetic/assignment (AOR), rounding-direction swap (RND), and
statement deletion (SDL). One mutation per mutant; each mutant runs the lending test suite.
"""

import os
import re
import subprocess
import time

SRC = "src/lending/LendingMarket.sol"
CMD = ["forge", "test", "--match-path", "test/lending/*", "--no-match-path", "*fork*"]
orig = open(SRC).read()
lines = orig.split("\n")

start = next(i for i, l in enumerate(lines) if l.strip().startswith("constructor("))
ROR = [("<=", "<"), (">=", ">"), (" < ", " <= "), (" > ", " >= "), ("==", "!="), ("!=", "==")]
AOR = [("+=", "-="), ("-=", "+="), (" + ", " - "), (" - ", " + ")]
RND = [
    ("toSharesDown", "toSharesUp"),
    ("toSharesUp", "toSharesDown"),
    ("toAssetsDown", "toAssetsUp"),
    ("toAssetsUp", "toAssetsDown"),
    ("Math.Rounding.Ceil", "Math.Rounding.Floor"),
]

mutants = []
for i in range(start, len(lines)):
    l = lines[i]
    s = l.strip()
    if (
        not s
        or s.startswith("//")
        or s.startswith("*")
        or s.startswith("emit ")
        or s.startswith("event ")
        or s.startswith("error ")
    ):
        continue
    for op, pairs in (("ROR", ROR), ("AOR", AOR), ("RND", RND)):
        for a, b in pairs:
            idx = l.find(a)
            # skip "=>" style and the `-=`/`+=` already counted by AOR for ROR pairs
            if idx >= 0 and not (op == "ROR" and a in ("<=", ">=") and l[idx - 1 : idx] in "=<>"):
                mutants.append((op, i, l, l[:idx] + b + l[idx + len(a) :]))
    if (
        s.endswith(";")
        and re.search(r"(\+=|-=|\s=\s)", s)
        and not re.match(r"(uint|int|bool|address|IERC20|IOracle|IRateModel)\b", s)
        and "revert" not in s
    ):
        mutants.append(("SDL", i, l, re.match(r"\s*", l).group(0) + "// deleted"))

print(f"{len(mutants)} mutants", flush=True)
results = []
env = dict(os.environ)
ONLY = {int(x) for x in os.environ.get("ONLY", "").split(",") if x}
try:
    for n, (op, i, before, after) in enumerate(mutants, 1):
        if ONLY and n not in ONLY:
            continue
        m = lines.copy()
        m[i] = after
        open(SRC, "w").write("\n".join(m))
        t = time.time()
        p = subprocess.run(CMD, capture_output=True, text=True, env=env, timeout=900)
        out = p.stdout + p.stderr
        if "Compiler run failed" in out or "Error (" in out and "Compiler" in out:
            status = "INVALID"
        elif p.returncode != 0:
            status = "KILLED"
        else:
            status = "SURVIVED"
        results.append(
            {
                "op": op,
                "line": i + 1,
                "before": before.strip(),
                "after": after.strip(),
                "status": status,
            }
        )
        print(
            f"[{n}/{len(mutants)}] {status:8} {op} L{i+1}: {before.strip()[:70]}  ==>  {after.strip()[:70]}  ({time.time()-t:.0f}s)",
            flush=True,
        )
finally:
    open(SRC, "w").write(orig)
valid = [r for r in results if r["status"] != "INVALID"]
killed = sum(r["status"] == "KILLED" for r in valid)
print(
    f"SCORE: {killed}/{len(valid)} killed ({100*killed/max(1,len(valid)):.1f}%), {len(results)-len(valid)} invalid"
)
