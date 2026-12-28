import re

import pytest

from helpers import ROOT, Answers, make_project
from reqverdict.interfaces.cli import main
from reqverdict.skills import install


@pytest.fixture
def project(tmp_path, monkeypatch):
    made = make_project(tmp_path / "p", None)
    monkeypatch.chdir(made.root)
    return made


def test_payloads_match_the_specification():
    text = (ROOT / "ReqVerdict-SRS.md").read_text("utf-8").replace("\r\n", "\n")
    blocks = re.findall(r"```(?:markdown|yaml)\n(.*?)```", text[text.index("### 8.1"):text.index("## 9.")], re.S)
    claude, codex = install.payload("claude"), install.payload("codex")
    assert claude[".claude/skills/reqverdict-check/SKILL.md"] == blocks[0] and codex[".agents/skills/reqverdict-check/SKILL.md"] == blocks[1]
    assert codex[".agents/skills/reqverdict-check/agents/openai.yaml"] == codex[".agents/skills/reqverdict-release/agents/openai.yaml"] == blocks[2]
    for name, content in {**claude, **codex}.items():
        if name.endswith("SKILL.md"):
            commands = re.findall(r"^    (.+)$", content, re.M)
            assert commands == [f"reqverdict {'verify' if 'check/' in name else 'release-check'} --summary-only --format json"]
            assert ("disable-model-invocation: true" in content) == name.startswith(".claude")


def test_install_shows_a_diff_and_keeps_modified_files(project, capsys):
    before = {p for p in project.root.rglob("*")}
    assert main(["skills", "install"], Answers(interactive=False).ui) == 3
    assert "+name: reqverdict-check" in capsys.readouterr().out and {p for p in project.root.rglob("*")} == before
    assert main(["skills", "install", "--yes"]) == 0 and main(["skills", "install", "--yes"]) == 0
    assert {p.relative_to(project.root).parts[0] for p in set(project.root.rglob("*")) - before} == {".claude", ".agents"}
    assert not (project.root / ".claude/settings.json").exists()
    skill = project.root / ".claude/skills/reqverdict-check/SKILL.md"
    skill.write_text("mine")
    assert main(["skills", "install", "--yes"]) == 2 and skill.read_text() == "mine" and "FILE_MODIFIED" in capsys.readouterr().err
    assert main(["skills", "install", "--yes", "--force"]) == 0 and "reqverdict verify" in skill.read_text()


def test_program_inside_the_project_is_reported(project, monkeypatch):
    monkeypatch.setattr(install.shutil, "which", lambda name: str(project.root / "reqverdict"))
    assert "inside this project" in install.plan(project, ["claude"])["problem"]
