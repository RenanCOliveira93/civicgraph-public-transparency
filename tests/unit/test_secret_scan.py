from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from tests.conftest import REPO_ROOT

_SCRIPT = REPO_ROOT / "scripts" / "check_no_secrets.py"
_spec = importlib.util.spec_from_file_location("check_no_secrets", _SCRIPT)
assert _spec and _spec.loader
scan = importlib.util.module_from_spec(_spec)
sys.modules["check_no_secrets"] = scan
_spec.loader.exec_module(scan)


def _valid_cpf(base: str = "123456789") -> str:
    digits = base
    for size in (9, 10):
        total = sum(int(d) * w for d, w in zip(digits[:size], range(size + 1, 1, -1), strict=True))
        digits += str((total * 10) % 11 % 10)
    return f"{digits[:3]}.{digits[3:6]}.{digits[6:9]}-{digits[9:]}"


def test_detects_planted_credentials(tmp_path: Path) -> None:
    aws = "AKIA" + "Q" * 16
    gh = "ghp_" + "a1" * 18
    (tmp_path / "leak.env").write_text(f"KEY={aws}\nTOKEN={gh}\napi_key = 'realLookingValue123456'\n")
    kinds = {f.kind for f in scan.scan_tree(tmp_path)}
    assert {"aws-access-key", "github-token", "assigned-secret"} <= kinds


def test_detects_credentials_in_urls_but_not_placeholders(tmp_path: Path) -> None:
    leaked = 'url = "postgresql://civic:hunter2hunter2@db/x"\n'  # secret-scan: allow fake
    (tmp_path / "a.toml").write_text(leaked)
    (tmp_path / "b.toml").write_text('url = "postgresql://civic:dev-only-pw@db/x"\n')
    findings = scan.scan_tree(tmp_path)
    assert [f.path for f in findings] == ["a.toml"]


def test_detects_unmasked_cpf_only_when_check_digits_are_valid(tmp_path: Path) -> None:
    valid = _valid_cpf()
    invalid = valid[:-1] + str((int(valid[-1]) + 1) % 10)
    (tmp_path / "people.csv").write_text(f"name,cpf\nA,{valid}\nB,{invalid}\nC,***.456.789-**\n")
    findings = scan.scan_tree(tmp_path)
    assert [(f.line, f.kind) for f in findings] == [(2, "unmasked-cpf")]


def test_allow_marker(tmp_path: Path) -> None:
    (tmp_path / "f.py").write_text(f'x = "{_valid_cpf()}"  # secret-scan: allow fixture\n')
    assert scan.scan_tree(tmp_path) == []


def test_repository_is_clean() -> None:
    assert scan.scan_tree(REPO_ROOT) == []
