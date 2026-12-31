"""Command-line entry points for processing and validating documents."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from .config import Settings
from .engine import run_document
from .validation import validate_document_file


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pdf-engine")
    commands = parser.add_subparsers(dest="command", required=True)

    process = commands.add_parser("process", help="process one or more PDF or image files")
    process.add_argument("inputs", nargs="+", type=Path)
    process.add_argument("--output-dir", type=Path)
    process.add_argument("--resume", action="store_true", help="reuse completed pages from prior output")
    process.add_argument(
        "--password-env",
        default="PDF_ENGINE_PDF_PASSWORD",
        help="environment variable containing a PDF password, if needed",
    )

    validate = commands.add_parser("validate", help="validate an existing canonical document JSON")
    validate.add_argument("document_json", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=os.environ.get("PDF_ENGINE_LOG_LEVEL", "WARNING").upper(),
        format="%(levelname)s %(name)s %(message)s",
    )
    if args.command == "validate":
        errors = validate_document_file(args.document_json)
        if errors:
            print(json.dumps({"valid": False, "errors": errors}, ensure_ascii=False))
            return 1
        print(json.dumps({"valid": True, "path": str(args.document_json)}, ensure_ascii=False))
        return 0

    settings = Settings.from_env()
    output_dir = args.output_dir or settings.output_dir
    password = os.environ.get(args.password_env) or None
    summaries = []
    failed = False
    for source in args.inputs:
        try:
            document = run_document(
                source,
                output_dir,
                settings=settings,
                password=password,
                resume=args.resume,
            )
            destination = output_dir / document["document"]["document_id"]
            summaries.append(
                {
                    "source": str(source),
                    "document_id": document["document"]["document_id"],
                    "status": document["document"]["status"],
                    "page_count": document["document"]["page_count"],
                    "output_dir": str(destination),
                }
            )
            failed = failed or document["document"]["status"] != "completed"
        except Exception as exc:
            failed = True
            summaries.append(
                {
                    "source": str(source),
                    "status": "failed",
                    "error_type": type(exc).__name__,
                }
            )
    print(json.dumps({"documents": summaries}, ensure_ascii=False, indent=2))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
