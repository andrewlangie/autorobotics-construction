"""Train, compare and save the posture risk models.

Run from the project folder:
    .venv/bin/python -m posture.train              (Windows: .venv\\Scripts\\python -m posture.train)
    .venv/bin/python -m posture.train --if-needed  only retrain if the model is missing or was
                                                   saved by a different scikit-learn version

What it does:
  1. loads posture_cleaned.xlsx and prints the participant summary table
  2. builds 2-second windows (a new one every second) and their targets
  3. tests every algorithm with leave-one-participant-out
  4. prints each model's confusion matrix and F1 score
  5. picks the best model, retrains it on everyone, and saves it to models/
  6. writes a results report + charts to posture/results/
"""
import json
import sys
import warnings
from datetime import datetime

import joblib
import numpy as np
import pandas as pd
import sklearn

from posture import config
from posture.dataset import build_windows, load_readings, participant_summary
from posture.evaluate import classification_scores, feedback_scores, lopo_predictions, per_participant_accuracy
from posture.features import FEATURE_NAMES
from posture.models import BASELINES, MODEL_FACTORIES

TIE_MARGIN = 0.02  # macro-F1 scores this close are treated as a tie


def choose_best(results: dict) -> str:
    """Highest macro-F1 wins. Near-ties (within 0.02) are broken by the
    feedback test: more sustained-High episodes caught, then fewer false alarms."""
    candidates = {n: r for n, r in results.items() if n not in BASELINES}
    top = max(r["scores"]["macro_f1"] for r in candidates.values())
    close = [n for n, r in candidates.items() if r["scores"]["macro_f1"] >= top - TIE_MARGIN]
    return max(
        close,
        key=lambda n: (
            candidates[n]["feedback"]["episodes_caught"],
            -candidates[n]["feedback"]["false_alarms"],
            candidates[n]["scores"]["macro_f1"],
        ),
    )


def print_confusion(name: str, scores: dict) -> None:
    cm = scores["confusion_matrix"]
    print(f"\n=== {name} ===")
    print(f"balanced accuracy {scores['balanced_accuracy']:.3f} | macro F1 {scores['macro_f1']:.3f} | accuracy {scores['accuracy']:.3f}")
    print("F1 per level: " + ", ".join(f"{k} {v['f1']:.2f}" for k, v in scores["per_class"].items()))
    print("confusion matrix (rows = what really happened, columns = what the model predicted)")
    print(f"{'':>12}{'pred Low':>10}{'pred Med':>10}{'pred High':>10}")
    for lab, row in zip(config.RISK_NAMES, cm):
        print(f"{'true ' + lab:>12}" + "".join(f"{v:>10}" for v in row))


def make_charts(results: dict, best: str, out_dir) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    blue, gray, ink, muted = "#2a78d6", "#a3a29c", "#0b0b0b", "#52514e"
    names = sorted(results, key=lambda n: results[n]["scores"]["macro_f1"])
    vals = [results[n]["scores"]["macro_f1"] for n in names]
    colors = [gray if n in BASELINES else blue for n in names]

    fig, ax = plt.subplots(figsize=(9, 5.2), dpi=150)
    ax.barh(names, vals, color=colors, height=0.6)
    for i, (n, v) in enumerate(zip(names, vals)):
        tag = "   <- selected" if n == best else ""
        ax.text(v + 0.01, i, f"{v:.2f}{tag}", va="center", fontsize=9, color=ink)
    ax.set_xlim(0, 1)
    ax.set_xlabel("Macro F1 on unseen participants (higher is better)", color=muted)
    ax.set_title("Posture risk forecast: model comparison (leave-one-participant-out)", loc="left", fontsize=11, color=ink)
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="x", color="#e4e3df", linewidth=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(colors=muted, labelsize=9)
    fig.text(0.01, 0.01, "Gray = simple baselines (no machine learning). Blue = machine-learning models.", fontsize=8, color=muted)
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    fig.savefig(out_dir / "model_comparison.png")
    plt.close(fig)

    cm = np.array(results[best]["scores"]["confusion_matrix"])
    fig, ax = plt.subplots(figsize=(5, 4.3), dpi=150)
    ax.imshow(cm, cmap="Blues")
    for i in range(3):
        for j in range(3):
            ax.text(j, i, str(cm[i, j]), ha="center", va="center", fontsize=12,
                    color="white" if cm[i, j] > cm.max() * 0.55 else ink)
    ax.set_xticks(range(3), [f"pred {n}" for n in config.RISK_NAMES])
    ax.set_yticks(range(3), [f"true {n}" for n in config.RISK_NAMES])
    ax.set_title(f"{best}: confusion matrix", loc="left", fontsize=10, color=ink)
    ax.tick_params(colors=muted, labelsize=9)
    fig.tight_layout()
    fig.savefig(out_dir / "best_model_confusion_matrix.png")
    plt.close(fig)


def write_report(results, best, windows, summary, out_dir) -> None:
    lines = [
        "# Posture risk model results",
        "",
        f"Generated {datetime.now():%Y-%m-%d %H:%M} by `python -m posture.train`.",
        "",
        f"* Windows: {len(windows)} (2-second windows, one every second, from 6 participants)",
        f"* Target counts (next 2 s): " + ", ".join(
            f"{config.RISK_NAMES[k]} {int(v)}" for k, v in windows['next_level'].value_counts().sort_index().items()),
        "* Test method: leave-one-participant-out (train on 5 people, test on the 6th, x6)",
        f"* **Selected model: {best}**",
        "",
        "## Participant summary (reproduces the Summary table)",
        "",
        summary.to_markdown() if hasattr(summary, "to_markdown") else summary.to_string(),
        "",
        "## All models",
        "",
        "| Model | Balanced acc. | Macro F1 | High precision | High recall | Sustained-High episodes caught | False alarms |",
        "|---|---|---|---|---|---|---|",
    ]
    for name, r in sorted(results.items(), key=lambda kv: -kv[1]["scores"]["macro_f1"]):
        s, f = r["scores"], r["feedback"]
        hi = s["per_class"]["High"]
        lines.append(
            f"| {'**' + name + '**' if name == best else name} | {s['balanced_accuracy']:.2f} | {s['macro_f1']:.2f} | "
            f"{hi['precision']:.2f} | {hi['recall']:.2f} | {f['episodes_caught']}/{f['sustained_high_episodes']} | {f['false_alarms']} |"
        )
    lines += ["", "## Confusion matrices (rows = truth, columns = prediction; order Low, Medium, High)", ""]
    for name, r in results.items():
        lines.append(f"* {name}: `{r['scores']['confusion_matrix']}`")
    lines += ["", "![Model comparison](model_comparison.png)", "", "![Confusion matrix](best_model_confusion_matrix.png)", ""]
    (out_dir / "RESULTS.md").write_text("\n".join(lines), encoding="utf-8")


def model_is_up_to_date() -> bool:
    """True if the saved model exists and was built with the scikit-learn installed now.
    (A model saved by one scikit-learn version is not safe to load in another.)"""
    if not config.MODEL_FILE.exists() or not config.MODEL_METADATA_FILE.exists():
        return False
    try:
        saved = json.loads(config.MODEL_METADATA_FILE.read_text(encoding="utf-8")).get("sklearn_version")
    except ValueError:
        return False
    return saved == sklearn.__version__


def main() -> None:
    if "--if-needed" in sys.argv[1:]:
        if model_is_up_to_date():
            print(f"Posture model is up to date (scikit-learn {sklearn.__version__}).")
            return
        print(f"Training the posture model for scikit-learn {sklearn.__version__} (about 1 minute, only needed once)...")
    warnings.filterwarnings("ignore", category=UserWarning)
    readings = load_readings()
    summary = participant_summary(readings)
    print("Participant summary (should match the PDF):")
    print(summary.to_string())

    windows = build_windows(readings)
    y = windows["next_level"].to_numpy()
    print(f"\n{len(windows)} windows; next-2-s target counts: {np.bincount(y, minlength=3).tolist()} (Low, Medium, High)")

    results = {}
    for name, factory in MODEL_FACTORIES.items():
        preds = lopo_predictions(factory(), windows)
        results[name] = {
            "scores": classification_scores(y, preds),
            "feedback": feedback_scores(windows, preds),
            "per_participant_accuracy": per_participant_accuracy(windows, preds),
        }
        print_confusion(name, results[name]["scores"])

    best = choose_best(results)
    print(f"\nSelected model: {best}")

    model = MODEL_FACTORIES[best]()
    model.fit(windows[FEATURE_NAMES].to_numpy(), y)
    config.MODEL_DIR.mkdir(exist_ok=True)
    joblib.dump(model, config.MODEL_FILE)

    metadata = {
        "created": datetime.now().isoformat(timespec="seconds"),
        "selected_model": best,
        "selection_rule": "highest LOPO macro-F1; ties within 0.02 broken by sustained-High episodes caught, then fewer false alarms",
        "sklearn_version": sklearn.__version__,
        "features": FEATURE_NAMES,
        "labels": config.RISK_NAMES,
        "window_readings": config.WINDOW_READINGS,
        "stride_readings": config.STRIDE_READINGS,
        "sample_rate_hz": config.SAMPLE_RATE_HZ,
        "thresholds_deg": {"good_max": config.GOOD_MAX_DEG, "critical_min": config.CRITICAL_MIN_DEG},
        "high_streak_to_trigger": config.HIGH_STREAK_TO_TRIGGER,
        "n_windows": int(len(windows)),
        "class_counts": {config.RISK_NAMES[i]: int(c) for i, c in enumerate(np.bincount(y, minlength=3))},
        "participants": sorted(int(p) for p in windows["participant"].unique()),
        "results": results,
    }
    config.MODEL_METADATA_FILE.write_text(json.dumps(metadata, indent=2), encoding="utf-8")

    config.RESULTS_DIR.mkdir(exist_ok=True)
    rows = []
    for name, r in results.items():
        s, f = r["scores"], r["feedback"]
        rows.append({
            "model": name, "balanced_accuracy": s["balanced_accuracy"], "macro_f1": s["macro_f1"],
            "accuracy": s["accuracy"], "f1_low": s["per_class"]["Low"]["f1"], "f1_medium": s["per_class"]["Medium"]["f1"],
            "f1_high": s["per_class"]["High"]["f1"], "high_precision": s["per_class"]["High"]["precision"],
            "high_recall": s["per_class"]["High"]["recall"], "episodes_caught": f["episodes_caught"],
            "sustained_high_episodes": f["sustained_high_episodes"], "false_alarms": f["false_alarms"],
        })
    pd.DataFrame(rows).sort_values("macro_f1", ascending=False).round(3).to_csv(
        config.RESULTS_DIR / "model_comparison.csv", index=False)
    make_charts(results, best, config.RESULTS_DIR)
    write_report(results, best, windows, summary, config.RESULTS_DIR)
    print(f"Saved model to {config.MODEL_FILE}")
    print(f"Saved report to {config.RESULTS_DIR / 'RESULTS.md'}")


if __name__ == "__main__":
    main()
