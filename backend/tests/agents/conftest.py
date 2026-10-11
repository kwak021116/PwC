from pathlib import Path

import pytest

from atech_review.config import PROJECT_ROOT, load_settings, load_yaml
from atech_review.facts import LedgerIndex, build_context
from atech_review.normalize import normalize


@pytest.fixture(scope="session")
def settings():
    return load_settings()


@pytest.fixture(scope="session")
def cols_cfg():
    return load_yaml("columns.yaml")


@pytest.fixture(scope="session")
def data(settings, cols_cfg):
    path = PROJECT_ROOT / settings["data_dir"]
    if any(not (path / name).is_file() for name in settings["files"].values()):
        pytest.skip("Shared course inputs are not included in Git; place them in data/raw to run these checks.")
    return normalize(path, settings["files"], settings["closing_date"].year, cols_cfg)


@pytest.fixture(scope="session")
def ctx(data, settings):
    return build_context(data, settings["closing_date"])


@pytest.fixture(scope="session")
def index(data, ctx):
    return LedgerIndex(data, ctx)


@pytest.fixture
def raw_dir() -> Path:
    path = PROJECT_ROOT / "data" / "raw"
    if not path.is_dir():
        pytest.skip("Shared course inputs are not included in Git.")
    return path
