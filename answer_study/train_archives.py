"""Train and evaluate the demo on completed study sessions from ZIP archives."""

import argparse
import datetime as dt
import json
import tempfile
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

import joblib
import numpy as np
import pandas as pd
from sklearn.model_selection import GroupKFold

from hci.agent import dataset, features, model


def read_sessions(archives):
    examples, sessions, skipped = [], set(), []
    questions = changes = 0
    with tempfile.TemporaryDirectory() as tmp:
        for archive in archives:
            with ZipFile(archive) as z:
                for name in z.namelist():
                    folder = PurePosixPath(name).parent
                    if PurePosixPath(name).name != "session.json" or "__MACOSX" in folder.parts:
                        continue
                    session = json.loads(z.read(name))
                    if session.get("status") != "complete" or session.get("flags", {}).get("pilot"):
                        continue
                    if folder.name in sessions:
                        raise ValueError(f"Repeated session folder {folder.name}. Check for duplicate exports.")
                    sessions.add(folder.name)
                    local = Path(tmp) / str(len(sessions))
                    local.mkdir()
                    for file in ("adaptations.csv", "interactions.csv"):
                        member = str(folder / file)
                        if member in z.namelist():
                            (local / file).write_bytes(z.read(member))
                    if (local / "interactions.csv").exists():
                        questions += len(pd.read_csv(local / "interactions.csv"))
                    rows = dataset.from_folder(local)
                    if not rows:
                        skipped.append(folder.name)
                    for row in rows:
                        if row.get("choice_set"):
                            row["choice_set"] = folder.name + "/" + row["choice_set"]
                        changes += row["kind"] == "change"
                    examples.extend(rows)
    return pd.DataFrame(examples), dict(sessions=len(sessions), questions=questions, changes=changes,
                                         excluded_sessions=skipped)


def fit_candidate(df, spec):
    labels, regularization = spec
    rows = df[df.kind == "preferred"] if labels == "preferred" else df
    return model.fit(rows, C=regularization)


def splits(df, count):
    return GroupKFold(n_splits=count).split(df, groups=df.group)


def select(df):
    # Select training labels and regularization using only inner-fold participants.
    scores = {}
    for labels in ("preferred", "all"):
        for c in (0.005, 0.05, 0.5):
            spec = labels, c
            predictions = np.empty(len(df))
            for train, test in splits(df, 3):
                pipe = fit_candidate(df.iloc[train], spec)
                predictions[test] = model.predict(pipe, df.iloc[test])
            scores[spec] = model._top1(df, predictions)[0]
    return max(scores, key=scores.get)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archives", nargs="+", type=Path)
    args = parser.parse_args()
    df, report = read_sessions(args.archives)
    if df.group.nunique() < 5:
        parser.error("This five-fold evaluation requires at least five recorded participant IDs.")
    context = df.copy()
    context["state"] = df.state.map(lambda s: {k: s[k] for k in ("current", "query_type", "switches")})
    predictions = {key: np.zeros(len(df)) for key in ("model", "context_only", "popular")}
    for train, test in splits(df, 5):
        for key, frame in (("model", df), ("context_only", context)):
            training = frame.iloc[train]
            pipe = fit_candidate(training, select(training))
            predictions[key][test] = model.predict(pipe, frame.iloc[test])
        training = df.iloc[train]
        counts = training[training.reward >= 0.5].candidate.value_counts()
        predictions["popular"][test] = df.iloc[test].candidate.map(counts).fillna(0)
    metrics = {key: model._top1(df, scores)[0] for key, scores in predictions.items()}
    choices = df[df.kind == "preferred"].groupby("choice_set").reward
    sizes = choices.size()[choices.max() == 1]
    metrics["uniform_random_expected"] = float((1 / sizes).mean())
    spec = select(df)
    report.update(metrics=metrics, evaluated_questions=len(sizes), participant_groups=df.group.nunique(),
                  training_examples=len(df), selected_labels=spec[0], regularization_C=spec[1],
                  evaluation="Five participant-grouped outer folds, three inner folds for model selection")
    path = model.DEFAULT_PATH
    path.parent.mkdir(exist_ok=True)
    meta = dict(report, version=model.VERSION, looks=features.LOOKS, metrics={"examples": len(df), **metrics},
                trained=dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                popularity=df[df.reward >= 0.5].candidate.value_counts(normalize=True).to_dict(),
                source=[p.name for p in args.archives])
    joblib.dump({"pipeline": fit_candidate(df, spec), "meta": meta}, path)
    path.with_suffix(".json").write_text(json.dumps(meta, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
