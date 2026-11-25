"""Run queue work or the durable agent service."""

if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--service"]:
        import uvicorn

        uvicorn.run("agent.service:app", host="127.0.0.1", port=8002)
    else:
        from agent.worker import main

        main()
