#!/usr/bin/env python3
"""Run the lending market's Halmos proofs, then show that each one can fail.

    uv run --locked --only-group proofs python scripts/proofs/run.py            # proofs
    uv run --locked --only-group proofs python scripts/proofs/run.py --mutations # and mutants

The proof run passes when every ``check_`` property of the specification contracts is
proved, and every ``summary_`` property is proved on the proofs-only build
(``FOUNDRY_PROFILE=proofs``), where ``mulDiv`` returns any value. The mutation run changes
one line of the contract at a time and passes when the property named for that mutant
fails: a property no mutant can break would be vacuous.
A market mutant is killed by the property's concrete witness under ``forge test``: the
same assertions on one built state. Halmos proves the properties but takes minutes, or
times out, searching for a mutant's counterexample through ``mulDiv``. The share math
mutants and the ``summary_`` mutants are killed by Halmos itself. The source file is
restored after each mutant.

Exit status: 0 all as expected, 1 a proof failed or a mutant survived, 2 the tool failed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROJECT = ROOT / "contracts" / "cross-chain"
MARKET = PROJECT / "src" / "lending" / "LendingMarket.sol"
SPECS = PROJECT / "test" / "lending" / "proofs"
SHARES = PROJECT / "src" / "lending" / "SharesMath.sol"
SOLVER_TIMEOUT = "120s"
RESULT = re.compile(r"\[(PASS|FAIL|TIMEOUT|ERROR)\]\s+(\w+)\(.*?time: ([0-9.]+)s")
ANSI = re.compile(r"\x1b\[[0-9;]*m")

HALMOS, WITNESS = "halmos", "witness"
#: Properties with this prefix are proved on the proofs-only build.
SUMMARY = "summary_"
LIQUIDATED = "totalBorrowAssets = _floorSub(totalBorrowAssets, repaidAssets);"
WRITE_OFF = (
    "if (collateral[borrower] == 0 && borrowShares[borrower] > 0) _realizeBadDebt(borrower);"
)
PULL = "loanToken.safeTransferFrom(msg.sender, address(this), repaidAssets);"
REPAY = "totalBorrowAssets = _floorSub(totalBorrowAssets, assets);"
CEIL = ", Math.Rounding.Ceil);"
CEIL_SHARES = (
    "return Math.mulDiv(assets, totalShares + VIRTUAL_SHARES, totalAssets + VIRTUAL_ASSETS" + CEIL
)
CEIL_ASSETS = (
    "return Math.mulDiv(shares, totalAssets + VIRTUAL_ASSETS, totalShares + VIRTUAL_SHARES" + CEIL
)
# (property, killed by, file, the line to change, its replacement, which occurrence): each
# mutant must make its property fail.
MUTANTS: list[tuple[str, str, Path, str, str, int]] = [
    (
        "check_supply",
        WITNESS,
        MARKET,
        "totalSupplyAssets += assets;",
        "totalSupplyAssets += assets + 1;",
        0,
    ),
    (
        "check_withdraw",
        WITNESS,
        MARKET,
        "totalSupplyAssets -= assets;",
        "totalSupplyAssets -= assets + 1;",
        0,
    ),
    (
        "check_supplyCollateral",
        WITNESS,
        MARKET,
        "collateral[onBehalf] += assets;",
        "collateral[onBehalf] += assets + 1;",
        0,
    ),
    ("check_withdrawCollateral", WITNESS, MARKET, "collateral[msg.sender] -= assets;", "", 0),
    (
        "check_borrow",
        WITNESS,
        MARKET,
        "totalBorrowAssets += assets;",
        "totalBorrowAssets += assets + 1;",
        0,
    ),
    ("check_repayByAssets", WITNESS, MARKET, REPAY, REPAY.replace("assets)", "assets + 1)"), 0),
    ("check_repayByShares", WITNESS, MARKET, REPAY, REPAY.replace("assets)", "assets + 1)"), 0),
    ("check_accrueInterest", WITNESS, MARKET, "totalSupplyAssets += interest;", "", 0),
    (
        "check_sharesUpIsDownOrOneMore",
        HALMOS,
        SHARES,
        CEIL_SHARES,
        CEIL_SHARES.replace(CEIL, ") + 2;"),
        0,
    ),
    (
        "check_assetsUpIsDownOrOneMore",
        HALMOS,
        SHARES,
        CEIL_ASSETS,
        CEIL_ASSETS.replace(CEIL, ") + 2;"),
        0,
    ),
    (
        "summary_liquidate_cashRisesByTheRepayment",
        HALMOS,
        MARKET,
        PULL,
        PULL.replace("repaidAssets)", "repaidAssets + 1)"),
        0,
    ),
    (
        "summary_liquidate_suppliersLoseExactlyTheBadDebt",
        HALMOS,
        MARKET,
        "totalBadDebt += assets;",
        "",
        0,
    ),
    (
        "summary_liquidate_debtFallsByRepaymentAndBadDebt",
        HALMOS,
        MARKET,
        LIQUIDATED,
        LIQUIDATED.replace("repaidAssets)", "repaidAssets + 1)"),
        0,
    ),
    (
        "summary_liquidate_badDebtOnlyWhenCollateralIsGone",
        HALMOS,
        MARKET,
        WRITE_OFF,
        WRITE_OFF.replace("collateral[borrower] == 0 && ", ""),
        0,
    ),
    (
        "summary_liquidate_sharesAndCollateralAreBooked",
        HALMOS,
        MARKET,
        "collateral[borrower] = available - seized;",
        "collateral[borrower] = available;",
        0,
    ),
    # The second occurrence is the write-off in `_realizeBadDebt`; the first is `withdraw`.
    ("summary_liquidate_keepsTheInvariant", HALMOS, MARKET, "totalSupplyAssets -= assets;", "", 1),
]
#: Pure arithmetic over the specification's own variables: there is no contract line to mutate.
NO_MUTANT = {
    "check_lemma_repaymentKeepsTheInvariant",
    "check_maxDebtAtMaxLtvIsWithinLiquidationLtv",
}


def halmos(function: str | None = None, summary: bool = False) -> dict[str, tuple[str, float]]:
    """Run Halmos on the specification contracts; property name -> (status, seconds).

    ``summary`` runs the ``summary_`` properties on the proofs-only build instead.
    """
    command = [
        "halmos",
        "--forge-build-out",
        "../out-proofs" if summary else "../out",
        "--match-contract",
        "LendingMarketSpec$" if summary else "Spec$",
        "--solver-timeout-assertion",
        SOLVER_TIMEOUT,
        "--solver-threads",
        "2",
    ]
    if function:
        command += ["--function", function + r"\("]
    elif summary:
        command += ["--function", SUMMARY]
    env = {**os.environ, "FOUNDRY_PROFILE": "proofs"} if summary else None
    try:
        done = subprocess.run(
            command, cwd=PROJECT, capture_output=True, text=True, check=False, env=env
        )
    except FileNotFoundError:
        sys.exit("halmos is not installed: run this through `uv run --only-group proofs`")
    output = ANSI.sub("", done.stdout + done.stderr)
    found = {name: (status, float(seconds)) for status, name, seconds in RESULT.findall(output)}
    if not found:
        sys.stderr.write(output[-2000:])
        sys.exit(2)
    return found


def witness_fails(name: str) -> bool:
    """Whether the property's concrete witness fails under ``forge test``."""
    test = name.replace("check_", "test_witness_")
    command = ["forge", "test", "--match-contract", "LendingMarketSpecWitness", "--match-test"]
    done = subprocess.run(
        [*command, test + r"\("], cwd=PROJECT, capture_output=True, text=True, check=False
    )
    output = done.stdout + done.stderr
    if re.search(rf"\[FAIL[^\]]*\] {test}\(\)", output):
        return True
    if f"[PASS] {test}()" in output:
        return False
    sys.stderr.write(output[-2000:])
    sys.exit(2)


def mutate(path: Path, old: str, new: str, occurrence: int) -> str:
    """Replace one occurrence of ``old`` and return the original text."""
    original = path.read_text()
    parts = original.split(old)
    if len(parts) <= occurrence + 1:
        sys.exit(f"mutant does not apply: {old!r} occurrence {occurrence} is not in {path.name}")
    mutated = old.join(parts[: occurrence + 1]) + new + old.join(parts[occurrence + 1 :])
    path.write_text(mutated)
    return original


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mutations", action="store_true", help="also run every mutant")
    parser.add_argument("--json", help="write the measured results to this file")
    args = parser.parse_args()

    started = time.monotonic()
    proofs = {**halmos(), **halmos(summary=True)}
    ok = True
    # Every property written in the specification must have been run: none skipped silently.
    stated = {
        name
        for path in sorted(SPECS.glob("*.t.sol"))
        for name in re.findall(r"function ((?:check|summary)_\w+)\(", path.read_text())
    }
    if stated != set(proofs):
        print(f"stated and not run: {sorted(stated - set(proofs))}")
        ok = False
    print(f"{'property':<52} {'status':<8} seconds")
    for name, (status, seconds) in sorted(proofs.items()):
        print(f"{name:<52} {status:<8} {seconds:.2f}")
        ok &= status == "PASS"
    report: dict[str, object] = {
        "proofs": {n: {"status": s, "seconds": t} for n, (s, t) in sorted(proofs.items())},
        "proof_wall_seconds": round(time.monotonic() - started, 1),
    }

    if args.mutations:
        untested = set(proofs) - {m[0] for m in MUTANTS} - NO_MUTANT
        if untested:
            print(f"no mutant for: {', '.join(sorted(untested))}")
            ok = False
        mutants = {}
        print(f"\n{'mutant of':<52} {'status':<9} {'by':<8} line changed")
        for name, how, path, old, new, occurrence in MUTANTS:
            original = mutate(path, old, new, occurrence)
            try:
                if how == HALMOS:
                    found = halmos(name, summary=name.startswith(SUMMARY))
                    killed = found.get(name, ("MISSING", 0.0))[0] == "FAIL"
                else:
                    killed = witness_fails(name)
            finally:
                path.write_text(original)
            print(f"{name:<52} {'killed' if killed else 'SURVIVED':<9} {how:<8} {old[:50]}")
            mutants[name] = {"killed": killed, "by": how, "file": path.name, "line": old}
            ok &= killed
        report["mutants"] = mutants
        report["total_wall_seconds"] = round(time.monotonic() - started, 1)

    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print("\nall as expected" if ok else "\nFAILED: see above")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
