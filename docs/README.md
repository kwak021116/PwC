# 설계 문서

| 문서 | 내용 |
| --- | --- |
| [architecture.md](architecture.md) | 전체 구조(LangGraph), 단계별 역할과 상태, 정해야 할 것 |
| [development.md](development.md) | 브랜치 전략과 작업 순서, 지켜야 할 제약 |
| [nodes/0-원장정규화.md](nodes/0-원장정규화.md) | 0번: 정형 파일 분류, 원장 읽기, 대사 |
| [nodes/1-매칭.md](nodes/1-매칭.md) | 1번: 거래 ↔ 계약서·증빙 연결, 계약 묶음 |
| [nodes/2-계약증빙검토.md](nodes/2-계약증빙검토.md) | 2번: 계약·증빙 검토, 수정 금액 계산 |
| [web-연결.md](web-연결.md) | 화면(`frontend/`)을 그래프에 연결한 방식 |

루트 [README](../README.md)는 지금 구성·설치·실행을 설명합니다. 구버전 파이프라인은 지웠고(`main`에 남아 있음), 화면은 새 그래프에 다시 연결했습니다.
