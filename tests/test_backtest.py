from pathlib import Path
from unittest.mock import patch

import pytest
import requests

from pmarb.backtest import paper_result, replay


def test_replay_keeps_previous_output_when_the_simulator_fails(tmp_path):
    block = tmp_path / "block"
    block.mkdir()
    for name in ("sel.parquet", "ch.parquet", "tr.parquet", "bk.parquet"):
        (block / name).touch()
    output = tmp_path / "result.jsonl"
    output.write_text("previous result\n")

    def fail(command, *, cwd, check):
        assert cwd == block and check
        Path(command[-1]).write_text("partial result\n")
        raise OSError("simulator failed")

    with patch("pmarb.backtest.subprocess.run", side_effect=fail), pytest.raises(OSError):
        replay("maker", block, output)
    assert output.read_text() == "previous result\n"


def test_railway_reader_uses_the_existing_authenticated_run_endpoint():
    with patch("pmarb.backtest.requests.get") as get:
        get.return_value.status_code = 200
        get.return_value.json.return_value = [{"ts": 101}]
        result = paper_result("https://paper.example", "test-token", "options", "equity", 100, 20)
    assert result == [{"ts": 101}]
    get.assert_called_once_with(
        "https://paper.example/equity",
        params={"run": "options", "since": 100, "limit": 20},
        headers={"Authorization": "Bearer test-token"},
        timeout=20,
        allow_redirects=False,
    )


def test_railway_reader_rejects_redirects_and_plain_http():
    with patch("pmarb.backtest.requests.get") as get:
        with pytest.raises(ValueError, match="HTTPS origin"):
            paper_result("http://paper.example", "test-token", "farm", "status", 0, 500)
        get.assert_not_called()
        response = requests.Response()
        response.status_code = 302
        get.return_value = response
        with pytest.raises(ValueError, match="302"):
            paper_result("https://paper.example", "test-token", "farm", "status", 0, 500)
