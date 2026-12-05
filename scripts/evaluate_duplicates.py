"""Export and score a local duplicate-candidate review sample.

Export writes paths and fingerprints only; it never copies original media.
Review the JSON labels locally, then pass the edited manifest to ``evaluate``.
"""
from __future__ import annotations

import argparse
import getpass
import json
from pathlib import Path

from exif_turbo.data.ai_vec1_repository import AiVec1Repository
from exif_turbo.indexing.duplicate_evaluation import (
    DuplicateEvaluation,
    EvaluationOptions,
)


def _add_database_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--db", type=Path, required=True, help="Encrypted metadata database")
    parser.add_argument("--extension", type=Path, required=True, help="Vec1 extension binary")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    export = commands.add_parser("export", help="Create a reproducible local review manifest")
    _add_database_arguments(export)
    export.add_argument("--output", type=Path, required=True, help="User-chosen manifest path")
    export.add_argument("--anchors", type=int, default=100)
    export.add_argument("--neighbors", type=int, default=5)
    export.add_argument("--hard-negatives", type=int, default=5)
    export.add_argument("--similarity", type=float, default=0.90)
    export.add_argument("--nprobe", type=float, default=0.08)
    export.add_argument("--seed", type=int, default=20261204)

    evaluate = commands.add_parser(
        "evaluate", help="Import reviewed labels, validate freshness, and write metrics",
    )
    _add_database_arguments(evaluate)
    evaluate.add_argument("--manifest", type=Path, required=True, help="Reviewed JSON manifest")
    evaluate.add_argument("--output", type=Path, required=True, help="User-chosen report path")
    return parser


def main() -> int:
    parser = _parser()
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("--db must name an existing database")
    if not args.extension.is_file():
        parser.error("--extension must name a Vec1 library")
    protected_paths = {args.db.resolve(), args.extension.resolve()}
    if args.command == "evaluate":
        protected_paths.add(args.manifest.resolve())
    if args.output.resolve() in protected_paths:
        parser.error("--output must not overwrite the database, extension, or input manifest")

    options = None
    if args.command == "export":
        options = EvaluationOptions(
            anchor_count=args.anchors,
            nearest_neighbors=args.neighbors,
            hard_negatives_per_anchor=args.hard_negatives,
            similarity_threshold=args.similarity,
            nprobe=args.nprobe,
            seed=args.seed,
        )
        try:
            options.validate()
        except ValueError as exc:
            parser.error(str(exc))

    password = getpass.getpass("Database password: ")
    backend = AiVec1Repository(args.db, password, args.extension)
    try:
        backend.load()
        evaluation = DuplicateEvaluation(backend)
        if args.command == "export":
            assert options is not None
            result = evaluation.export_manifest(args.output, options=options)
            print(json.dumps({
                "manifest": str(args.output.resolve()),
                "anchors": len(result["anchor_evidence"]),
                "review_pairs": len(result["samples"]),
                "instructions": "Edit sample labels locally, then run evaluate.",
            }, indent=2))
        else:
            result = evaluation.evaluate_manifest(args.manifest, args.output)
            print(json.dumps({
                "report": str(args.output.resolve()),
                "target_retention": result["target_candidate_retention"],
                "held_out": result["splits"]["held_out"],
            }, indent=2))
    finally:
        backend.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
