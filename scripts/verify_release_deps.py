"""Fail before freezing if a direct dependency is missing or manifests disagree."""
from __future__ import annotations

import tomllib
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]


def verify(root: Path = ROOT) -> None:
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    expected = {Requirement(line) for line in project["project"]["dependencies"]}
    lines = (root / "requirements.txt").read_text(encoding="utf-8").splitlines()
    actual = {Requirement(line) for line in lines if line.strip() and not line.lstrip().startswith("#")}
    if expected != actual:
        raise ValueError(f"Requirements differ between pyproject.toml and requirements.txt: {expected ^ actual}")

    checked = 0
    for requirement in sorted(expected, key=str):
        if requirement.marker and not requirement.marker.evaluate():
            continue
        try:
            installed = version(requirement.name)
        except PackageNotFoundError as exc:
            raise ValueError(f"Missing direct dependency: {requirement}") from exc
        if not requirement.specifier.contains(installed):
            raise ValueError(f"Expected {requirement}, installed {installed}")
        checked += 1
    print(f"Manifests agree. Verified {checked} direct dependencies, including Starlette {version('starlette')}.")


if __name__ == "__main__":
    verify()
