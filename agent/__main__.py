"""Run queue work or the authenticated local AgentCore app."""

import os


def serve_local() -> None:
    """Serve the same authenticated transport used by Runtime."""
    if not os.getenv("UNDERCOVER_API_KEY"):
        raise SystemExit(
            "UNDERCOVER_API_KEY is required to start the UnderCover agent service"
        )
    import uvicorn  # noqa: PLC0415

    uvicorn.run("agent.entrypoint:app", host="127.0.0.1", port=8080)


if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--service"]:
        serve_local()
    else:
        from agent.worker import main

        main()
