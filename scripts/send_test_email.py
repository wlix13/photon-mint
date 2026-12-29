#!/usr/bin/env python3
"""Send test RFC 5322 email to local Wrangler /cdn-cgi/local/email endpoint."""

import glob
import sqlite3
import uuid
from email.message import EmailMessage
from email.utils import formatdate
from pathlib import Path

import httpx
import rich_click as click

ROOT = Path(__file__).resolve().parent.parent
MIME_MAP = {
    ".pdf": ("application", "pdf"),
    ".png": ("image", "png"),
    ".jpg": ("image", "jpeg"),
    ".jpeg": ("image", "jpeg"),
    ".webp": ("image", "webp"),
}


def _read_dev_var(name: str) -> str | None:
    dev_vars = ROOT / ".dev.vars"
    if not dev_vars.exists():
        return None
    for line in dev_vars.read_text().splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, val = stripped.split("=", 1)
        if key.strip() == name:
            cleaned = val.strip().strip('"').strip("'")
            return cleaned or None
    return None


def _discover_local_workspace() -> tuple[str | None, str | None]:
    pattern = str(ROOT / ".wrangler" / "state" / "v3" / "d1" / "**" / "*.sqlite")
    candidates = sorted(
        glob.glob(pattern, recursive=True),
        key=lambda p: Path(p).stat().st_mtime,
        reverse=True,
    )
    for path in candidates:
        conn = sqlite3.connect(path)
        try:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "push_subscriptions" not in tables or "workspaces" not in tables:
                continue
            row = conn.execute(
                "SELECT u.email, w.inbox_token"
                " FROM workspaces w JOIN users u ON u.id = w.owner_user_id"
                " LIMIT 1"
            ).fetchone()
            if row is not None:
                return str(row[0]), str(row[1])
        except sqlite3.Error:
            continue
        finally:
            conn.close()
    return None, None


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@click.option(
    "--subject",
    default="Test receipt",
    show_default=True,
    help="Email subject.",
)
@click.option(
    "--body",
    default="",
    show_default=True,
    help="Plain-text body.",
)
@click.option(
    "--attach",
    multiple=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Attachment path (PDF, PNG, JPEG, WEBP).",
)
@click.option(
    "--eml",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Raw RFC 5322 .eml file sent verbatim.",
)
@click.option(
    "--from-addr",
    default="",
    help="Envelope sender (default: local D1 owner email).",
)
@click.option(
    "--to-addr",
    default="",
    help="Recipient (default: rcpt-<token>@<domain>).",
)
@click.option(
    "--url",
    default="http://localhost:8787/cdn-cgi/local/email",
    show_default=True,
    help="Local Wrangler email endpoint URL.",
)
def main(
    subject: str,
    body: str,
    attach: tuple[Path, ...],
    eml: Path | None,
    from_addr: str,
    to_addr: str,
    url: str,
) -> None:
    """POST raw RFC 5322 email to local Wrangler email handler."""

    owner_email, inbox_token = _discover_local_workspace()
    domain = _read_dev_var("EMAIL_DOMAIN") or "local.test"
    sender = from_addr.strip() or owner_email or ""
    recipient = to_addr.strip() or (f"rcpt-{inbox_token}@{domain}" if inbox_token else "")
    if not sender or not recipient:
        raise click.ClickException(
            "Could not discover local workspace; pass --from-addr and --to-addr."
        )

    if eml is not None:
        raw_bytes = eml.read_bytes()
    else:
        msg = EmailMessage()
        msg["From"] = sender
        msg["To"] = recipient
        msg["Subject"] = subject
        msg["Date"] = formatdate(localtime=False)
        msg["Message-ID"] = f"<test-{uuid.uuid4()}@local.test>"
        msg.set_content(body)
        for path in attach:
            maintype, subtype = MIME_MAP.get(
                path.suffix.lower(),
                ("application", "octet-stream"),
            )
            msg.add_attachment(
                path.read_bytes(),
                maintype=maintype,
                subtype=subtype,
                filename=path.name,
            )
        raw_bytes = msg.as_bytes()

    click.echo(f"POST {url}?from={sender}&to={recipient} ({len(raw_bytes)} bytes)")
    response = httpx.post(
        url,
        params={"from": sender, "to": recipient},
        content=raw_bytes,
        headers={"Content-Type": "message/rfc822"},
        timeout=120,
    )
    click.echo(f"HTTP {response.status_code}")
    if response.text.strip():
        click.echo(response.text.strip())
    if response.is_error:
        raise click.ClickException(f"Request failed with HTTP {response.status_code}")


if __name__ == "__main__":
    main()
