"""분석적 절차(Code)로 만든 Screening 모집단에 GT 4개 Case가 들어가는지 확인한다. LLM을 호출하지 않는다.

    uv run python tools/evaluation/eval_population.py                                 # 원본 데이터
    uv run python tools/evaluation/eval_population.py --data-dir outputs/variants/v1_price

열 이름이 동의어 사전에 없는 데이터(v3 등)는 AI 열 매핑이 필요하므로 여기서는 실패로 끝난다.
"""

from __future__ import annotations

import argparse
import sys

from atech_review.analytics import build_population
from atech_review.config import PROJECT_ROOT, load_settings, load_yaml
from atech_review.facts import LedgerIndex, build_context
from atech_review.normalize import normalize

sys.path.insert(0, str(PROJECT_ROOT / "tools" / "evaluation"))
from eval_screening import _norm, gt_cases  # noqa: E402


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    settings = load_settings()
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=settings["data_dir"])
    args = ap.parse_args()

    data = normalize(PROJECT_ROOT / args.data_dir, settings["files"], settings["closing_date"].year,
                     load_yaml("columns.yaml"))
    index = LedgerIndex(data, build_context(data, settings["closing_date"]))
    pop = build_population(data, index, settings["screening"]["procedures"])

    parties = {(i.ledger, i.counterparty_code) for i in pop.items}
    txns = {t for i in pop.items for t in i.txn_ids}
    total_parties = sum(len(p) for p in index.profiles.values())
    print(f"[{args.data_dir}] 모집단 {len(pop.items)}개 단위(관점×거래처) · 거래처 {len(parties)}/{total_parties}곳 · "
          f"전표 {len(txns)}/{len(data.sales) + len(data.expenses)}건")
    found = 0
    for cid, key in gt_cases().items():
        hits = [i for i in pop.items if key in _norm(i.counterparty_name)]
        if hits:
            found += 1
            desc = "; ".join(f"{i.perspective}: {', '.join(f.technique for f in i.findings)}" for i in hits)
            print(f"  O {cid} {hits[0].counterparty_name} — {desc}")
        else:
            print(f"  X {cid} 모집단에 없음")
    print(f"결과: GT {found}/4 포함")
    return 0 if found == 4 else 1


if __name__ == "__main__":
    raise SystemExit(main())
