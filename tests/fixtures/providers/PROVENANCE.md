# Provider fixture provenance

These fixtures are the **committed, desensitised** copies of the hosted API
responses collected during the P0 audit.  They exist so that CI can replay the
real response shapes on every run without the audit package and without any
user content.

## Chain of custody

1. **Origin.** The P0 audit package `audit/v1.1-p0/` holds the unmodified
   provider responses (`paddle_raw/*.jsonl`, `mineru_raw/mineru_pdf6p.zip`,
   `page_manifest.json`).  It is local only: `.gitignore` contains `/audit/`,
   so it is never committed and never leaves the machine it was collected on.
2. **Transform.** `build_fixtures.py` reads the audit package and rewrites
   every text fragment, formula, signed URL, log id and image path into a
   synthetic token.  Field structure, data types, coordinate shapes, array
   lengths and score semantics are preserved on purpose: those are exactly the
   facts the adapters are supposed to honour.
3. **Commit.** The transformed files and `fixtures.json` are committed under
   `tests/fixtures/providers/`.  They are the only provider evidence in the
   repository.

## What is preserved and what is replaced

| Preserved | Replaced |
|---|---|
| JSONL / ZIP member layout | recognised text (`rec_texts`, markdown, `full.md`) |
| array lengths and pairing of `rec_texts` / `rec_scores` / `rec_polys` | LaTeX formula bodies |
| pixel coordinates and `dataInfo` sizes | signed URLs and log ids |
| normalised 0–1000 bboxes and `layout.json` page geometry | image file names and image bytes |
| `layout_det_res.boxes[].score` and `model.json.score` values | the original PDF identity |

The synthetic images are generated locally by the build script; they are not
derived from the audited document.

## Integrity

`fixtures.json` records the SHA-256 and byte length of every fixture.
`tests/unit/test_provider_fixtures.py` re-computes both on every run and also
scans the fixtures for credentials, bearer tokens and signed URLs.  The test
is **never skipped**: a missing or tampered fixture fails CI.

## Rebuilding

Rebuilding requires the local audit package and is a maintainer operation:

    python tests/fixtures/providers/build_fixtures.py --audit-dir audit/v1.1-p0

The rebuild is deterministic.  If it produces a different digest, the fixture
content changed and the audit must be re-reviewed before the new digest is
committed.

## Relation to the private audit replay

* `tests/unit/test_provider_fixtures.py` — **mandatory**, never skipped, uses
  the committed fixtures.
* `tests/unit/test_real_provider_outputs.py` — **optional**, skipped when the
  audit package is absent, replays the unmodified bytes for byte-for-byte
  comparison.

CI relies on the mandatory half.  The optional half is an extra check that
runs on a machine that still has the audit package.