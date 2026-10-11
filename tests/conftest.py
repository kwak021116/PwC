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
    return normalize(PROJECT_ROOT / settings["data_dir"], settings["files"], settings["closing_date"].year, cols_cfg)


@pytest.fixture(scope="session")
def ctx(data, settings):
    return build_context(data, settings["closing_date"])


@pytest.fixture(scope="session")
def index(data, ctx):
    return LedgerIndex(data, ctx)


@pytest.fixture
def raw_dir() -> Path:
    return PROJECT_ROOT / "data" / "raw"
