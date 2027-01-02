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
2. **Transform.** `build_fixtures.py` (sanitiser version 5.0.0) applies a
   **recursive whitelist sanitiser**: every JSON key and value is visited at
   every nesting level and only whitelisted structural keys, structural enums
   inside explicit enum fields, geometry/score numbers under whitelisted
   numeric fields, booleans/null under explicit boolean/null field whitelists
   and explicitly allowed metadata survive unchanged.  Every text fragment,
   formula, table HTML, signed URL, log id, document UUID, image member name
   and image payload is replaced by a deterministic synthetic token.  Unknown
   keys are renamed (`redacted_key_NNN`), numbers under unknown keys become
   `0`, booleans and nulls under unknown fields are dropped, unknown archive
   member names become `member-<sha12>`, duplicate archive member names are
   rejected, and path traversal / absolute member names are rejected.
   JSON is parsed with a strict parser: duplicate object keys at any nesting
   level (JSONL lines and JSON members inside ZIPs alike) are rejected before a
   dict is built, so a later value can never silently overwrite an earlier
   one.  Non-standard constants (`NaN`, `Infinity`, `-Infinity`) and floats
   that overflow to infinity (e.g. `1e999`) are rejected; the sanitiser
   replaces any surviving non-finite number with a finite zero.  ZIP archive
   comments, member comments and member extra fields are rejected unless
   empty; the MinerU builder writes fresh `ZipInfo` objects so source ZIP
   metadata is never copied into a committed fixture.
3. **Commit.** The transformed files and `fixtures.json` are committed under
   `tests/fixtures/providers/`.  They are the only provider evidence in the
   repository.

## What is preserved and what is replaced

| Preserved | Replaced |
|---|---|
| JSONL / ZIP member layout (sanitised names) | every recognised text (`rec_texts`, paragraphs, titles, `model.json` `text`/`content`, markdown, `full.md`, page-number text) |
| array lengths and pairing of `rec_texts` / `rec_scores` / `rec_polys` | every LaTeX formula (`rec_formula`, `latex`, `math_content`) |
| pixel coordinates and `dataInfo` sizes | every table HTML text node |
| normalised 0–1000 bboxes, `model.json` boxes/scores and `layout.json` page geometry | every signed URL, upload/result URL and log id |
| structural enums (types, labels, config enums) only under enum fields | document UUID and every member file name derived from it |
| whitelisted boolean / null fields and numeric flags | unknown-field booleans/nulls, unknown numeric values, image file names and image bytes (all replaced or dropped) |

The synthetic images are generated locally by the build script; they are not
derived from the audited document.

## Integrity

`fixtures.json` records the SHA-256 and byte length of every fixture.
`tests/unit/test_provider_fixtures.py` re-computes both on every run and
verifies **every key and string value at every nesting level** against the
synthetic/structural allow-list (with enum words accepted only under explicit
enum keys), checks numbers only appear under whitelisted fields, checks
booleans/nulls only appear under their explicit field whitelists, scans
**every ZIP member regardless of suffix** (including `_model.json` and unknown
binary members), rejects duplicate member names, non-finite numbers (raw text and parsed
values), duplicate JSON object keys, non-empty ZIP archive/member comments
and member extra fields, and unsafe or traversal member names, checks image bytes are the synthetic placeholder, checks no UUID or
signed URL remains, and verifies deterministic rebuild.  The mandatory tests
are **never skipped**.

## Rebuilding

Rebuilding requires the local audit package and is a maintainer operation:

    python tests/fixtures/providers/build_fixtures.py --audit-dir audit/v1.1-p0

The rebuild is deterministic (fixed JSON serialisation, sorted archive
members, fixed ZIP timestamps).  If it produces a different digest, the
fixture content changed and the audit must be re-reviewed before the new
digest is committed.  When the audit package is present the script also
compares the rebuilt fixture against every non-structural original string and
fails if any original content survives.

## Relation to the private audit replay

* `tests/unit/test_provider_fixtures.py` — **mandatory**, never skipped, uses
  the committed fixtures.  Optional audit-backed checks skip when the audit
  package is absent.
* `tests/unit/test_real_provider_outputs.py` — **optional**, skipped when the
  audit package is absent, replays the unmodified bytes for byte-for-byte
  comparison.

CI relies on the mandatory half.  The optional half is an extra check that
runs on a machine that still has the audit package.
