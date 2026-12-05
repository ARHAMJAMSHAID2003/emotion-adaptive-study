"""Report prospective outcomes by assigned policy, weighting each participant equally."""

import json
from pathlib import Path

import pandas as pd

from hci import paths


def summarize(root: Path):
    rows = []
    for file in sorted(root.glob("*/session.json")):
        meta = json.loads(file.read_text(encoding="utf-8"))
        arm = meta.get("comparison")
        if not arm or meta["status"] != "complete" or meta["flags"]["pilot"]:
            continue
        answers = pd.read_csv(file.with_name("interactions.csv")).sort_values("attempt").drop_duplicates("query_id", keep="last")
        outcomes = answers[["quiz_correct", "reading_s", "satisfaction"]].apply(pd.to_numeric, errors="coerce")
        rows.append(dict(arm=arm["arm"], model=arm["model_sha256"], **outcomes.mean().to_dict()))
    if not rows:
        return "No completed prospective comparison sessions yet."
    return pd.DataFrame(rows).groupby(["model", "arm"]).agg(
        participants=("arm", "size"), quiz_accuracy=("quiz_correct", "mean"),
        mean_reading_seconds=("reading_s", "mean"), mean_satisfaction=("satisfaction", "mean")
    ).round(3).to_string()


if __name__ == "__main__":
    print(summarize(paths.DATA))
