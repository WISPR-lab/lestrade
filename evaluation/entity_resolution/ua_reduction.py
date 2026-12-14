"""
FP Stalker entity-resolution evaluation on present-day (reduced) user agents.

FP Stalker was collected in 2015-2017, before browsers reduced the information in
their user-agent strings. This rewrites each record's userAgentHttp the way present-day
browsers report it (rules in ua_reduction_rules.json, matched on the classification of
the ORIGINAL string), checks the rewrite, then runs plot_all_sampling's recompute path
(all three sampling regimes through the unchanged run_eval) on the rewritten data. Output
has the same layout and keys as a plot_all_sampling run; only the description differs.

Reads:  evaluation/entity_resolution/data_raw/fp_stalker.duckdb  (never written)
        evaluation/entity_resolution/ua_reduction_rules.json
Writes: evaluation/entity_resolution/data_raw/fp_stalker_reduced.duckdb  (rebuilt every run)
        evaluation/entity_resolution/runs/ua_reduction_<timestamp>/{full,n30,n60}/{results.csv, summary.json}
        evaluation/entity_resolution/runs/ua_reduction_<timestamp>/<metric>_all_sampling.pdf
        with --both: ua_reduction_<timestamp>/{original,reduced}/... (same layout each)
                     and ua_reduction_<timestamp>/full_trial_results.csv (one row per trial)

Usage:
    uv run python -m evaluation.entity_resolution.ua_reduction --metric bcubed_f1
    uv run python -m evaluation.entity_resolution.ua_reduction --metric mean_bcubed_precision --table
    uv run python -m evaluation.entity_resolution.ua_reduction --metric bcubed_f1 --table --both
    uv run python -m evaluation.entity_resolution.ua_reduction --diff runs/ua_reduction_<timestamp>
"""
import argparse
import contextlib
import datetime
import json
import re
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

_root = Path(__file__).resolve().parent.parent.parent
if str(_root) not in sys.path:
    sys.path.insert(0, str(_root))
# python_core/ isn't a proper package for pyodide reasons
_python_core = _root / "python_core"
if str(_python_core) not in sys.path:
    sys.path.insert(0, str(_python_core))

import duckdb
import numpy as np
import pandas as pd
from tqdm import tqdm

import evaluation.entity_resolution.config as cf
from evaluation.entity_resolution import fetch_data, sweep
from evaluation.entity_resolution.config import (
    DB_TABLE,
    DEFAULT_N_TRIALS,
    DEFAULT_SEED,
    EXPECTED_FP_STALKER_ROWS,
    FP_STALKER_DB,
    RAW_DATA_DIR,
    RUNS_DIR,
)
from evaluation.entity_resolution.plot_all_sampling import (
    _METRICS,
    REGIMES,
    export_summary_csv,
    plot_all_sampling,
)
from evaluation.entity_resolution.run import run_eval
from python_core.device_grouping2.client_os_upgrades import (
    BASE_ATTRIBUTES,
    CLIENT_VERSION,
    OS_VERSION,
)
from python_core.field_normalization.device import normalize_device_fields
from python_core.field_normalization.user_agent import UserAgentParser

# v1 (fp_stalker_reduced.duckdb) used the first, narrower rules; kept untouched for the earlier runs
REDUCED_DB = RAW_DATA_DIR / "fp_stalker_reduced_v2.duckdb"
RULES_PATH = Path(__file__).resolve().parent / "ua_reduction_rules.json"

EXPECTED_TRACKING_IDS = 1819
EXPECTED_RULE_COUNTS = {
    "chrome_version": 6280,
    "chrome_windows_platform": 2914,
    "chrome_macos_platform": 1836,
    "chrome_linux_platform": 357,
    "chrome_bsd_platform": 495,
    "chrome_chromeos_platform": 32,
    "chrome_android_platform": 10,
    "vivaldi_token": 10,
    "safari_macos_version": 394,
    "safari_ipad_desktop": 30,
    "safari_ios_version": 20,
    "firefox_windows_version": 2360,
    "firefox_windows_wow64": 2230,
    "firefox_linux_cpu": 451,
    "firefox_freebsd_platform": 66,
    "firefox_macos_version": 833,
}
EXPECTED_TOTAL_CHANGED = 11557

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


@contextlib.contextmanager
def _log_trials(csv_path: Path, condition: str):
    """Append every trial of every run_sweep call to csv_path."""
    # ponytail: patches sweep.run_sweep (run_eval calls it via the module) instead of threading trial_log through plot_all_sampling and run_eval
    real = sweep.run_sweep
    regime_of = {r["window_days"]: r["key"] for r in REGIMES}

    def logged(*args, **kwargs):
        trials = []
        results = real(*args, trial_log=trials, **kwargs)
        rows = pd.DataFrame([{"condition": condition, "regime": regime_of[kwargs.get("window_days")], **t} for t in trials])
        rows.to_csv(csv_path, mode="a", header=not csv_path.exists(), index=False)
        return results

    sweep.run_sweep = logged
    try:
        yield
    finally:
        sweep.run_sweep = real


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
    reduced, total, groups = [], 0, []
    for ua_string in tqdm(raw["userAgentHttp"], desc="Reducing UA strings"):
        parsed = _parse(ua_string)
        new, hits = _apply_rules(ua_string, parsed, rules)
        reduced.append(new)
        total += bool(hits)
        groups.append((parsed.get("norm__client_name"), parsed.get("norm__os_type"), bool(hits)))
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

    # coverage by client x OS, so a large group the rules miss is visible
    cov = pd.DataFrame(groups, columns=["client", "os_type", "rewritten"])
    cov = cov.groupby(["client", "os_type"], dropna=False)["rewritten"].agg(records="size", rewritten="sum")
    cov["pct_of_data"] = (100 * cov["records"] / len(raw)).round(1)
    print("\nCoverage (largest client x OS groups):")
    print(cov.sort_values("records", ascending=False).head(25).to_string())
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
    parser = argparse.ArgumentParser(description="Plot 3-panel ER metric heatmaps across sampling regimes, on reduced user agents.")
    parser.add_argument("--metric", required="--diff" not in sys.argv, choices=list(_METRICS.keys()),
                        help="Metric to plot (e.g. bcubed_f1, mean_bcubed_precision, mean_bcubed_recall, bcubed_f05).")
    parser.add_argument("--vmin", type=float, default=None,
                        help="Override vmin for color scale.")
    parser.add_argument("--vmax", type=float, default=None,
                        help="Override vmax for color scale.")
    parser.add_argument("--vcenter", type=float, default=None,
                        help="Center point for TwoSlopeNorm (e.g. 0.85 to expand high range 0.85-1.00).")
    parser.add_argument("--gamma", type=float, default=1.0,
                        help="Gamma exponent for PowerNorm (e.g. 2.0 or 2.5 to expand high contrast).")
    parser.add_argument("--title", type=str, default=None,
                        help="Override main figure title.")
    parser.add_argument("--cmap", type=str, default="YlGnBu",
                        help="Colormap palette (default: YlGnBu. Try: viridis, YlGn, crest, magma).")
    parser.add_argument("--table", action="store_true",
                        help="Export summary table to CSV.")
    parser.add_argument("--out", type=Path, default=None,
                        help="Output file path (.pdf or .png). Ignored with --both.")
    parser.add_argument("--both", action="store_true",
                        help="Run original and reduced into original/ and reduced/ subdirs, plus full_trial_results.csv with every trial.")
    parser.add_argument("--jobs", "-j", type=int, default=1,
                        help="Run the per-regime sweeps in this many parallel processes; results are identical (default: 1)")
    parser.add_argument("--diff", type=Path, default=None,
                        help="Only compute paired reduced-minus-original diffs from an existing --both run folder.")
    args = parser.parse_args()
    if args.diff:
        _paired_diffs(args.diff)
        return

    fetch_data.fetch()
    with open(RULES_PATH) as f:
        rules = json.load(f)["rules"]
    orig = _read_table(FP_STALKER_DB)
    _, total_changed, _ = _build(rules, orig)
    _checks(orig, total_changed)

    ts = datetime.datetime.now().isoformat().replace(":", "-").replace(".", "-")
    top_dir = RUNS_DIR / f"ua_reduction_{ts}"
    if args.jobs > 1:
        _run_parallel(args, top_dir)
        return
    if not args.both:
        _run_regimes(args, "reduced", top_dir, args.out)
        return
    top_dir.mkdir(parents=True, exist_ok=True)
    trial_csv = top_dir / "full_trial_results.csv"
    for condition in ["original", "reduced"]:
        with _log_trials(trial_csv, condition):
            _run_regimes(args, condition, top_dir / condition, None)
    print(f"Per-trial results: {trial_csv}")


def _paired_diffs(run_dir: Path, n_boot: int = 2000) -> None:
    """Reduced minus original per cell over paired trials; writes <run_dir>/paired_diffs.csv."""
    df = pd.read_csv(run_dir / "full_trial_results.csv", float_precision="round_trip")
    keys = ["regime", "k", "max_days_client", "trial"]
    o = df[df.condition == "original"].set_index(keys).sort_index()
    r = df[df.condition == "reduced"].set_index(keys).sort_index()
    _check("trials paired", o.index.equals(r.index) and (o.sampled_ids == r.sampled_ids).all(), f"{len(o)} pairs")
    f1 = lambda p, q: 2 * p * q / (p + q)  # ponytail: no zero guard, BCubed P and R are always > 0
    rng = np.random.default_rng(DEFAULT_SEED)
    rows = []
    for cell, oc in o.groupby(level=[0, 1, 2]):
        rc = r.loc[oc.index]
        po, ro, pr, rr = (x.to_numpy() for x in (oc.bcubed_precision, oc.bcubed_recall, rc.bcubed_precision, rc.bcubed_recall))
        n = len(po)
        idx = rng.integers(0, n, (n_boot, n))  # F1 is taken from mean P and R, so its SE comes from a paired bootstrap
        boot_f1 = f1(pr[idx].mean(1), rr[idx].mean(1)) - f1(po[idx].mean(1), ro[idx].mean(1))
        row = dict(zip(["regime", "k", "max_days_client"], cell), n_trials=n)
        for name, d in [("precision", pr - po), ("recall", rr - ro), ("trial_f1", f1(pr, rr) - f1(po, ro))]:
            row.update({f"d_{name}": d.mean(), f"sd_{name}": d.std(ddof=1), f"se_{name}": d.std(ddof=1) / np.sqrt(n)})
        row.update(d_f1=f1(pr.mean(), rr.mean()) - f1(po.mean(), ro.mean()), se_f1=boot_f1.std(ddof=1))
        rows.append(row)
    out = pd.DataFrame(rows)
    out.to_csv(run_dir / "paired_diffs.csv", index=False)
    print(out[out.max_days_client == 90].round(4).to_string(index=False))
    print(f"Paired diffs: {run_dir / 'paired_diffs.csv'}")


def _sweep_one(condition: str, window_days: int, run_dir: Path, trial_part: Path | None) -> None:
    """One regime's run_eval, as plot_all_sampling calls it; top-level so --jobs workers can run it."""
    db = _use_reduced_db() if condition == "reduced" else contextlib.nullcontext()
    log = _log_trials(trial_part, condition) if trial_part else contextlib.nullcontext()
    with db, log:
        # no_download: main() already fetched; fetch()'s writable DuckDB open would hit the lock across workers
        run_eval(window_days=window_days, trials=DEFAULT_N_TRIALS, seed=DEFAULT_SEED, run_dir=run_dir,
                 no_download=True, no_plot=True)


def _run_parallel(args: argparse.Namespace, top_dir: Path) -> None:
    """--jobs: run every (condition, regime) sweep in worker processes, then plot/table them via _run_regimes."""
    # each run_sweep call seeds its own RNG, so running regimes in separate processes changes no result
    conditions = ["original", "reduced"] if args.both else ["reduced"]
    cond_dir = {c: top_dir / c if args.both else top_dir for c in conditions}
    jobs = [(c, r) for c in conditions for r in REGIMES]
    parts = {(c, r["key"]): top_dir / f"full_trial_results.{c}_{r['key']}.part.csv" for c, r in jobs} if args.both else {}
    top_dir.mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        futures = [pool.submit(_sweep_one, c, r["window_days"], cond_dir[c] / r["key"], parts.get((c, r["key"])))
                   for c, r in jobs]
        for future in as_completed(futures):
            future.result()
    for c in conditions:
        csvs = {r["key"]: cond_dir[c] / r["key"] / "results.csv" for r in REGIMES}
        _run_regimes(args, c, cond_dir[c], None if args.both else args.out, csvs)
    if args.both:
        # concatenated in the serial run's row order, then the per-job parts are removed
        pd.concat([pd.read_csv(p, float_precision="round_trip") for p in parts.values()]).to_csv(top_dir / "full_trial_results.csv", index=False)
        for p in parts.values():
            p.unlink()
        print(f"Per-trial results: {top_dir / 'full_trial_results.csv'}")


def _run_regimes(args: argparse.Namespace, condition: str, run_dir: Path, out: Path, regime_csvs: dict | None = None) -> None:
    """plot_all_sampling's recompute path (full/n30/n60 under run_dir) for one condition, or loads regime_csvs if given."""
    db = _use_reduced_db() if condition == "reduced" else contextlib.nullcontext()
    try:
        with db:
            out = plot_all_sampling(
                regime_dirs=regime_csvs or {},
                metric=args.metric,
                vmin=args.vmin,
                vmax=args.vmax,
                vcenter=args.vcenter,
                gamma=args.gamma,
                out=out,
                title_override=args.title,
                cmap=args.cmap,
                default_run_dir=run_dir,
            )
        print(f"Saved figure: {out}")
    finally:
        # mark whatever regimes finished, even if a later one crashed
        for regime in REGIMES if condition == "reduced" else []:
            summary_path = run_dir / regime["key"] / "summary.json"
            if summary_path.exists():
                with open(summary_path) as f:
                    summary = json.load(f)
                summary["run"]["description"] = summary["run"]["description"].replace(
                    "FP Stalker BCubed eval", "FP Stalker BCubed eval, reduced user agents", 1)
                with open(summary_path, "w") as f:
                    json.dump(summary, f, indent=4)

    if args.table:
        regime_csvs = {r["key"]: run_dir / r["key"] / "results.csv" for r in REGIMES}
        export_summary_csv(regime_csvs, out.parent / "summary_table.csv")


if __name__ == "__main__":
    main()
