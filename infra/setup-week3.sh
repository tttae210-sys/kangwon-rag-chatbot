#!/usr/bin/env bash
# 3주차 RAG 구성 스크립트 (AWS CloudShell, ap-northeast-2에서 실행)
# 2주차 리소스(S3 문서 버킷, Lambda, API Gateway)가 있는 상태에서 실행한다.
# 만드는 것: 문서 업로드, S3 Vectors 버킷·인덱스, KB 서비스 역할, Bedrock Knowledge Base·데이터 소스,
#            동기화(수집), Lambda 코드·환경변수 업데이트
# 사용법: MODEL_ID=<생성 모델 또는 추론 프로파일 ID> ./infra/setup-week3.sh
set -euo pipefail
REGION=ap-northeast-2
export AWS_DEFAULT_REGION=$REGION
ACC=$(aws sts get-caller-identity --query Account --output text)
BUCKET=kangwon-rag-docs-$ACC
VBUCKET=kangwon-rag-vectors-$ACC
INDEX=kangwon-docs-index
KB_NAME=kangwon-rag-kb
KB_ROLE=kangwon-rag-kb-role
FN=kangwon-rag-chatbot
EMBED_ARN=arn:aws:bedrock:$REGION::foundation-model/amazon.titan-embed-text-v2:0
MODEL_ID=${MODEL_ID:?MODEL_ID 환경변수에 생성 모델(추론 프로파일) ID를 지정하세요}
HERE=$(cd "$(dirname "$0")/.." && pwd)

# 추론 프로파일 ID(apac./global./us. 접두사)면 프로파일 ARN, 아니면 파운데이션 모델 ARN
case "$MODEL_ID" in
  apac.*|global.*|us.*|eu.*|jp.*) MODEL_ARN=arn:aws:bedrock:$REGION:$ACC:inference-profile/$MODEL_ID ;;
  *) MODEL_ARN=arn:aws:bedrock:$REGION::foundation-model/$MODEL_ID ;;
esac

echo "== 1. 문서 업로드: s3://$BUCKET/docs/knu/"
aws s3 sync "$HERE/docs/" "s3://$BUCKET/docs/knu/" --delete --exclude "*" --include "*.md" --include "*.metadata.json"

echo "== 2. S3 Vectors 버킷·인덱스: $VBUCKET / $INDEX"
aws s3vectors get-vector-bucket --vector-bucket-name "$VBUCKET" >/dev/null 2>&1 \
  || aws s3vectors create-vector-bucket --vector-bucket-name "$VBUCKET"
if ! aws s3vectors get-index --vector-bucket-name "$VBUCKET" --index-name $INDEX >/dev/null 2>&1; then
  # 청크 원문(AMAZON_BEDROCK_TEXT)은 필터용 메타데이터 한도(2KB)를 넘기 쉬워 비필터 키로 지정한다.
  aws s3vectors create-index --vector-bucket-name "$VBUCKET" --index-name $INDEX \
    --data-type float32 --dimension 1024 --distance-metric cosine \
    --metadata-configuration '{"nonFilterableMetadataKeys":["AMAZON_BEDROCK_TEXT","AMAZON_BEDROCK_METADATA"]}'
fi
INDEX_ARN=$(aws s3vectors get-index --vector-bucket-name "$VBUCKET" --index-name $INDEX --query index.indexArn --output text)

echo "== 3. Knowledge Base 서비스 역할: $KB_ROLE (문서 읽기 + 임베딩 + 벡터 저장만)"
if ! aws iam get-role --role-name $KB_ROLE >/dev/null 2>&1; then
  aws iam create-role --role-name $KB_ROLE --assume-role-policy-document "{
    \"Version\":\"2012-10-17\",
    \"Statement\":[{\"Effect\":\"Allow\",\"Principal\":{\"Service\":\"bedrock.amazonaws.com\"},\"Action\":\"sts:AssumeRole\",
      \"Condition\":{\"StringEquals\":{\"aws:SourceAccount\":\"$ACC\"},
                     \"ArnLike\":{\"aws:SourceArn\":\"arn:aws:bedrock:$REGION:$ACC:knowledge-base/*\"}}}]}" >/dev/null
fi
aws iam put-role-policy --role-name $KB_ROLE --policy-name kb-access --policy-document "{
  \"Version\":\"2012-10-17\",
  \"Statement\":[
    {\"Effect\":\"Allow\",\"Action\":\"bedrock:InvokeModel\",\"Resource\":\"$EMBED_ARN\"},
    {\"Effect\":\"Allow\",\"Action\":\"s3:ListBucket\",\"Resource\":\"arn:aws:s3:::$BUCKET\",
     \"Condition\":{\"StringLike\":{\"s3:prefix\":[\"docs/knu/*\"]}}},
    {\"Effect\":\"Allow\",\"Action\":\"s3:GetObject\",\"Resource\":\"arn:aws:s3:::$BUCKET/docs/knu/*\"},
    {\"Effect\":\"Allow\",\"Action\":[\"s3vectors:PutVectors\",\"s3vectors:GetVectors\",\"s3vectors:DeleteVectors\",
      \"s3vectors:QueryVectors\",\"s3vectors:GetIndex\"],\"Resource\":\"$INDEX_ARN\"}
  ]}"
KB_ROLE_ARN=$(aws iam get-role --role-name $KB_ROLE --query Role.Arn --output text)

echo "== 4. Knowledge Base: $KB_NAME"
KB_ID=$(aws bedrock-agent list-knowledge-bases --query "knowledgeBaseSummaries[?name=='$KB_NAME'].knowledgeBaseId" --output text)
if [ -z "$KB_ID" ]; then
  for i in 1 2 3 4 5; do  # 새 IAM 역할 전파 대기
    KB_ID=$(aws bedrock-agent create-knowledge-base --name $KB_NAME --role-arn "$KB_ROLE_ARN" \
      --description "강원대 학사·장학 안내 문서" \
      --knowledge-base-configuration "{\"type\":\"VECTOR\",\"vectorKnowledgeBaseConfiguration\":{
          \"embeddingModelArn\":\"$EMBED_ARN\",
          \"embeddingModelConfiguration\":{\"bedrockEmbeddingModelConfiguration\":{\"dimensions\":1024,\"embeddingDataType\":\"FLOAT32\"}}}}" \
      --storage-configuration "{\"type\":\"S3_VECTORS\",\"s3VectorsConfiguration\":{\"indexArn\":\"$INDEX_ARN\"}}" \
      --query knowledgeBase.knowledgeBaseId --output text) && break
    echo "  역할 전파 대기 후 재시도($i)"; sleep 10
  done
fi
until [ "$(aws bedrock-agent get-knowledge-base --knowledge-base-id "$KB_ID" --query knowledgeBase.status --output text)" = "ACTIVE" ]; do sleep 3; done
echo "  KB_ID=$KB_ID"

echo "== 5. 데이터 소스 (docs/knu/, 300토큰 고정 크기 청크, 15% 겹침)"
DS_ID=$(aws bedrock-agent list-data-sources --knowledge-base-id "$KB_ID" --query "dataSourceSummaries[?name=='kangwon-docs'].dataSourceId" --output text)
if [ -z "$DS_ID" ]; then
  DS_ID=$(aws bedrock-agent create-data-source --knowledge-base-id "$KB_ID" --name kangwon-docs \
    --data-source-configuration "{\"type\":\"S3\",\"s3Configuration\":{\"bucketArn\":\"arn:aws:s3:::$BUCKET\",\"inclusionPrefixes\":[\"docs/knu/\"]}}" \
    --vector-ingestion-configuration '{"chunkingConfiguration":{"chunkingStrategy":"FIXED_SIZE","fixedSizeChunkingConfiguration":{"maxTokens":300,"overlapPercentage":15}}}' \
    --query dataSource.dataSourceId --output text)
fi
echo "  DS_ID=$DS_ID"

echo "== 6. 동기화(수집) 작업"
JOB=$(aws bedrock-agent start-ingestion-job --knowledge-base-id "$KB_ID" --data-source-id "$DS_ID" --query ingestionJob.ingestionJobId --output text)
while :; do
  ST=$(aws bedrock-agent get-ingestion-job --knowledge-base-id "$KB_ID" --data-source-id "$DS_ID" --ingestion-job-id "$JOB" --query ingestionJob.status --output text)
  case "$ST" in COMPLETE|FAILED|STOPPED) break ;; esac; sleep 5
done
aws bedrock-agent get-ingestion-job --knowledge-base-id "$KB_ID" --data-source-id "$DS_ID" --ingestion-job-id "$JOB" \
  --query "ingestionJob.{status:status,stats:statistics,failures:failureReasons}" --output json
[ "$ST" = "COMPLETE" ] || { echo "수집 실패: $ST"; exit 1; }

echo "== 7. Lambda 역할 권한 보강 (KB 조회 + 추론 프로파일 조회·호출)"
# RetrieveAndGenerate에 추론 프로파일 ARN을 넘기면 Bedrock이 호출자 권한으로 GetInferenceProfile을 먼저 부른다.
# 2주차 정책에는 이 권한이 없어 AccessDeniedException이 났다 (디버깅 이력 E2).
aws iam put-role-policy --role-name kangwon-rag-lambda-role --policy-name kb-query-only --policy-document "{
  \"Version\":\"2012-10-17\",
  \"Statement\":[
    {\"Effect\":\"Allow\",\"Action\":[\"bedrock:Retrieve\",\"bedrock:RetrieveAndGenerate\"],
     \"Resource\":\"arn:aws:bedrock:$REGION:$ACC:knowledge-base/$KB_ID\"},
    {\"Effect\":\"Allow\",\"Action\":[\"bedrock:GetInferenceProfile\",\"bedrock:InvokeModel\"],
     \"Resource\":\"arn:aws:bedrock:$REGION:$ACC:inference-profile/*\"},
    {\"Effect\":\"Allow\",\"Action\":\"bedrock:InvokeModel\",
     \"Resource\":[\"arn:aws:bedrock:*::foundation-model/*\",\"arn:aws:bedrock:::foundation-model/*\"]}
  ]}"

echo "== 8. Lambda 코드·환경변수 업데이트"
( cd "$HERE/lambda" && rm -f /tmp/fn.zip && zip -q /tmp/fn.zip app.py )
aws lambda update-function-code --function-name $FN --zip-file fileb:///tmp/fn.zip >/dev/null
aws lambda wait function-updated-v2 --function-name $FN
aws lambda update-function-configuration --function-name $FN --timeout 30 --environment \
  "Variables={DOCS_BUCKET=$BUCKET,MAX_QUESTION_LEN=300,KNOWLEDGE_BASE_ID=$KB_ID,MODEL_ARN=$MODEL_ARN,NUM_RESULTS=5}" >/dev/null
aws lambda wait function-updated-v2 --function-name $FN

API=$(aws apigatewayv2 get-apis --query "Items[?Name=='kangwon-rag-api'].ApiId" --output text)
ENDPOINT=$(aws apigatewayv2 get-api --api-id "$API" --query ApiEndpoint --output text)/
echo
echo "완료! 서비스 주소: $ENDPOINT"
echo "KB_ID=$KB_ID  DS_ID=$DS_ID  MODEL_ARN=$MODEL_ARN"
