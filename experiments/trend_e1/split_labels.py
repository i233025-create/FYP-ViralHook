"""Split the daily labels CSVs among 3 labellers, then merge their answers back.

  py -3.10 experiments/trend_e1/split_labels.py split
      -> experiments/trend_e1/labelling/labeller_<name>.csv for each name in LABELLERS

  py -3.10 experiments/trend_e1/split_labels.py merge
      -> writes `label` and `notes` back into results/labels_<date>.csv,
         prints agreement on the shared rows and precision over all days.

Each labeller file hides `trend_type` and `growth_source`, so the system's
answer does not bias the human one. OVERLAP rows go to all three labellers:
their final label is the majority vote, and they measure agreement.
"""
from __future__ import annotations

import csv
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
OUT = HERE / "labelling"
# 4 complete days (all 4 niches ran), spread over the experiment
DATES = ["2026-11-28", "2026-12-01", "2026-12-02", "2026-12-04"]
LABELLERS = ["Hashaam", "Rabeeha", "Zainab"]
OVERLAP = 10
SEED = 8
LABELS = ("trend", "not_trend")
FIELDS = ["row_id", "niche", "date", "topic", "creators", "posts",
          "video_1", "video_2", "video_3", "label", "notes"]


def row_id(date: str, row: dict) -> str:
    return f"{date}|{row['version']}|{row['niche']}|{row['rank']}"


def load_all() -> list[dict]:
    rows = []
    for date in DATES:
        with open(RESULTS / f"labels_{date}.csv", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                urls = (r["evidence_urls"].split() + ["", "", ""])[:3]
                rows.append({"row_id": row_id(date, r), "niche": r["niche"], "date": date,
                             "topic": r["topic"], "creators": r["creators"], "posts": r["posts"],
                             "video_1": urls[0], "video_2": urls[1], "video_3": urls[2],
                             "label": "", "notes": ""})
    return rows


def assignment() -> dict[str, list[dict]]:
    """The rows each labeller was given: the shared rows plus every third of the rest."""
    rows = load_all()
    rng = random.Random(SEED)
    rng.shuffle(rows)
    shared, rest = rows[:OVERLAP], rows[OVERLAP:]
    return {name: shared + rest[i::len(LABELLERS)] for i, name in enumerate(LABELLERS)}


def split() -> None:
    OUT.mkdir(exist_ok=True)
    for name, mine in assignment().items():
        mine.sort(key=lambda r: (r["niche"], r["date"], r["row_id"]))
        path = OUT / f"labeller_{name}.csv"
        if path.exists() and any(r.get("label", "").strip() for r in read(path)):
            sys.exit(f"{path} already has labels; not overwriting.")
        # utf-8-sig so Excel shows Urdu / Roman Urdu titles correctly
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS)
            w.writeheader()
            w.writerows(mine)
        print(f"{path.name}: {len(mine)} rows ({OVERLAP} shared)")


def read(path: Path) -> list[dict]:
    with open(path, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def fleiss_kappa(items: list[list[str]]) -> float:
    n = len(items[0])
    p_cat = Counter(l for it in items for l in it)
    total = len(items) * n
    pe = sum((c / total) ** 2 for c in p_cat.values())
    po = sum((sum(c * (c - 1) for c in Counter(it).values()) / (n * (n - 1))) for it in items) / len(items)
    return 1.0 if pe == 1 else (po - pe) / (1 - pe)


def merge() -> None:
    answers: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    bad = []
    # A row whose row_id no longer matches its topic was moved in a spreadsheet
    # (e.g. one column sorted on its own). Stop rather than guess where it belongs.
    truth = {r["row_id"]: r for r in load_all()}
    assigned = {name: {r["row_id"] for r in rows} for name, rows in assignment().items()}
    broken, not_theirs, missing = [], Counter(), {}
    for name in LABELLERS:
        # Returned files may be renamed (labeller_Zainab_answers.csv) or split in
        # several files (labeller_Rabeeha_ans.csv + labeller_Rabeeha_rest.csv).
        found = sorted(OUT.glob(f"labeller_{name}*.csv"))
        if not found:
            sys.exit(f"No file labeller_{name}*.csv in {OUT}")
        mine: dict[str, tuple[str, str]] = {}
        for path in found:
            for r in read(path):
                real = truth.get(r["row_id"])
                if real is None or real["topic"] != r["topic"] or real["video_1"] != r["video_1"]:
                    broken.append(f"{path.name}: row_id {r['row_id']} does not match '{r['topic'][:40]}'")
                    continue
                label = r["label"].strip().lower().replace(" ", "_").replace("-", "_")
                if not label:
                    continue
                if label not in LABELS:
                    bad.append(f"{name}: {r['row_id']} -> '{r['label']}'")
                    continue
                # Only rows given to this labeller count: a wrong file must not add votes.
                if r["row_id"] not in assigned[name]:
                    not_theirs[path.name] += 1
                    continue
                if r["row_id"] in mine and mine[r["row_id"]][0] != label:
                    broken.append(f"{name}: {r['row_id']} labelled both {mine[r['row_id']][0]} and {label}")
                mine[r["row_id"]] = (label, r["notes"].strip())
        for rid, (label, notes) in mine.items():
            answers[rid].append((name, label, notes))
        missing[name] = len(assigned[name] - set(mine))
    for fname, n in not_theirs.items():
        print(f"{fname}: {n} labelled rows belong to someone else's file; not counted.")
    for name, n in missing.items():
        if n:
            print(f"{name}: {n} of {len(assigned[name])} assigned rows have no label yet.")
    if broken:
        sys.exit("Rows moved in a spreadsheet; nothing written. Send the file again without sorting:\n  "
                 + "\n  ".join(broken))
    if bad:
        print("Labels that are not trend / not_trend (skipped):\n  " + "\n  ".join(bad))

    final: dict[str, tuple[str, str]] = {}
    shared = []
    for rid, got in answers.items():
        votes = Counter(l for _, l, _ in got).most_common()
        if len(votes) > 1 and votes[0][1] == votes[1][1]:
            print(f"Tie, left blank: {rid} {[(n, l) for n, l, _ in got]}")
            continue
        notes = "; ".join(f"{n}: {t}" for n, _, t in got if t)
        final[rid] = (votes[0][0], notes)
        if len(got) == len(LABELLERS):
            shared.append([l for _, l, _ in got])

    if shared:
        agree = sum(len(set(s)) == 1 for s in shared)
        print(f"\nShared rows labelled by all three: {len(shared)}; all agree on {agree}; "
              f"Fleiss kappa = {fleiss_kappa(shared):.2f}")

    by_type: dict[str, list[str]] = defaultdict(list)
    filled = 0
    for date in DATES:
        path = RESULTS / f"labels_{date}.csv"
        with open(path, encoding="utf-8") as f:
            reader = csv.DictReader(f)
            fields, rows = reader.fieldnames, list(reader)
        for r in rows:
            got = final.get(row_id(date, r))
            # every merge starts clean, so no label is left over from an earlier merge
            r["label"], r["notes"] = got if got else ("", "")
            filled += bool(got)
            if r["label"] in LABELS:
                by_type[r["trend_type"]].append(r["label"])
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(rows)
    print(f"Wrote {filled} labels back into results/labels_<date>.csv ({len(DATES)} files).")

    every = [l for ls in by_type.values() for l in ls]
    if every:
        def p(ls): return f"{sum(l == 'trend' for l in ls) / len(ls):.2f} ({len(ls)} rows)"
        print(f"\nPrecision over all days: {p(every)}")
        for t, ls in sorted(by_type.items()):
            print(f"  system said '{t}': human said trend in {p(ls)}")
    print("\nPer-day tables: py -3.10 experiments/trend_e1/run_e1.py --score "
          "experiments/trend_e1/results/labels_<date>.csv")


if __name__ == "__main__":
    {"split": split, "merge": merge}.get(sys.argv[1] if len(sys.argv) > 1 else "", lambda: sys.exit(__doc__))()
