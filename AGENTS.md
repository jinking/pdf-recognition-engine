# Project agent rules

## Boundary

- This repository implements PDF and standalone image recognition only.
- Do not add document classification, renaming, folder organization, file copy,
  move, or deletion workflows.
- Native PDF parsing is local-first. Cloud providers are selected per page by
  the router; never upload every page by default.
- V1.0 does not deploy a local vision-language model.
- JSON validated against `schemas/document.schema.json` is the source of truth.
  Markdown is generated only from that JSON.

## Testing and evidence

- Keep provider credentials out of source, fixtures, logs, and reports.
- Never represent a mock or an unavailable credential as a successful cloud call.
- Keep benchmark input manifests and raw per-file results. Do not claim accuracy
  without human-verified ground truth.
- Tests must use generated fixtures unless a user-authorized corpus is supplied.
- Preserve page-level failures in the output and report.

## V1.0 boundaries

- Supported input: PDF and standalone PNG, JPG/JPEG, TIFF/TIF, and WEBP.
- Canonical artifacts: `document.json`, `document.md`, and `manifest.json`.
- Providers: PyMuPDF/pdfplumber, PaddleOCR hosted API, and MinerU hosted API.
- Do not hardcode unverified cloud endpoints, model names, billing, or limits.
