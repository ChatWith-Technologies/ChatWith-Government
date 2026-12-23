# `engine/reader` — Shared Static Public Reader Shell

Provides the calm, accessible light/dark HTML5 shell (`html_shell.py`), stylesheet (`assets/reader.css`), and zero-account in-browser search/filter script (`assets/reader.js`) used by agency domain previews such as `domains/cbo/`.

- **Zero accounts required:** Search and filtering run directly in the browser.
- **Fail-closed attribution:** `render_page()` refuses to render without a primary-source attribution line.
- **Accessible by default:** Skip link, focus outlines, touch-sized `<details>` provenance disclosures, and explicit light/dark toggle.
