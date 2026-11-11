"""
FP Stalker entity-resolution evaluation on present-day (reduced) user agents.

FP Stalker was collected in 2015-2017, before browsers reduced the information in
their user-agent strings. This rewrites each record's userAgentHttp the way present-day
browsers report it (rules in ua_reduction_rules.json, matched on the classification of
the ORIGINAL string), checks the rewrite, then runs the unchanged run_eval from run.py on
the rewritten data. Rows are neither removed nor reordered, so with the same seed, K and
max_days grid, each run pairs trial-for-trial with a run.py run on the original data.

Reads:  evaluation/entity_resolution/data_raw/fp_stalker.duckdb  (never written)
        evaluation/entity_resolution/ua_reduction_rules.json
Writes: evaluation/entity_resolution/data_raw/fp_stalker_reduced.duckdb  (rebuilt every run)
        evaluation/entity_resolution/runs/ua_reduction_<timestamp>/{results.csv, summary.json}

Usage:
    uv run python -m evaluation.entity_resolution.ua_reduction
    uv run python -m evaluation.entity_resolution.ua_reduction --window-days 30
    uv run python -m evaluation.entity_resolution.ua_reduction --trials 1000 --window-days 30
    uv run python -m evaluation.entity_resolution.ua_reduction --no-download
"""
import argparse
import contextlib
import datetime
import json
import re
import sys
from pathlib import Path

_root = Path(__file__).resolve().parent.parent.parent
if str(_root) not in sys.path:
    sys.path.insert(0, str(_root))
# python_core/ isn't a proper package for pyodide reasons
_python_core = _root / "python_core"
if str(_python_core) not in sys.path:
    sys.path.insert(0, str(_python_core))

import duckdb
import pandas as pd
from tqdm import tqdm

import evaluation.entity_resolution.config as cf
from evaluation.entity_resolution import fetch_data
from evaluation.entity_resolution.config import (
    DB_TABLE,
    DEFAULT_N_TRIALS,
    DEFAULT_SEED,
    EXPECTED_FP_STALKER_ROWS,
    FP_STALKER_DB,
    K_OPTIONS,
    MAX_DAYS_CLIENT_OPTIONS,
    RAW_DATA_DIR,
    RUNS_DIR,
)
from evaluation.entity_resolution.run import run_eval
from python_core.device_grouping2.client_os_upgrades import (
    BASE_ATTRIBUTES,
    CLIENT_VERSION,
    OS_VERSION,
)
from python_core.field_normalization.device import normalize_device_fields
from python_core.field_normalization.user_agent import UserAgentParser

REDUCED_DB = RAW_DATA_DIR / "fp_stalker_reduced.duckdb"
RULES_PATH = Path(__file__).resolve().parent / "ua_reduction_rules.json"

EXPECTED_TRACKING_IDS = 1819
EXPECTED_RULE_COUNTS = {
    "chrome_version": 5238,
    "chrome_windows_platform": 2627,
    "chrome_macos_platform": 1621,
    "chrome_linux_platform": 317,
    "chrome_chromeos_platform": 21,
    "safari_macos_version": 394,
    "firefox_macos_version": 833,
}
EXPECTED_TOTAL_CHANGED = 6912

# heuristic's required fields, as parser keys (no attr__ prefix)
_REQUIRED = [
    c.removeprefix("attr__")
    for c in [c for c in BASE_ATTRIBUTES if c != "attr__norm__manufacturer"] + OS_VERSION + CLIENT_VERSION
]

_ua_parser = UserAgentParser()


def _parse(ua_string) -> dict:
    """Same parse + normalization as run._load."""
    return normalize_device_fields(_ua_parser.parse({"user_agent_original": ua_string or ""}))


def _apply_rules(ua_string, parsed: dict, rules: list[dict]) -> tuple[str, list[str]]:
    """Return the reduced string and the ids of the rules that changed it."""
    if not ua_string:
        return ua_string, []
    client, os_type = parsed.get("norm__client_name"), parsed.get("norm__os_type")
    out, hits = ua_string, []
    for r in rules:
        if client in r["clients"] and os_type in r["os_types"]:
            new = re.sub(r["find"], r["replace"], out)
            if new != out:
                hits.append(r["id"])
                out = new
    return out, hits


def _read_table(db: Path) -> pd.DataFrame:
    with duckdb.connect(str(db), read_only=True) as conn:
        return conn.execute(f"SELECT * FROM {DB_TABLE}").df()


def _column_types(db: Path) -> list[tuple[str, str]]:
    with duckdb.connect(str(db), read_only=True) as conn:
        return [(r[0], r[1]) for r in conn.execute(f"DESCRIBE {DB_TABLE}").fetchall()]


@contextlib.contextmanager
def _use_reduced_db():
    """Point run.py's loader at the reduced DB; restored even if the run fails."""
    saved = cf.FP_STALKER_DB
    cf.FP_STALKER_DB = REDUCED_DB
    try:
        yield
    finally:
        cf.FP_STALKER_DB = saved


def _check(name: str, ok: bool, detail: str = "") -> None:
    print(f"[CHECK] {name}: {detail} {'PASS' if ok else 'FAIL'}")
    if not ok:
        sys.exit(1)


def _build(rules: list[dict], raw: pd.DataFrame) -> tuple[dict, int, str]:
    """Rebuild REDUCED_DB from the original; return per-rule counts, total changed, build time."""
    if REDUCED_DB.resolve() == FP_STALKER_DB.resolve():
        print(f"ERROR: reduced DB path equals original DB path ({FP_STALKER_DB}). Refusing to run.")
        sys.exit(1)
    built_at = datetime.datetime.now().isoformat()
    counts = {r["id"]: 0 for r in rules}
    reduced, total = [], 0
    for ua_string in tqdm(raw["userAgentHttp"], desc="Reducing UA strings"):
        new, hits = _apply_rules(ua_string, _parse(ua_string), rules)
        reduced.append(new)
        total += bool(hits)
        for h in hits:
            counts[h] += 1

    REDUCED_DB.unlink(missing_ok=True)
    ua_df = pd.DataFrame({"ua": pd.Series(reduced, dtype=object)})
    # positional join + REPLACE keeps every other column's DuckDB type and the row order untouched
    with duckdb.connect(str(REDUCED_DB)) as conn:
        conn.execute("SET threads = 1")
        conn.execute(f"ATTACH '{FP_STALKER_DB}' AS orig (READ_ONLY)")
        conn.register("ua_df", ua_df)
        conn.execute(
            f'CREATE TABLE {DB_TABLE} AS SELECT o.* REPLACE (CAST(u.ua AS VARCHAR) AS "userAgentHttp") '
            f"FROM orig.{DB_TABLE} o POSITIONAL JOIN ua_df u"
        )

    for rid, n in counts.items():
        print(f"  {rid:<26} {n:>6}")
        if n != EXPECTED_RULE_COUNTS.get(rid):
            print(f"[WARNING] rule {rid} changed {n} records, expected {EXPECTED_RULE_COUNTS.get(rid)}")
    print(f"  {'total':<26} {total:>6} of {len(raw)}")
    if total != EXPECTED_TOTAL_CHANGED:
        print(f"[WARNING] total changed {total}, expected {EXPECTED_TOTAL_CHANGED}")
    return counts, total, built_at


def _checks(orig: pd.DataFrame, total_changed: int) -> None:
    n_ids = orig["id"].nunique()
    _check(
        "original data", len(orig) == EXPECTED_FP_STALKER_ROWS and n_ids == EXPECTED_TRACKING_IDS,
        f"{len(orig)} rows (expected {EXPECTED_FP_STALKER_ROWS}), {n_ids} tracking IDs (expected {EXPECTED_TRACKING_IDS})",
    )

    red = _read_table(REDUCED_DB)
    same_schema = _column_types(FP_STALKER_DB) == _column_types(REDUCED_DB) and len(orig) == len(red)
    others = [c for c in orig.columns if c != "userAgentHttp"]
    bad_cols = [c for c in others if not orig[c].equals(red[c])] if same_schema else others
    n_ua_diff = int((orig["userAgentHttp"].fillna("\0") != red["userAgentHttp"].fillna("\0")).sum())
    _check(
        "reduced identical except UA", same_schema and not bad_cols and n_ua_diff == total_changed,
        f"rows {len(red)}/{len(orig)}, same columns+types={same_schema}, differing other columns={bad_cols}, "
        f"UA diffs={n_ua_diff} (build total {total_changed})",
    )

    def n_missing(uas: pd.Series) -> int:
        return sum(any(not p.get(k) for k in _REQUIRED) for p in map(_parse, tqdm(uas, desc="Parsing")))

    mo, mr = n_missing(orig["userAgentHttp"]), n_missing(red["userAgentHttp"])
    _check(
        "no required field lost", mr <= mo,
        f"missing a required field: original {mo} ({100 * mo / len(orig):.2f}%), reduced {mr} ({100 * mr / len(red):.2f}%)",
    )


def main():
    parser = argparse.ArgumentParser(description="FP Stalker BCubed eval on reduced (present-day) user agents")
    parser.add_argument("--trials", "-n", type=int, default=DEFAULT_N_TRIALS,
                        help=f"Trials per (k, max_days) cell (default: {DEFAULT_N_TRIALS})")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--k", type=int, nargs="+", default=K_OPTIONS,
                        help="K values to sweep (default: %(default)s)")
    parser.add_argument("--days", type=int, nargs="+", default=MAX_DAYS_CLIENT_OPTIONS,
                        help="max_days_client values to sweep (default: %(default)s)")
    parser.add_argument("--window-days", type=int, default=None,
                        help="Filter dataset to a random N-day timestamp window before drawing K tracking_ids. None = full dataset.")
    parser.add_argument("--no-download", action="store_true",
                        help="Skip the download prompt; fail if DB is not already present")
    parser.add_argument("--no-plot", action="store_true",
                        help="Skip heatmap generation after sweep")
    parser.add_argument("--vmin", type=float, default=None,
                        help="Override default vmin for all plot gradients.")
    args = parser.parse_args()

    print("=== FP Stalker UA Reduction Evaluation ===")
    print(f"Window days: {args.window_days} | Trials per cell: {args.trials} | Seed: {args.seed}")
    print(f"K: {args.k} | max_days: {args.days}")

    if args.no_download:
        if not FP_STALKER_DB.exists():
            print(f"ERROR: --no-download set but {FP_STALKER_DB} does not exist. Run without --no-download first.")
            sys.exit(1)
    else:
        fetch_data.fetch()

    with open(RULES_PATH) as f:
        rules = json.load(f)["rules"]
    orig = _read_table(FP_STALKER_DB)
    counts, total_changed, built_at = _build(rules, orig)
    _checks(orig, total_changed)

    ts = datetime.datetime.now().isoformat().replace(":", "-").replace(".", "-")
    print("[RUN EVAL] run_eval on reduced user agents")
    with _use_reduced_db():
        run_dir, _ = run_eval(
            window_days=args.window_days,
            trials=args.trials,
            seed=args.seed,
            k_options=args.k,
            days_options=args.days,
            run_dir=RUNS_DIR / f"ua_reduction_{ts}",
            no_download=True,
            no_plot=args.no_plot,
            vmin=args.vmin,
        )

    with open(run_dir / "summary.json") as f:
        summary = json.load(f)
    summary["dataset"]["db"] = str(REDUCED_DB)
    summary["rules"] = {
        "file": RULES_PATH.name,
        "reduced_db_built_at": built_at,
        "num_rules": len(rules),
        "rules": [{"id": r["id"], "explanation": r["explanation"], "records_changed": counts[r["id"]]}
                  for r in rules],
        "total_records_changed": total_changed,
    }
    with open(run_dir / "summary.json", "w") as f:
        json.dump(summary, f, indent=4)


if __name__ == "__main__":
    main()
