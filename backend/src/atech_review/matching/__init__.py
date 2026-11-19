"""1번 매칭: 거래 ↔ 계약서·증빙. 진입점은 atech_review.matching.run.run_matching.

documents  에이전트가 문서를 공통 형식으로 해석, Code가 원문에 있는 값만 남김
link       Code가 해석된 값끼리 비교해 연결 (연결표가 있으면 가장 강한 근거)
resolve    Code가 확정 못 한 연결만 에이전트가 고르고, Code가 금액 합·기간으로 검증
assemble   거래별 상태·계약 묶음·자료요청으로 정리 (MatchingResult)
"""
