#!/usr/bin/env bash
# Lambda 코드만 다시 배포 (app.py 수정 후 빠른 재배포용, CloudShell)
set -euo pipefail
FN=kangwon-rag-chatbot
HERE=$(cd "$(dirname "$0")/.." && pwd)
( cd "$HERE/lambda" && rm -f /tmp/fn.zip && zip -q /tmp/fn.zip app.py )
aws lambda update-function-code --function-name $FN --zip-file fileb:///tmp/fn.zip \
  --query '[FunctionName,LastModified,CodeSha256]' --output text
aws lambda wait function-updated-v2 --function-name $FN
echo "배포 완료"
