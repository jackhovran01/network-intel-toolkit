"""Standalone runnable example demonstrating the full Network Intelligence Toolkit loop."""

from __future__ import annotations

import json
from pathlib import Path

from network_intel_toolkit.cli import run_demo_workflow


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    corpus = root / "examples" / "sample_corpus.json"
    out_dir = root / "reports"
    summary = run_demo_workflow(corpus_path=corpus, output_dir=out_dir)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"\nReports written to: {out_dir / 'demo_report.md'} and {out_dir / 'demo_report.json'}")


if __name__ == "__main__":
    main()
