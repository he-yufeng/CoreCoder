import json
import os
import stat
import sys

import pytest

from corecoder import cli, llm


@pytest.fixture
def isolated_pricing(monkeypatch, tmp_path):
    target = tmp_path / ".corecoder" / "pricing.json"
    monkeypatch.setattr(llm, "PRICING_FILE", target)

    def unexpected_init(*args, **kwargs):
        pytest.fail("offline pricing commands must not boot a run")

    monkeypatch.setattr(cli.Config, "from_env", unexpected_init)
    for name in ("LLM", "LiteLLM", "load_mcp_tools", "load_hooks"):
        monkeypatch.setattr(cli, name, unexpected_init)
    return target


def _run(monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", ["corecoder", *argv])
    cli.main()


def test_pricing_text_and_json_list_builtin_and_override(isolated_pricing, monkeypatch, capsys):
    isolated_pricing.parent.mkdir(parents=True)
    isolated_pricing.write_text(json.dumps({"custom-model": [1.25, 2.5], "gpt-4o": [1, 4]}), encoding="utf-8")
    before = isolated_pricing.read_bytes()

    _run(monkeypatch, ["--pricing", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert payload["path"] == str(isolated_pricing)
    rows = {row["model"]: row for row in payload["models"]}
    assert rows["custom-model"] == {"model": "custom-model", "input": 1.25, "output": 2.5, "source": "override"}
    assert rows["gpt-4o"] == {"model": "gpt-4o", "input": 1.0, "output": 4.0, "source": "override"}
    assert rows["gpt-5.5"]["source"] == "builtin"
    assert [row["model"] for row in payload["models"]] == sorted(rows, key=lambda name: (name.lower(), name))

    _run(monkeypatch, ["--pricing"])
    out = capsys.readouterr().out
    assert "custom-model: input $1.25 output $2.5 (override)" in out
    assert "gpt-5.5: input $5 output $30\n" in out
    assert isolated_pricing.read_bytes() == before


def test_set_price_creates_owned_file_and_preserves_other_overrides(isolated_pricing, monkeypatch, capsys):
    isolated_pricing.parent.mkdir(parents=True)
    isolated_pricing.write_text(json.dumps({"keep-me": [0.5, 1.5]}), encoding="utf-8")

    _run(monkeypatch, ["--set-price", "new-model", "0.25", "1.5"])
    assert "Saved pricing override for new-model: input $0.25, output $1.5" in capsys.readouterr().out
    assert json.loads(isolated_pricing.read_text(encoding="utf-8")) == {
        "keep-me": [0.5, 1.5],
        "new-model": [0.25, 1.5],
    }
    if os.name == "posix":
        assert stat.S_IMODE(isolated_pricing.stat().st_mode) == 0o600
    assert llm.estimate_cost_for_usage({"new-model": (1_000_000, 1_000_000)}) == pytest.approx(1.75)


def test_set_price_creates_missing_directory(isolated_pricing, monkeypatch, capsys):
    assert not isolated_pricing.parent.exists()
    _run(monkeypatch, ["--set-price", "zero-model", "0", "0"])
    capsys.readouterr()
    assert json.loads(isolated_pricing.read_text(encoding="utf-8")) == {"zero-model": [0.0, 0.0]}


def test_set_price_rejects_bad_arguments_without_touching_file(isolated_pricing, monkeypatch, capsys):
    bad_cases = [
        (["--set-price", "m", "-1", "2"], "non-negative"),
        (["--set-price", "m", "1", "nan"], "non-negative"),
        (["--set-price", "m", "inf", "2"], "non-negative"),
        (["--set-price", "m", "abc", "2"], "non-negative"),
        (["--set-price", "bad name", "1", "2"], "without whitespace"),
        (["--set-price", "   ", "1", "2"], "without whitespace"),
        (["--remove-price", "bad name"], "without whitespace"),
        (["--pricing", "--set-price", "m", "1", "2"], "not allowed with argument"),
        (["--set-price", "m", "1", "2", "--json"], "--json requires"),
    ]
    for argv, expected in bad_cases:
        with pytest.raises(SystemExit) as error:
            _run(monkeypatch, argv)
        assert error.value.code == 2
        assert expected in capsys.readouterr().err
    assert not isolated_pricing.exists()


def test_set_and_remove_refuse_malformed_pricing_file(isolated_pricing, monkeypatch, capsys):
    cases = [
        "{not json",
        "[]",
        '{"m": [1]}',
        '{"m": [true, 2]}',
        '{"m": [-1, 2]}',
        '{"m": [1, "nan"]}',
        '{"": [1, 2]}',
    ]
    for text in cases:
        isolated_pricing.parent.mkdir(parents=True, exist_ok=True)
        isolated_pricing.write_text(text, encoding="utf-8")
        for argv in (["--set-price", "other", "1", "2"], ["--remove-price", "m"], ["--pricing"]):
            with pytest.raises(SystemExit) as error:
                _run(monkeypatch, argv)
            assert error.value.code == 1
            assert "pricing" in capsys.readouterr().err
            assert isolated_pricing.read_text(encoding="utf-8") == text


def test_remove_price_deletes_override_and_errors_when_absent(isolated_pricing, monkeypatch, capsys):
    _run(monkeypatch, ["--set-price", "one", "1", "2"])
    _run(monkeypatch, ["--set-price", "two", "3", "4"])
    capsys.readouterr()

    _run(monkeypatch, ["--remove-price", "one"])
    assert "Removed pricing override for one" in capsys.readouterr().out
    assert json.loads(isolated_pricing.read_text(encoding="utf-8")) == {"two": [3.0, 4.0]}

    with pytest.raises(SystemExit) as error:
        _run(monkeypatch, ["--remove-price", "one"])
    assert error.value.code == 1
    assert "No pricing override is stored for one." in capsys.readouterr().err
    assert json.loads(isolated_pricing.read_text(encoding="utf-8")) == {"two": [3.0, 4.0]}

    with pytest.raises(SystemExit) as error:
        _run(monkeypatch, ["--remove-price", "gpt-4o"])
    assert error.value.code == 1
    capsys.readouterr()


def test_pricing_modes_cannot_combine_with_prompt_or_demo(isolated_pricing, monkeypatch, capsys):
    for argv in (["--pricing", "--prompt", "hi"], ["--demo", "--remove-price", "m"]):
        with pytest.raises(SystemExit) as error:
            _run(monkeypatch, argv)
        assert error.value.code == 2
        capsys.readouterr()


def test_price_edit_flags_conflict_with_other_offline_modes(isolated_pricing, monkeypatch, capsys):
    conflicting = [
        ["--set-price", "m", "1", "2", "--doctor"],
        ["--remove-price", "m", "--usage-report"],
        ["--set-price", "m", "1", "2", "--list-sessions"],
        ["--remove-price", "m", "--delete-session", "abc"],
        ["--set-price", "m", "1", "2", "--continue"],
    ]
    for argv in conflicting:
        with pytest.raises(SystemExit) as error:
            _run(monkeypatch, argv)
        assert error.value.code == 2
        assert "not allowed with argument" in capsys.readouterr().err
    assert not isolated_pricing.exists()


@pytest.mark.parametrize(
    "text",
    [
        '{"gpt-4o": "15"}',
        '{"gpt-4o": [true, false]}',
        '{"gpt-4o": [-10, -20]}',
        '{"gpt-4o": ["nan", 1]}',
        '{"gpt-4o": [1, 2, 999]}',
        '{"gpt-4o": [1]}',
    ],
)
def test_llm_pricing_ignores_malformed_override_file(isolated_pricing, text):
    isolated_pricing.parent.mkdir(parents=True, exist_ok=True)
    isolated_pricing.write_text(text, encoding="utf-8")

    # gpt-4o built-in price is (2.5, 10)
    assert llm.estimate_cost_for_usage({"gpt-4o": (1_000_000, 1_000_000)}) == pytest.approx(12.5)


@pytest.mark.parametrize(
    "payload",
    [
        '{"gpt-4o": [1, 4]}'.encode("utf-16"),
        json.dumps({"gpt-4o": [10**400, 4]}).encode("utf-8"),
    ],
    ids=["non-utf8", "overflowing-rate"],
)
def test_pricing_rejects_undecodable_or_unrepresentable_override(
    isolated_pricing, monkeypatch, capsys, payload,
):
    isolated_pricing.parent.mkdir(parents=True, exist_ok=True)
    isolated_pricing.write_bytes(payload)

    for argv in (["--pricing"], ["--set-price", "other", "1", "2"], ["--remove-price", "gpt-4o"]):
        with pytest.raises(SystemExit) as error:
            _run(monkeypatch, argv)
        assert error.value.code == 1
        assert "pricing" in capsys.readouterr().err
        assert isolated_pricing.read_bytes() == payload

    assert llm.estimate_cost_for_usage({"gpt-4o": (1_000_000, 1_000_000)}) == pytest.approx(12.5)


def test_llm_pricing_uses_valid_override(isolated_pricing):
    isolated_pricing.parent.mkdir(parents=True, exist_ok=True)
    isolated_pricing.write_text('{"gpt-4o": [1, 4]}', encoding="utf-8")

    assert llm.estimate_cost_for_usage({"gpt-4o": (1_000_000, 1_000_000)}) == pytest.approx(5.0)
