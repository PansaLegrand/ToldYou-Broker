"""Keep Markdown links alive and execution configs valid."""

import re
from pathlib import Path

import pytest

from toldyou_broker.config import load_config

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIGS = sorted((REPO_ROOT / "configs").glob("*.toml"))
FENCED_BLOCK = re.compile(r"^```.*?^```", re.MULTILINE | re.DOTALL)
INLINE_CODE = re.compile(r"`[^`\n]*`")
LINK = re.compile(r"\]\((?P<target>[^)\s#]+)(?:#[^)]*)?\)")
SKIP_DIRS = {".venv", ".git", "node_modules", ".pytest_cache", ".mypy_cache", ".ruff_cache"}


def _markdown_files() -> list[Path]:
    return sorted(
        path
        for path in REPO_ROOT.rglob("*.md")
        if not SKIP_DIRS.intersection(path.relative_to(REPO_ROOT).parts)
    )


def test_configs_exist() -> None:
    assert CONFIGS, "expected at least one config in configs/"


@pytest.mark.parametrize("path", CONFIGS, ids=lambda p: p.stem)
def test_tracked_configs_validate(path: Path) -> None:
    cfg = load_config(path)
    assert cfg.broker.name == path.stem


@pytest.mark.parametrize("path", _markdown_files(), ids=lambda p: str(p.relative_to(REPO_ROOT)))
def test_relative_links_resolve(path: Path) -> None:
    text = INLINE_CODE.sub("", FENCED_BLOCK.sub("", path.read_text()))
    broken = [
        match.group("target")
        for match in LINK.finditer(text)
        if not re.match(r"^[a-z]+:", match.group("target"))
        and not (path.parent / match.group("target")).exists()
    ]
    assert not broken, f"broken links in {path.relative_to(REPO_ROOT)}: {broken}"
