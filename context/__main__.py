"""Run the context layer locally: uv run -m context."""

import os

from context.server import build_server


def main() -> None:
    """Serve the seven tools over streamable HTTP on a local port."""
    server = build_server(
        port=int(os.getenv("UNDERCOVER_CONTEXT_PORT", "8006")), stateless=False
    )
    server.run(transport="streamable-http")


if __name__ == "__main__":
    main()
