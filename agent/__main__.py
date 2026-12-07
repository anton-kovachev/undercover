"""Run queue work or the durable agent service."""

if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--service"]:
        import os

        if not os.getenv("UNDERCOVER_API_KEY"):
            raise SystemExit(
                "UNDERCOVER_API_KEY is required to start the UnderCover agent service"
            )
        import uvicorn

        uvicorn.run("agent.service:app", host="127.0.0.1", port=8002)
    else:
        from agent.worker import main

        main()
