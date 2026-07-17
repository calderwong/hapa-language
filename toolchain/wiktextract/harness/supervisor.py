"""Non-executable retained reference for the trusted package supervisor."""


def supervise(*_args, **_kwargs):
    """Checkout custody never grants executable supervision authority."""

    raise PermissionError(
        "checkout supervisor execution is prohibited; use the trusted launcher"
    )
