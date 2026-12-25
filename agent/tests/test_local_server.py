"""Both local startup commands use the authenticated Runtime transport."""

import runpy
import sys
import warnings
from unittest.mock import Mock

import pytest

from agent import __main__ as main
from agent import service


def test_local_service_requires_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UNDERCOVER_API_KEY", raising=False)
    with pytest.raises(SystemExit, match="UNDERCOVER_API_KEY"):
        main.serve_local()


@pytest.mark.parametrize("module", ["agent", "agent.service"])
def test_local_entrypoints_use_agentcore(
    monkeypatch: pytest.MonkeyPatch, module: str
) -> None:
    run = Mock()
    monkeypatch.setenv("UNDERCOVER_API_KEY", "local-test-key")
    monkeypatch.setattr("uvicorn.run", run)
    monkeypatch.setattr(sys, "argv", [module, "--service"])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        runpy.run_module(module, run_name="__main__")
    run.assert_called_once_with("agent.entrypoint:app", host="127.0.0.1", port=8080)
    assert not hasattr(service, "app")
