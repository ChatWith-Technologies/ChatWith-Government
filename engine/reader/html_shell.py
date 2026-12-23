"""Reusable fail-closed static HTML shell for ChatWith Government domains.

Enforces the ChatWith Evidence Standard at render time:
- Calm light/dark design system with keyboard & touch accessible disclosures.
- Zero accounts required; in-browser search works offline.
- Mandatory attribution and explicit coverage notes.
"""

from __future__ import annotations

import html
import shutil
from pathlib import Path
from typing import Sequence

ASSETS_DIR = Path(__file__).resolve().parent / "assets"


def escape(value: object) -> str:
    """HTML-escape any value; convert None to empty string cleanly."""
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def copy_reader_assets(dest_dir: Path) -> None:
    """Copy shared reader.css and reader.js into a domain build's assets/ directory."""
    assets_out = dest_dir / "assets"
    assets_out.mkdir(parents=True, exist_ok=True)
    for asset_name in ("reader.css", "reader.js"):
        shutil.copy2(ASSETS_DIR / asset_name, assets_out / asset_name)


def render_page(
    *,
    title: str,
    site_name: str,
    site_tagline: str,
    nav_items: Sequence[tuple[str, str, bool]],
    body_html: str,
    attribution_line: str,
    footer_note: str = "Nonpartisan public record reader. Missing data is never rendered as $0. No account required.",
    asset_prefix: str = "assets",
    home_href: str = "index.html",
) -> str:
    """Render a complete, accessible, standalone HTML5 page using the shared reader shell."""
    if not attribution_line or not attribution_line.strip():
        raise ValueError("Evidence Standard violation: attribution_line must be non-empty")

    nav_links = []
    for label, href, is_current in nav_items:
        current_attr = ' aria-current="page"' if is_current else ""
        nav_links.append(f'<a href="{escape(href)}"{current_attr}>{escape(label)}</a>')

    nav_html = "\n          ".join(nav_links)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{escape(title)} — {escape(site_name)}</title>
  <link rel="stylesheet" href="{escape(asset_prefix)}/reader.css">
</head>
<body>
  <a class="skip-link" href="#main-content">Skip to main content</a>
  <header class="site-header">
    <div class="container header-inner">
      <a class="brand" href="{escape(home_href)}">
        <span class="brand-title">{escape(site_name)}</span>
        <span class="brand-sub">{escape(site_tagline)}</span>
      </a>
      <nav class="nav-row" aria-label="Primary">
        {nav_html}
        <button id="theme-toggle" class="theme-toggle" type="button" aria-pressed="false">Dark mode</button>
      </nav>
    </div>
  </header>
  <main id="main-content" class="container">
{body_html}
  </main>
  <footer class="site-footer">
    <div class="container">
      <p><strong>Primary-source attribution:</strong> {escape(attribution_line)}</p>
      <p>{escape(footer_note)}</p>
    </div>
  </footer>
  <script src="{escape(asset_prefix)}/reader.js" defer></script>
</body>
</html>
"""
