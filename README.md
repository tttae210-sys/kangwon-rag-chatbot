# 강원대 학사·장학 안내 RAG 챗봇

강원대학교 학생이 학사 공지, 장학금 안내, 졸업요건을 자연어로 질문하면 공식 문서에서 찾은 근거와 출처를 함께 보여 주며 답하는 RAG 기반 챗봇입니다.

- 작성자: 박태경 (강원대학교 컴퓨터공학과)
- 진행 단계: **3주차 - RAG 챗봇 MVP 구현 및 디버깅**
- 서비스 주소: https://an236755of.execute-api.ap-northeast-2.amazonaws.com/

## 아키텍처

```
학생(브라우저) ──▶ API Gateway (HTTP API) ──▶ AWS Lambda (화면 + 질문 처리)
                                                 │ RetrieveAndGenerate
                                                 ▼
                          Amazon Bedrock Knowledge Bases ──▶ 생성 모델 (Amazon Nova Pro, APAC 추론 프로파일)
                                                 │ 유사도 검색 (상위 5개 청크)
                                                 ▼
          Amazon S3 Vectors (1024차원, 코사인) ◀── 동기화 ── S3 문서 버킷 docs/knu/ (Markdown + 메타데이터)
                                                         임베딩: Titan Text Embeddings V2
```

| 구성 요소 | 서비스 | 3주차 상태 |
|---|---|---|
| 공개 진입점 | Amazon API Gateway (HTTP API) | 운영 중, 스로틀링 초당 5건·버스트 10 |
| 웹 화면 + 백엔드 | AWS Lambda (Python 3.12) | `kangwon-rag-chatbot`, RetrieveAndGenerate 연결 |
| 문서 저장소 | Amazon S3 | `docs/knu/` 아래 학교 안내 문서 5건 + 메타데이터 |
| 벡터 저장소 | Amazon S3 Vectors | `kangwon-rag-vectors-<계정>` / `kangwon-docs-index` |
| 검색·답변 | Bedrock Knowledge Bases | `kangwon-rag-kb` (300토큰 고정 크기 청크, 15% 겹침) |
| 접근 제어 | AWS IAM | Lambda 역할: KB 조회 + 추론 프로파일 호출만 / KB 역할: 문서 읽기 + 임베딩 + 벡터 쓰기만 |
| 로그 | Amazon CloudWatch Logs | 보존 14일, 질문 원문 미기록 (길이·결과·근거 수·처리 시간·오류 종류만) |

## 지식 베이스 문서 (`docs/`)

강원대학교 홈페이지와 학사공지의 공개 안내를 검색용으로 정리한 문서입니다. 각 문서 머리말에 원문 주소와 수집일을 적었고, `.metadata.json`의 `title`·`source_url`·`posted_date`·`doc_type`이 화면의 출처 카드에 표시됩니다.

| 파일 | 내용 | 원문 |
|---|---|---|
| `leave-return-guide.md` | 휴학·복학 규정과 신청 방법 | kangwon.ac.kr/ko/conts/858 |
| `leave-return-2026-2.md` | 2026-2학기 휴학·복학 일정 | 2026-06-08 학사공지 |
| `scholarship-chuncheon.md` | 춘천캠퍼스 교내장학 기준 | kangwon.ac.kr/ko/conts/30 |
| `graduation.md` | 졸업요건·조기졸업 | kangwon.ac.kr/ko/conts/861 |
| `course-registration.md` | 수강신청 기준학점·재이수 | kangwon.ac.kr/ko/conts/468 |

## 폴더 구성

```
lambda/app.py               Lambda 함수 (GET / 채팅 화면, GET /health, POST /ask)
docs/                       지식 베이스 문서 + 메타데이터
infra/setup-week3.sh        3주차 RAG 구성 (문서 업로드, S3 Vectors, KB, 동기화, 권한, Lambda 업데이트)
infra/deploy-lambda.sh      Lambda 코드만 재배포
infra/setup-week2.sh        2주차 기본 환경 (S3, Lambda, API Gateway, IAM, 로그)
infra/cleanup-week2.sh      2주차 리소스 삭제
tests/test_app.py           로컬 단위 테스트 (Bedrock 호출은 가짜 클라이언트)
docs-sample/                2주차 테스트용 가상 문서
```

## 배포

AWS CloudShell(서울 리전)에서 실행합니다. 2주차 환경이 있어야 합니다.

```bash
git clone https://github.com/tttae210-sys/kangwon-rag-chatbot.git
cd kangwon-rag-chatbot
MODEL_ID=apac.amazon.nova-pro-v1:0 ./infra/setup-week3.sh   # 스크립트는 여러 번 실행해도 됨
./infra/deploy-lambda.sh                                     # app.py만 고쳤을 때
```

`MODEL_ID`는 Bedrock 추론 프로파일 ID입니다. Claude 계열(예: `global.anthropic.claude-haiku-4-5-20251001-v1:0`)을 쓰려면 먼저 Bedrock 콘솔에서 Anthropic 모델 사용 사례(use case) 양식을 제출해야 합니다.

## 테스트

```bash
python3 -m unittest discover -s tests -v
```

## API

| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/` | 채팅 화면 (HTML, 예시 질문 버튼, 출처 카드) |
| GET | `/health` | 상태 확인 (리전, 문서 버킷, KB ID, 모델) |
| POST | `/ask` | `{"question": "..."}` → `{"answer", "sources":[{title,url,posted_date,doc_type,excerpt}], "elapsed_ms"}` |

- 근거 문서가 없으면 `"제공된 문서에서 근거를 찾지 못했습니다."`와 문의 안내를 돌려줍니다 (`sources: []`).
- 빈 질문·300자 초과·잘못된 JSON은 400, Bedrock 호출 실패는 502(스로틀링은 429), KB 미연결은 503입니다.

## 3주차 디버깅 이력 요약

| # | 현상 | 원인 | 수정 |
|---|---|---|---|
| E1 | KB 생성 시 `unable to assume the given role` | 새로 만든 KB 서비스 역할이 IAM에 전파되기 전 호출 | 스크립트에서 10초 간격 재시도 (2회차 성공) |
| E2 | `/ask` 502, 로그 `AccessDeniedException` | Lambda 역할에 `bedrock:GetInferenceProfile` 권한 없음 (추론 프로파일 ARN 사용 시 필요) | 오류 메시지를 로그에 남기도록 수정 후 원인 확인, Lambda 역할 정책에 권한 추가 |
| E3 | `/ask` 502, 로그 `Model use case details have not been submitted` | 계정에서 Anthropic 모델 사용 사례 양식 미제출 | 생성 모델을 Amazon Nova Pro(APAC)로 교체, Claude는 양식 제출 후 `MODEL_ID`만 바꿔 재적용 |
| E4 | 출처 카드 발췌문이 문서 머리말(제목·출처·수집일)로 채워짐 | 청크 앞부분을 그대로 잘라 사용 | `clean_excerpt()`로 머리말·표 구분선·제목 기호 제거 |

## 보안·개인정보

- 문서 버킷과 벡터 버킷은 퍼블릭 액세스를 차단하고, 사용자는 Lambda를 통해서만 접근합니다.
- 로그에는 질문 길이·결과·근거 수·처리 시간·오류 종류만 남기고 질문 원문은 남기지 않습니다.
- 액세스 키 등 자격 증명은 저장소에 올리지 않습니다 (`.gitignore`에 `.env` 포함).
