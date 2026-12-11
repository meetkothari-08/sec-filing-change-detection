"""Reproduce every evaluation number with one command:

    python eval/run_eval.py            # uses config/settings.yaml
    python eval/run_eval.py --embedder hashing   # embedder ablation

Writes eval/results/results.json and eval/results/results.md. Metrics without input data
(labels, spot checks, pipeline runs) are reported as "not measured", never estimated.
"""

import argparse
import logging
from pathlib import Path

from secdelta.config import load_settings
from secdelta.detect.embeddings import make_embedder
from secdelta.evaluation.runner import run_evaluation, write_results
from secdelta.storage.warehouse import Warehouse

ROOT = Path(__file__).resolve().parent


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=Path("config/settings.yaml"))
    parser.add_argument("--labels", type=Path, default=ROOT / "labels")
    parser.add_argument("--out", type=Path, default=ROOT / "results")
    parser.add_argument("--embedder", choices=["sentence_transformers", "hashing"], default=None)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    settings = load_settings(args.config)
    if args.embedder:
        settings.embeddings.backend = args.embedder
    warehouse = Warehouse(settings.paths.warehouse)
    try:
        results = run_evaluation(
            warehouse.con, settings, make_embedder(settings.embeddings), args.labels
        )
    finally:
        warehouse.close()
    json_path, md_path = write_results(results, args.out)
    print(f"Wrote {json_path} and {md_path}")


if __name__ == "__main__":
    main()
