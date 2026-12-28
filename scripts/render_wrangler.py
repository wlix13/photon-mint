#!/usr/bin/env python3
"""Render wrangler.jsonc from wrangler.example.jsonc with env placeholders."""

import os
import re
import sys
from pathlib import Path

import rich_click as click

ROOT = Path(__file__).resolve().parent.parent
PLACEHOLDER = re.compile(r"\$\{([A-Z][A-Z0-9_]*)(?::-([^}]*))?\}")
COMMENT = re.compile(r"^(\s*)//\s?(.*)$")


def lookup(name: str, fallback: str | None) -> str | None:
    value = os.environ.get(name)
    if value:
        return value
    if fallback is not None:
        return fallback
    return None


def render(text: str, missing: list[str]) -> str:
    def sub(match: re.Match) -> str:
        value = lookup(
            match.group(1),
            match.group(2),
        )
        if value is None:
            if match.group(1) not in missing:
                missing.append(match.group(1))
            return match.group(0)
        return value

    return PLACEHOLDER.sub(sub, text)


def render_template(template: str) -> tuple[str, list[str]]:
    missing: list[str] = []
    lines: list[str] = []
    for line in template.split("\n"):
        commented = COMMENT.match(line)
        if commented is not None:
            inner = commented.group(2)
            names = list(PLACEHOLDER.finditer(inner))
            resolvable = bool(names) and all(
                lookup(
                    name.group(1),
                    name.group(2),
                )
                is not None
                for name in names
            )
            if not resolvable:
                lines.append(line)
                continue
            lines.append(commented.group(1) + render(inner, missing))
            continue
        lines.append(render(line, missing))
    text = "\n".join(lines)
    unresolved = sorted(
        {
            match.group(1)
            for line in text.split("\n")
            if not COMMENT.match(line)
            for match in PLACEHOLDER.finditer(line)
        }
        - set(missing)
    )
    if missing:
        fail_missing(missing)
    if unresolved:
        fail_missing(unresolved)
    fail_unsafe(text)
    return text, missing


def fail_unsafe(text: str) -> None:
    active = [ln for ln in text.split("\n") if not COMMENT.match(ln)]
    workers_dev = any('"workers_dev": true' in ln for ln in active)
    has_routes = any('"routes"' in ln for ln in active)
    if workers_dev and not has_routes:
        click.echo(
            click.style("ERROR: ", fg="red", bold=True)
            + "refusing to render workers_dev=true without routes: the app trusts the "
            "cf-access-authenticated-user-email header, so it must only be published on "
            "the Cloudflare Access-covered custom domain (set PHOTON_MINT_DOMAIN and "
            "PHOTON_MINT_WORKERS_DEV=false).",
            err=True,
        )
        sys.exit(1)


def fail_missing(names: list[str]) -> None:
    click.echo(
        click.style(
            "ERROR: ",
            fg="red",
            bold=True,
        )
        + "missing values for: "
        + ", ".join(sorted(set(names)))
        + "\nSet them in the environment or add a :-fallback in the template.",
        err=True,
    )
    sys.exit(1)


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@click.option(
    "--template",
    type=click.Path(path_type=Path),
    default=ROOT / "wrangler.example.jsonc",
    show_default=True,
    help="Template file to render.",
)
@click.option(
    "--out",
    type=click.Path(path_type=Path),
    default=ROOT / "wrangler.jsonc",
    show_default=True,
    help="Output file.",
)
@click.option(
    "--check",
    is_flag=True,
    default=False,
    help="Render and compare against out, write nothing; exit 1 on drift.",
)
def main(
    template: Path,
    out: Path,
    check: bool,
) -> None:
    """Render wrangler.jsonc from template.

    ${VAR} requires value and fails render without one. ${VAR:-fallback} uses
    fallback. Commented line with all placeholders resolved becomes active,
    unresolved comment stays commented.
    """

    try:
        rendered, _ = render_template(template.read_text())
    except FileNotFoundError:
        click.echo(
            f"ERROR: cannot read {template}",
            err=True,
        )
        sys.exit(1)
    if check:
        if not out.exists():
            click.echo(
                f"ERROR: {out} does not exist",
                err=True,
            )
            sys.exit(1)
        if out.read_text() != rendered:
            click.echo(
                f"ERROR: {out} does not match the rendered template",
                err=True,
            )
            sys.exit(1)
        click.echo(f"OK: {out} matches the rendered template")
        return
    out.write_text(rendered)
    click.echo(f"Rendered {out}")


if __name__ == "__main__":
    main()
