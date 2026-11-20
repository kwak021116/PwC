"""교수님 문서 원칙: Case별 정답·거래처를 코드에 직접 넣지 않는다.

런타임 코드(src)와 설정(config)에 원장의 거래처명·거래처코드·전표번호가 없어야 한다.
"""

import re

from atech_review.config import PROJECT_ROOT
from conftest import cached_intake


def _runtime_text() -> str:
    files = list((PROJECT_ROOT / "backend" / "src").rglob("*.py")) + list(
        (PROJECT_ROOT / "backend" / "config").rglob("*.yaml")
    )
    return "\n".join(f.read_text(encoding="utf-8") for f in files)


def _norm(s: str) -> str:
    return re.sub(r"[\s㈜()]|Ltd\.?|Inc\.?|Co\.,?", "", s)


def test_no_counterparty_names_or_codes(raw_dir):
    text = _runtime_text()
    norm_text = _norm(text)
    for t in cached_intake(raw_dir):
        assert _norm(t.counterparty_name) not in norm_text, t.counterparty_name
        assert not re.search(rf"\b{re.escape(t.counterparty_code)}\b", text), t.counterparty_code
        assert t.txn_id not in text, t.txn_id


def test_runtime_does_not_read_ground_truth():
    assert "_강사용" not in _runtime_text()
    assert "Ground_Truth" not in _runtime_text()
