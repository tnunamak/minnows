import json
import pathlib
import runpy
import sys
import types


def test_calibrate_resolves_caller_directories_and_uses_declared_rules(tmp_path, monkeypatch, capsys):
    tool = pathlib.Path(__file__).resolve().parents[1] / "tools/slopgate/slopgate"
    good, bad = tmp_path / "good", tmp_path / "bad"
    good.mkdir()
    bad.mkdir()
    good_text = "An invented good example. " * 8
    bad_text = "An invented bad example. " * 8
    (good / "sample.txt").write_text(good_text, encoding="utf-8")
    (bad / "sample.txt").write_text(bad_text, encoding="utf-8")
    rules = tmp_path / "rules.json"
    rules.write_text(json.dumps({"rules": {
        "synthetic": {"question": "Does the fixture have its invented defect?", "kinds": ["commit"]},
    }}), encoding="utf-8")
    monkeypatch.setenv("SLOPGATE_RULES", str(rules))
    monkeypatch.chdir(tmp_path)
    seen = []
    fake = types.ModuleType("typesafe_sdk")
    fake.Noul = lambda **kwargs: kwargs

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *unused):
            return False

        def system_one(self, *, state, questions):
            assert set(state) == {"commit_message"}
            assert questions == {"synthetic": {"instructions": "Does the fixture have its invented defect?"}}
            text = state["commit_message"]
            seen.append(text)
            result = .1 if text == good_text.strip() else .9
            return types.SimpleNamespace(nouls={"synthetic": types.SimpleNamespace(noul=result)})

    fake.TypeSafeClient = Client
    monkeypatch.setitem(sys.modules, "typesafe_sdk", fake)
    launcher = runpy.run_path(str(tool), run_name="slopgate_fixture")

    def subprocess_fixture(command, *, cwd):
        # Isolate the test cache; no subprocess, network or real model is used.
        with monkeypatch.context() as inner:
            inner.chdir(cwd)
            inner.setattr(sys, "argv", [command[1], *command[2:], "--cache", str(tmp_path / "result.json")])
            runpy.run_path(command[1], run_name="__main__")
        return 0

    monkeypatch.setattr(launcher["shutil"], "which", lambda name: None)
    monkeypatch.setattr(launcher["subprocess"], "call", subprocess_fixture)
    assert launcher["cmd_calibrate"](types.SimpleNamespace(human="good", ai="bad", emit=False)) == 0
    assert seen == [good_text.strip(), bad_text.strip()]
    assert "calibrating on 1 human / 1 machine documents" in capsys.readouterr().out

    # The same text in a different directory (and with renamed files) is still the same score input.
    moved = tmp_path / "moved"
    moved.mkdir()
    (moved / "renamed.txt").write_text(good_text, encoding="utf-8")
    args = types.SimpleNamespace(human=str(moved), ai=str(bad), emit=False)
    assert launcher["cmd_calibrate"](args) == 0
    assert len(seen) == 2

    # Changing a text in place, or changing only a question's wording, invalidates the scores.
    (moved / "renamed.txt").write_text(good_text + " A new paragraph.", encoding="utf-8")
    assert launcher["cmd_calibrate"](args) == 0
    assert len(seen) == 4
    new_question = "Does this contain an invented problem?"
    rules.write_text(json.dumps({"rules": {
        "synthetic": {"question": new_question, "kinds": ["commit"]},
    }}), encoding="utf-8")
    # Exercise changed-question handling without a network import.
    def score_changed(self, *, state, questions):
        assert questions == {"synthetic": {"instructions": new_question}}
        seen.append(state["commit_message"])
        return types.SimpleNamespace(nouls={"synthetic": types.SimpleNamespace(noul=.5)})
    monkeypatch.setattr(Client, "system_one", score_changed)
    assert launcher["cmd_calibrate"](args) == 0
    assert len(seen) == 6


def test_calibrate_uses_the_same_uv_bootstrap(tmp_path, monkeypatch):
    tool = pathlib.Path(__file__).resolve().parents[1] / "tools/slopgate/slopgate"
    launcher = runpy.run_path(str(tool), run_name="slopgate_fixture")
    monkeypatch.setattr(launcher["shutil"], "which", lambda name: "/fixture/uv")
    calls = []
    monkeypatch.setattr(launcher["subprocess"], "call", lambda command, **kwargs: calls.append(command) or 0)
    assert launcher["cmd_calibrate"](types.SimpleNamespace(human=str(tmp_path), ai=str(tmp_path), emit=True)) == 0
    assert calls[0][:6] == ["uv", "run", "--quiet", "--with", "typesafe-sdk", "python"]
    assert pathlib.Path(calls[0][6]).name == "calibrate.py"
    assert calls[0][-1] == "--emit"


def test_without_uv_missing_sdk_uses_semantic_message(tmp_path, monkeypatch, capsys):
    script = pathlib.Path(__file__).resolve().parents[1] / "tools/slopgate/semantic/calibrate.py"
    (tmp_path / "sample.txt").write_text("Invented example text. " * 8, encoding="utf-8")
    monkeypatch.setitem(sys.modules, "typesafe_sdk", None)
    monkeypatch.setattr(sys, "argv", [str(script), "--human", str(tmp_path), "--ai", str(tmp_path),
                                     "--cache", str(tmp_path / "cache.json")])
    import pytest
    with pytest.raises(SystemExit) as error:
        runpy.run_path(str(script), run_name="__main__")
    assert error.value.code == 2
    assert "typesafe_sdk not installed" in capsys.readouterr().err
