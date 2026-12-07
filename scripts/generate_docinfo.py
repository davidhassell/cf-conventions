#!/usr/bin/env python3
"""Generate embedded HTML resources for Asciidoctor."""

import argparse
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
THEMES = ROOT / "themes"


def read_theme(filename):
    return (THEMES / filename).read_text(encoding="utf-8")


def generate_head():
    parts = []

    for mode in ("light", "dark"):
        css = read_theme(f"{mode}-theme.css")

        parts.append(
            f'<style id="theme-{mode}" '
            f'media="(prefers-color-scheme: {mode})">\n'
            f'{css}\n'
            '</style>\n'
        )

    return "\n".join(parts)


def generate_footer():
    javascript = read_theme("theme-switcher.js")

    return (
        '<div style="position: fixed; top: 1rem; '
        'right: 1rem; z-index: 999;">\n'
        '  <button onclick="toggleTheme()">'
        '&#9680; Switch theme</button>\n'
        '</div>\n\n'
        '<script>\n'
        f'{javascript}\n'
        '</script>\n'
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()

    output = args.output_dir
    output.mkdir(parents=True, exist_ok=True)

    for name, content in (
        ("docinfo.html", generate_head()),
        ("docinfo-footer.html", generate_footer()),
    ):
        path = output / name
        path.write_text(content, encoding="utf-8")
        print(f"Generated {path}")


if __name__ == "__main__":
    main()
