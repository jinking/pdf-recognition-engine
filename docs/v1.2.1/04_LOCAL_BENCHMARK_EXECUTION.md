# V1.2.1 Local Four-Mode Benchmark Execution

## Preconditions

1. Check out branch `fix/v1.2.1-capability-arbitration-benchmark`.
2. Place or build `OCR_Test_Set_V1/` at the repository root. The manifest expects:
   - `OCR_Test_Set_V1/samples/`
   - `OCR_Test_Set_V1/ground_truth/`
3. Confirm that the manifest resolves all 10 sample PDFs and that the expected total is 31 pages.
4. Load PaddleOCR and MinerU credentials through the existing local environment configuration. Do not put credentials in the manifest, source tree or GitHub.
5. Check provider billing/usage limits before starting. GitHub CI does not have live provider credentials.

## Preserve the previous run

The previous raw provider outputs were intentionally excluded from Git because the `runs/` directory is large and may contain sensitive material.

If the local directory `benchmark-results/ocr-test-set-v1-v12/runs/` exists, keep it in place so the engine can reuse only cache-compatible page outputs. Back up the previous summary files before overwriting them:

```bash
mkdir -p benchmark-results/ocr-test-set-v1-v12-v120-summary
cp benchmark-results/ocr-test-set-v1-v12/report.json \
   benchmark-results/ocr-test-set-v1-v12/report.md \
   benchmark-results/ocr-test-set-v1-v12/provider-comparison.json \
   benchmark-results/ocr-test-set-v1-v12/routing-analysis.json \
   benchmark-results/ocr-test-set-v1-v12-v120-summary/
```

If the old `runs/` directory is absent, `--resume` cannot recover the previous raw provider outputs. Expect fresh provider calls.

## Execute

Run from the repository root:

```bash
uv run --python 3.12 python -m pdf_recognition_engine.benchmark \
  --v12 \
  --modes native_only,paddle_only,mineru_only,smart_routing \
  --resume \
  --result-dir benchmark-results/ocr-test-set-v1-v12 \
  benchmarks/ocr-test-set-v1.manifest.json
```

The runner loads provider configuration from `Settings.from_env()`. It writes `report.json`, `report.md`, `provider-comparison.json`, `routing-analysis.json`, per-sample results and raw run evidence.

The routing rules version is now `1.5.0`. A cached page is reused only when its input, provider/model, route and processing identity remain compatible. Do not assume that `--resume` will avoid all provider calls after this routing change.

## Record reproducibility

Record SHA-256 manifests for the input PDFs and Ground Truth before reviewing the results:

```bash
find OCR_Test_Set_V1/samples -type f -print0 | sort -z | \
  xargs -0 shasum -a 256 > benchmark-results/ocr-test-set-v1-v12/samples-sha256.txt

find OCR_Test_Set_V1/ground_truth -type f -print0 | sort -z | \
  xargs -0 shasum -a 256 > benchmark-results/ocr-test-set-v1-v12/ground-truth-sha256.txt
```

Do not upload private samples or raw provider responses to a public repository.

## Acceptance review

Verify:

- `benchmark_version` is `1.2.1`.
- The report covers 10 samples and 31 pages.
- All four modes have per-sample result files.
- Numeric results expose precision, recall and F1.
- Formula references without a matched prediction count as missing/structure errors.
- Reading-order results include block-match coverage.
- A predicted table cannot satisfy more than one Ground Truth table.
- Equal engine scores are reported as ties, not as a unique best engine.
- Smart routing is compared with the best single-engine result separately for each capability.
- Provider cost remains `null` unless reconciled with actual billing/usage data.
- Missing Ground Truth remains `not_available`; it is never inferred from provider confidence.

Do not approve production routing based on architecture tests alone. The real four-mode result must show the quality/cost trade-offs on the fixed dataset.
