"""평가 업로드가 실행 입력이 아닌 참조 파일(연결표·문서 목록)을 넣지 않는지 확인한다."""
import unicodedata
from pathlib import Path

from tools.evaluation.dataset_paths import DEFAULT_EXCLUDED_INPUTS, excluded_inputs, split_inputs


def test_reference_files_are_excluded_even_with_macos_decomposed_names(monkeypatch):
    monkeypatch.delenv("ATECH_EVAL_EXCLUDE_INPUTS", raising=False)
    names = [unicodedata.normalize("NFD", n) for n in DEFAULT_EXCLUDED_INPUTS] + ["원장.xlsx", "계약.pdf", "기타.csv"]
    used, skipped = split_inputs([Path("/x") / n for n in names])
    assert [p.name for p in used] == ["원장.xlsx", "계약.pdf", "기타.csv"]
    assert len(skipped) == len(DEFAULT_EXCLUDED_INPUTS)


def test_exclusion_list_is_configurable(monkeypatch):
    monkeypatch.setenv("ATECH_EVAL_EXCLUDE_INPUTS", "")
    assert excluded_inputs() == set()
    monkeypatch.setenv("ATECH_EVAL_EXCLUDE_INPUTS", "a.csv, b.csv")
    assert split_inputs(["a.csv", "c.csv"])[1] == ["a.csv"]
