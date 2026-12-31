# V1.0 Architecture Decision Record

## ADR-001: Project Boundary

PDF Recognition Engine is an independent document recognition project.
It must not import or depend on file classification, renaming, folder
organization, or file-copy workflows.

## ADR-002: Input and Output

V1.0 accepts PDF and standalone images. Canonical outputs are JSON and
Markdown. JSON is the source of truth; Markdown is generated from JSON.

## ADR-003: Cloud Policy

All files are eligible for cloud processing. This is permission, not a
requirement. Native PDF parsing is local-first. The router calls cloud
providers only when OCR or complex structure recovery is needed.

## ADR-004: Provider Roles

-   Native PDF: PyMuPDF primary, pdfplumber supplemental.
-   Ordinary OCR: PaddleOCR.
-   Regular table/form structure: PaddleOCR structure parsing
    capability.
-   Complex layout and document parsing: MinerU VLM.

Exact API SKU, endpoint, limits, pricing, and retention policies are
verified during provider integration, not hardcoded into the
architecture.

## ADR-005: Routing Granularity

Page-level routing is the default. Region-level processing is a targeted
fallback for mixed pages or isolated failures, not the default
processing unit.

Implementation note: region-level OCR is not implemented in V1.0. A hybrid
page containing native text and significant embedded visual content is sent
to MinerU at page level when configured. Reliable local text blocks are kept
and reconciled with the provider structure. If MinerU is unavailable, the
local blocks remain with a partial status and a visible warning.

## ADR-006: No Local VLM in V1.0

Xiaomi-OCR-0, GLM-OCR and other local VLM deployments are out of scope
for V1.0.

## ADR-007: Quality and Benchmark

A 100-item stratified corpus is used. Development and blind sets are
separated. No benchmark score may be claimed without human-verified
ground truth and reproducible raw results.
