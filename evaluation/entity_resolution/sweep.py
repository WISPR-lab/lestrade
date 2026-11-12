"""
Run N independent trials for a given (k, max_days_client) pair.

Each trial independently samples k tracking IDs from the full pool (with replacement
across trials, without replacement within a trial), assigns them a synthetic user ID,
runs the device grouping heuristic, and computes BCubed precision/recall.
"""
import numpy as np
import pandas as pd

import python_core.device_grouping2.client_os_upgrades as client_os_upgrades
from python_core.device_grouping2.graph import DeviceGroupGraph


def _bcubed(df: pd.DataFrame, pred_col: str) -> tuple[float, float]:
    same_per_inst = df.groupby([pred_col, "tracking_id"]).transform("size")
    precision = float((same_per_inst / df.groupby(pred_col).transform("size")).mean())
    recall = float((same_per_inst / df.groupby("tracking_id").transform("size")).mean())
    return precision, recall


def _run_trial(trial_df: pd.DataFrame, max_days_client: int, stats: dict = None) -> tuple[float, float]:
    """
    trial_df: DataFrame containing all records for K sampled tracking_ids.
    Returns (bcubed_precision, bcubed_recall).
    """
    trial_df = trial_df.copy()
    edges = client_os_upgrades.get_edges(trial_df, max_days_client=max_days_client)
    graph = DeviceGroupGraph(trial_df, pd.DataFrame(edges))

    pred = pd.Series(index=trial_df.index, dtype=object)
    for i, group in enumerate(graph.get_groups()):
        pred.loc[group.df.index] = f"group_{i}"
    trial_df["_pred"] = pred
    if stats is not None:
        per_group = trial_df.groupby("_pred")["tracking_id"].nunique()
        stats.update(n_records=len(trial_df), n_groups=len(per_group), n_mixed_groups=int((per_group > 1).sum()))
    return _bcubed(trial_df, "_pred")


def _get_window_df(df: pd.DataFrame, days: int, rng: np.random.Generator) -> pd.DataFrame:
    """ Filter dataset to a random [t0, t0 + days] timestamp window. """
    t0 = rng.choice(df["timestamp"].values)
    return df[(df["timestamp"] >= t0) & (df["timestamp"] <= t0 + pd.Timedelta(days=days))]


def run_sweep(
    df: pd.DataFrame,
    k_options: list,
    max_days_options: list,
    n_trials: int,
    seed: int,
    window_days: int = None,
    trial_log: list = None,
) -> list[dict]:
    """
    Returns a list of result dicts, one per (k, max_days, trial) combination.
    Caller can aggregate however they like.
    If trial_log is given, one dict per trial is appended to it (does not touch the RNG).
    """
    rng = np.random.default_rng(seed)
    df = df.copy()
    if not pd.api.types.is_datetime64_any_dtype(df["timestamp"]):
        df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")
    df = df.dropna(subset=["timestamp"])

    all_ids = df["tracking_id"].dropna().unique()
    print(f"\nPool: {len(all_ids)} unique tracking IDs")
    print(f"Sweep: K={k_options}, max_days={max_days_options}, {n_trials} trials each (window_days={window_days})\n")

    results = []
    total_cells = len(k_options) * len(max_days_options)
    cell = 0

    for k in k_options:
        if k > len(all_ids):
            print(f"  Skipping k={k}: pool only has {len(all_ids)} IDs.")
            continue
        for max_days in max_days_options:
            cell += 1
            print(f"[{cell}/{total_cells}] k={k}, max_days={max_days} — running {n_trials} trials ...")

            precisions, recalls, skips = [], [], 0
            while len(precisions) < n_trials:
                sub_df = _get_window_df(df, window_days, rng) if window_days else df
                pool = sub_df["tracking_id"].dropna().unique() if window_days else all_ids
                if len(pool) < k:
                    skips += 1
                    continue

                sampled_ids = rng.choice(pool, size=k, replace=False)
                trial_df = sub_df[sub_df["tracking_id"].isin(sampled_ids)].copy()
                stats = {} if trial_log is not None else None
                p, r = _run_trial(trial_df, max_days_client=max_days, stats=stats)
                precisions.append(p)
                recalls.append(r)
                if trial_log is not None:
                    trial_log.append({
                        "k": k,
                        "max_days_client": max_days,
                        "trial": len(precisions) - 1,
                        "bcubed_precision": p,
                        "bcubed_recall": r,
                        "sampled_ids": " ".join(map(str, sampled_ids)),
                        # the window's t0 is one of its own timestamps, so min() recovers it
                        "window_t0": sub_df["timestamp"].min() if window_days else None,
                        **stats,
                    })

            mean_p = float(np.mean(precisions))
            mean_r = float(np.mean(recalls))
            f1 = 2 * mean_p * mean_r / (mean_p + mean_r) if (mean_p + mean_r) > 0 else 0.0
            f05 = 1.25 * mean_p * mean_r / (0.25 * mean_p + mean_r) if (0.25 * mean_p + mean_r) > 0 else 0.0
            print(f"  → bcubed_precision={mean_p:.4f}  bcubed_recall={mean_r:.4f}  bcubed_f1={f1:.4f}  bcubed_f05={f05:.4f}")

            results.append({
                "k": k,
                "max_days_client": max_days,
                "n_trials": len(precisions),
                "skipped_trials": skips,
                "mean_bcubed_precision": mean_p,
                "mean_bcubed_recall": mean_r,
                "bcubed_f1": f1,
                "bcubed_f05": f05,
                "std_bcubed_precision": float(np.std(precisions)),
                "std_bcubed_recall": float(np.std(recalls)),
            })

    return results
