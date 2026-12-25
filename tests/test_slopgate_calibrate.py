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

    monkeypatch.setattr(launcher["subprocess"], "call", subprocess_fixture)
    assert launcher["cmd_calibrate"](types.SimpleNamespace(human="good", ai="bad", emit=False)) == 0
    assert seen == [good_text.strip(), bad_text.strip()]
    assert "calibrating on 1 human / 1 machine documents" in capsys.readouterr().out
