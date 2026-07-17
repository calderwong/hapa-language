#!/usr/bin/env python3
"""Non-executable retained reference for the trusted package fixture boundary.

Checkout-owned Python is never imported or executed.  The only supported
entry point is ``python -m hapa_language.wiktextract_launcher``.
"""


def run_verified_launch(*_args, **_kwargs):
    """Fail closed under import, reload, global injection, or direct calls."""

    raise PermissionError(
        "checkout harness execution is prohibited; use the trusted launcher"
    )


if __name__ == "__main__":
    raise SystemExit(
        "direct harness execution is prohibited; use "
        "python -m hapa_language.wiktextract_launcher"
    )
