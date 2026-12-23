# `engine/loaders` — Shared Agency-Agnostic Loader & Publish Helpers

Contains reusable, agency-agnostic utilities used by domain packs:
- `common.py`:
  - `validate_sha256()`: strict 64-hex provenance receipt validator.
  - `atomic_publish_dir()`: builds static previews into a fresh staging directory, verifies required outputs, and swaps atomically so removed records never leave stale orphan HTML pages behind.
