# 설계 문서

| 문서 | 내용 |
| --- | --- |
| [architecture.md](architecture.md) | 전체 아키텍처(LangGraph), 단계별 입력·처리·출력, 기존 코드와의 관계 |
| [development.md](development.md) | 브랜치 전략과 작업 순서, 지켜야 할 제약 |
| [nodes/0-원장정규화.md](nodes/0-원장정규화.md) | 0번: 정형 파일 분류, 원장 읽기, 대사 |
| [nodes/1-매칭.md](nodes/1-매칭.md) | 1번: 거래 ↔ 계약서·증빙 연결, 계약 묶음 |
| [nodes/2-계약증빙검토.md](nodes/2-계약증빙검토.md) | 2번: 계약·증빙 검토 (재작업 대상) |

루트 [README](../README.md)는 현재 `main`에서 실행되는 **구버전 파이프라인**(원장 스크리닝 → CrewAI 증빙 검토)을 설명합니다.
새 구조가 노드 단위로 반영될 때마다 README도 함께 고칩니다.
