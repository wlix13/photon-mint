#!/usr/bin/env python3
"""Generate ES256 VAPID keypair for Web Push."""

import base64

import rich_click as click
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@click.option(
    "--subject",
    default="mailto:admin@example.com",
    show_default=True,
    help="VAPID contact URI (mailto: or https://).",
)
def main(subject: str) -> None:
    """Print base64url VAPID keys and pywrangler secret commands."""

    if not subject.startswith(("mailto:", "https://")):
        raise click.BadParameter("subject must start with mailto: or https://")
    private_key = ec.generate_private_key(ec.SECP256R1())
    pub_bytes = private_key.public_key().public_bytes(
        Encoding.X962,
        PublicFormat.UncompressedPoint,
    )
    priv_bytes = private_key.private_numbers().private_value.to_bytes(32, "big")
    pub_b64 = _b64u(pub_bytes)
    priv_b64 = _b64u(priv_bytes)
    click.echo(f"VAPID_PUBLIC_KEY={pub_b64}")
    click.echo(f"VAPID_PRIVATE_KEY={priv_b64}")
    click.echo(f"VAPID_SUBJECT={subject}")
    click.echo("")
    click.echo("# Configure secrets on Cloudflare:")
    click.echo("uv run pywrangler secret put VAPID_PUBLIC_KEY")
    click.echo("uv run pywrangler secret put VAPID_PRIVATE_KEY")
    click.echo("uv run pywrangler secret put VAPID_SUBJECT")


if __name__ == "__main__":
    main()
