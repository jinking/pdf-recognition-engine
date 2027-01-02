"""Run a fixed manifest and preserve document-level raw benchmark outputs."""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import Settings
from .engine import run_document
from .utils import atomic_write


def run_manifest(
    manifest_path: str | Path,
    result_dir: str | Path,
    *,
    expected_count: int = 20,
    settings: Settings | None = None,
    resume: bool = False,
) -> dict[str, Any]:
    manifest_file = Path(manifest_path).expanduser().resolve()
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    samples = manifest.get("samples") if isinstance(manifest, dict) else manifest
    if not isinstance(samples, list) or len(samples) != expected_count:
        raise ValueError(f"Manifest must contain exactly {expected_count} samples")
    identifiers = [str(item.get("sample_id", "")) for item in samples if isinstance(item, dict)]
    if len(identifiers) != expected_count or any(not item for item in identifiers) or len(set(identifiers)) != expected_count:
        raise ValueError("Each manifest sample needs a unique, non-empty sample_id")

    destination = Path(result_dir)
    raw_dir = destination / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    config = settings or Settings.from_env()
    rows: list[dict[str, Any]] = []
    for sample in samples:
        input_path = Path(sample["path"]).expanduser()
        if not input_path.is_absolute():
            input_path = manifest_file.parent / input_path
        started = time.monotonic()
        row: dict[str, Any] = {
            "sample_id": sample["sample_id"],
            "category": sample.get("category", "unspecified"),
            "source_note": sample.get("source_note"),
            "input_path": str(input_path.resolve()),
            "input_exists": input_path.is_file(),
            "ground_truth_status": "not_provided",
        }
        try:
            document = run_document(
                input_path,
                raw_dir,
                settings=config,
                resume=resume,
            )
            output_dir = raw_dir / document["document"]["document_id"]
            raw_document_path = raw_dir / f"{sample['sample_id']}.json"
            atomic_write(
                raw_document_path,
                (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
            )
            route_counts = Counter(page.get("route", "unassigned") for page in document["pages"])
            attempts = [attempt for page in document["pages"] for attempt in page.get("processing_attempts", [])]
            row.update(
                {
                    "document_id": document["document"]["document_id"],
                    "document_status": document["document"]["status"],
                    "page_count": document["document"]["page_count"],
                    "routes": dict(route_counts),
                    "pages_completed": sum(page.get("status") == "completed" for page in document["pages"]),
                    "pages_partial": sum(page.get("status") == "partial" for page in document["pages"]),
                    "pages_failed": sum(page.get("status") == "failed" for page in document["pages"]),
                    "provider_attempts": len(attempts),
                    "provider_cost_known": all(item.get("cost") is not None for item in attempts),
                    "output_dir": str(output_dir),
                    "raw_result": str(raw_document_path),
                }
            )
        except Exception as exc:
            row.update(
                {
                    "document_status": "failed",
                    "page_count": 0,
                    "error_type": type(exc).__name__,
                }
            )
        row["duration_ms"] = int((time.monotonic() - started) * 1000)
        rows.append(row)

    result = {
        "report_version": "1.0.0",
        "created_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "manifest": str(manifest_file),
        "sample_count": len(rows),
        "ground_truth_status": "not_provided",
        "accuracy_metrics": "not_computed",
        "samples": rows,
        "acceptance": {
            "all_inputs_processed": all(item.get("input_exists") and item.get("document_status") != "failed" for item in rows),
            "all_pages_retained": all(
                item.get("page_count", 0) == item.get("pages_completed", 0) + item.get("pages_partial", 0) + item.get("pages_failed", 0)
                for item in rows
            ),
            "blind_accuracy_scored": False,
            "reason": "Human-verified ground truth is required before accuracy metrics can be computed.",
        },
    }
    destination.mkdir(parents=True, exist_ok=True)
    atomic_write(
        destination / "report.json",
        (json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
    )
    return result


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pdf-engine-benchmark")
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--result-dir", type=Path, default=Path("benchmark-results"))
    parser.add_argument("--expected-count", type=int, default=20)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--v12",
        action="store_true",
        help="run the V1.2 four-mode benchmark against supplied ground-truth directories",
    )
    parser.add_argument(
        "--modes",
        default="native_only,paddle_only,mineru_only,smart_routing",
        help="comma separated V1.2 benchmark modes",
    )
    args = parser.parse_args(argv)
    try:
        if args.v12:
            from .benchmark_v12 import MODES, run_benchmark

            modes = [mode.strip() for mode in args.modes.split(",") if mode.strip()]
            unknown = [mode for mode in modes if mode not in MODES]
            if unknown:
                raise ValueError(f"Unsupported modes: {', '.join(unknown)}")
            report = run_benchmark(
                args.manifest,
                args.result_dir,
                modes=modes,
                resume=args.resume,
            )
            print(
                json.dumps(
                    {
                        "benchmark_version": report["benchmark_version"],
                        "sample_count": report["sample_count"],
                        "modes": report["modes"],
                        "report": str(args.result_dir / "report.json"),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        result = run_manifest(
            args.manifest,
            args.result_dir,
            expected_count=args.expected_count,
            resume=args.resume,
        )
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}, ensure_ascii=False))
        return 1
    print(json.dumps({"sample_count": result["sample_count"], "report": str(args.result_dir / 'report.json'), "acceptance": result["acceptance"]}, ensure_ascii=False, indent=2))
    return 0 if result["acceptance"]["all_inputs_processed"] else 1


if __name__ == "__main__":
    sys.exit(main())
