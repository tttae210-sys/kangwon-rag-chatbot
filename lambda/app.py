"""강원대 학사·장학 안내 RAG 챗봇 - 3주차 MVP.

API Gateway(HTTP API) 뒤의 Lambda 하나가 채팅 화면(GET /), 상태 확인(GET /health),
질문 API(POST /ask)를 제공한다. /ask는 Bedrock Knowledge Bases의 RetrieveAndGenerate로
S3 문서 버킷에서 관련 청크를 검색하고, 생성 모델이 그 근거만으로 답변한 뒤 출처를 함께 돌려준다.
"""
import base64
import json
import os
import re
import time
from datetime import datetime, timezone

MAX_QUESTION_LEN = int(os.environ.get("MAX_QUESTION_LEN", "300"))
KB_ID = os.environ.get("KNOWLEDGE_BASE_ID", "")
MODEL_ARN = os.environ.get("MODEL_ARN", "")
DOCS_BUCKET = os.environ.get("DOCS_BUCKET", "")
NUM_RESULTS = int(os.environ.get("NUM_RESULTS", "5"))
APP_VERSION = "week3-mvp"

NO_EVIDENCE = "제공된 문서에서 근거를 찾지 못했습니다."
CONTACT_NOTE = "정확한 내용은 소속 학과사무실이나 학사공지·장학게시판에서 확인해 주세요."

# 생성 모델에 주는 지시문. $search_results$ 와 $output_format_instructions$ 는
# Knowledge Bases가 검색 결과와 인용 형식 지시로 바꿔 넣는 자리다(없으면 출처 인용이 안 붙는다).
PROMPT_TEMPLATE = """당신은 강원대학교 학생에게 학사·장학 정보를 안내하는 도우미입니다.
아래 검색 결과에 있는 내용만 근거로 한국어로 답하세요.
- 검색 결과에 답이 없으면 추측하지 말고 정확히 "제공된 문서에서 근거를 찾지 못했습니다."라고만 답하세요.
- 날짜, 학점, 평점 같은 숫자는 문서에 적힌 그대로 쓰세요.
- 3~6문장 이내로 핵심만 답하고, 필요하면 신청 경로나 유의사항을 덧붙이세요.

검색 결과:
$search_results$

$output_format_instructions$"""

_client = None


def _bedrock():
    global _client
    if _client is None:
        import boto3
        from botocore.config import Config

        _client = boto3.client(
            "bedrock-agent-runtime",
            config=Config(read_timeout=25, connect_timeout=5, retries={"max_attempts": 2, "mode": "standard"}),
        )
    return _client


HTML = """<!DOCTYPE html>
<html lang="ko"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>강원대 학사·장학 안내 챗봇</title>
<style>
 body{margin:0;font-family:"Noto Sans KR","Malgun Gothic",system-ui,sans-serif;background:#f5f6f8;color:#1f2937}
 .wrap{max-width:760px;margin:0 auto;padding:28px 18px}
 h1{font-size:22px;margin:0 0 4px} .sub{color:#6b7280;font-size:14px;margin-bottom:14px}
 .badge{display:inline-block;background:#dbeafe;color:#1e40af;border-radius:6px;padding:2px 8px;font-size:12px;margin-left:6px;vertical-align:middle}
 .chips{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:12px}
 .chip{border:1px solid #d1d5db;background:#fff;border-radius:999px;padding:6px 12px;font-size:13px;cursor:pointer;font-family:inherit;color:#374151}
 .chip:hover{border-color:#1e40af;color:#1e40af}
 #log{background:#fff;border:1px solid #e5e7eb;border-radius:12px;min-height:300px;padding:16px;margin-bottom:12px}
 .empty{color:#9ca3af;font-size:14px;text-align:center;padding-top:110px}
 .q{text-align:right;margin:12px 0}.q span{background:#1e40af;color:#fff;padding:8px 12px;border-radius:12px;display:inline-block;max-width:85%;text-align:left}
 .a{margin:12px 0}.a .body{background:#f3f4f6;padding:10px 12px;border-radius:12px;display:inline-block;max-width:92%;white-space:pre-wrap;line-height:1.55}
 .a.none .body{background:#fff7ed;color:#9a3412}
 .meta{font-size:12px;color:#9ca3af;margin:4px 2px 0}
 .srcs{display:grid;gap:8px;margin-top:8px;max-width:92%}
 .card{border:1px solid #e5e7eb;border-left:3px solid #1e40af;border-radius:8px;padding:8px 10px;background:#fff}
 .card .t{font-size:13px;font-weight:600;color:#1f2937}
 .card .d{font-size:11px;color:#6b7280;margin:2px 0 4px}
 .card .x{font-size:12px;color:#4b5563;line-height:1.45}
 .card a{font-size:12px;color:#1e40af;text-decoration:none}
 form{display:flex;gap:8px} input{flex:1;padding:11px 12px;border:1px solid #d1d5db;border-radius:10px;font-size:15px;font-family:inherit}
 button.send{padding:0 18px;border:0;border-radius:10px;background:#1f2937;color:#fff;font-size:15px;cursor:pointer;font-family:inherit}
 button.send:disabled{opacity:.5;cursor:default}
 .err{color:#b91c1c;font-size:13px;min-height:18px;margin-top:6px}
 .foot{font-size:12px;color:#9ca3af;margin-top:10px}
</style></head><body><div class="wrap">
<h1>강원대 학사·장학 안내 챗봇<span class="badge">MVP</span></h1>
<div class="sub">학사 공지·장학금·졸업요건을 물어보면 학교 공식 안내 문서를 찾아 근거와 출처를 함께 보여 줍니다.</div>
<div class="chips">
 <button class="chip" type="button">2026학년도 2학기 복학 신청 기간이 언제야?</button>
 <button class="chip" type="button">성적우수 장학금 A급 기준이 뭐야?</button>
 <button class="chip" type="button">조기졸업하려면 평점이 몇 이상이어야 해?</button>
 <button class="chip" type="button">학식 메뉴 알려줘</button>
</div>
<div id="log"><div class="empty" id="empty">위 예시 질문을 누르거나 직접 질문해 보세요.</div></div>
<form id="f"><input id="q" maxlength="__MAX__" placeholder="예: 휴학은 한 번에 몇 학기까지 할 수 있어?" autocomplete="off"><button class="send" id="send">질문</button></form>
<div class="err" id="err"></div>
<div class="foot">답변은 수집한 학교 안내 문서만 근거로 생성되며, 최종 기준은 원문 공지입니다. 질문 내용은 저장하지 않습니다.</div>
</div>
<script>
const log=document.getElementById('log'),q=document.getElementById('q'),err=document.getElementById('err'),send=document.getElementById('send');
function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
function add(cls,html){const e=document.getElementById('empty');if(e)e.remove();const d=document.createElement('div');d.className=cls;d.innerHTML=html;log.appendChild(d);d.scrollIntoView({block:'end'});return d;}
function card(s,i){
  const link=s.url?'<a href="'+esc(s.url)+'" target="_blank" rel="noopener">원문 보기 ↗</a>':'';
  const d=[s.doc_type,s.posted_date].filter(Boolean).map(esc).join(' · ');
  return '<div class="card"><div class="t">['+(i+1)+'] '+esc(s.title||'출처')+'</div>'+(d?'<div class="d">'+d+'</div>':'')+
         (s.excerpt?'<div class="x">'+esc(s.excerpt)+'</div>':'')+link+'</div>';
}
async function ask(text){
  err.textContent='';
  if(!text){err.textContent='질문을 입력해 주세요.';return;}
  add('q','<span>'+esc(text)+'</span>');q.value='';send.disabled=true;
  const wait=add('a','<div class="body">문서를 검색하고 답변을 만드는 중…</div>');
  try{
    const r=await fetch('ask',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question:text})});
    const j=await r.json();
    if(!r.ok){wait.innerHTML='<div class="body">'+esc(j.error||'오류가 발생했습니다.')+'</div>';return;}
    const srcs=j.sources||[];
    if(!srcs.length)wait.className='a none';
    wait.innerHTML='<div class="body">'+esc(j.answer)+'</div>'+
      (srcs.length?'<div class="srcs">'+srcs.map(card).join('')+'</div>':'<div class="meta">'+esc(j.note||'')+'</div>')+
      '<div class="meta">근거 '+srcs.length+'건 · '+(j.elapsed_ms!=null?(j.elapsed_ms/1000).toFixed(1)+'초':'')+'</div>';
  }catch(x){wait.innerHTML='<div class="body">서버에 연결하지 못했습니다. 잠시 후 다시 시도해 주세요.</div>';}
  finally{send.disabled=false;q.focus();}
}
document.getElementById('f').addEventListener('submit',e=>{e.preventDefault();ask(q.value.trim());});
document.querySelectorAll('.chip').forEach(b=>b.addEventListener('click',()=>ask(b.textContent)));
</script></body></html>""".replace("__MAX__", str(MAX_QUESTION_LEN))


def _resp(status, body, content_type="application/json; charset=utf-8"):
    if not isinstance(body, str):
        body = json.dumps(body, ensure_ascii=False)
    return {"statusCode": status, "headers": {"Content-Type": content_type}, "body": body}


def _log_metric(**fields):
    # 질문 원문은 남기지 않는다 (개인정보 보호). 길이·결과·근거 수·처리 시간만 기록.
    print(json.dumps({"metric": "ask", **fields}, ensure_ascii=False))


def _meta_value(meta, key):
    v = meta.get(key)
    if isinstance(v, list):
        v = v[0] if v else None
    return v


def clean_excerpt(raw):
    """청크 원문에서 문서 머리말(# 제목, > 출처·수집일)과 표 구분선을 빼고 본문만 한 줄로 만든다."""
    lines = []
    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith(("#", ">")) or set(s) <= set("|-: "):
            continue
        lines.append(s.lstrip("-* ").replace("|", " ").strip())
    text = " ".join(" ".join(lines).split())
    text = re.sub(r"(^|\s)#{1,6}\s+", " ", text).strip()  # 줄 중간에 남은 제목 기호(##) 제거
    return text or " ".join(raw.split())


def extract_sources(citations, limit=4):
    """RetrieveAndGenerate 인용 목록을 문서 단위 출처 카드로 정리한다 (같은 문서는 한 번만)."""
    sources, seen = [], set()
    for c in citations or []:
        for ref in c.get("retrievedReferences") or []:
            meta = ref.get("metadata") or {}
            loc = (ref.get("location") or {}).get("s3Location") or {}
            uri = loc.get("uri") or _meta_value(meta, "x-amz-bedrock-kb-source-uri") or ""
            key = uri or _meta_value(meta, "title")
            if not key or key in seen:
                continue
            seen.add(key)
            text = clean_excerpt((ref.get("content") or {}).get("text") or "")
            sources.append({
                "title": _meta_value(meta, "title") or uri.rsplit("/", 1)[-1],
                "url": _meta_value(meta, "source_url") or "",
                "posted_date": _meta_value(meta, "posted_date") or "",
                "doc_type": _meta_value(meta, "doc_type") or "",
                "excerpt": (text[:140] + "…") if len(text) > 140 else text,
            })
            if len(sources) >= limit:
                return sources
    return sources


def rag_answer(question):
    resp = _bedrock().retrieve_and_generate(
        input={"text": question},
        retrieveAndGenerateConfiguration={
            "type": "KNOWLEDGE_BASE",
            "knowledgeBaseConfiguration": {
                "knowledgeBaseId": KB_ID,
                "modelArn": MODEL_ARN,
                "retrievalConfiguration": {"vectorSearchConfiguration": {"numberOfResults": NUM_RESULTS}},
                "generationConfiguration": {
                    "promptTemplate": {"textPromptTemplate": PROMPT_TEMPLATE},
                    "inferenceConfig": {"textInferenceConfig": {"temperature": 0, "maxTokens": 600}},
                },
            },
        },
    )
    answer = ((resp.get("output") or {}).get("text") or "").strip()
    sources = extract_sources(resp.get("citations"))
    # 모델이 근거 없음으로 답했거나 인용이 하나도 없으면 답변 불가로 통일한다.
    if not sources or NO_EVIDENCE in answer or not answer:
        return NO_EVIDENCE, []
    return answer, sources


def _error_info(exc):
    """(오류 코드, 메시지 앞부분). AWS 오류 메시지에는 질문 원문이 들어가지 않으므로 로그에 남겨도 된다."""
    err = (getattr(exc, "response", None) or {}).get("Error", {})
    code = err.get("Code") or type(exc).__name__
    msg = " ".join(str(err.get("Message") or exc).split())[:300]
    return code, msg


def handle_ask(event):
    started = time.time()
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8", "replace")
    try:
        question = (json.loads(raw).get("question") or "").strip()
    except (ValueError, AttributeError):
        return _resp(400, {"error": "요청 형식이 올바르지 않습니다."})

    if not question:
        _log_metric(result="empty", length=0)
        return _resp(400, {"error": "질문을 입력해 주세요."})
    if len(question) > MAX_QUESTION_LEN:
        _log_metric(result="too_long", length=len(question))
        return _resp(400, {"error": f"질문은 {MAX_QUESTION_LEN}자 이내로 입력해 주세요."})
    if not KB_ID or not MODEL_ARN:
        _log_metric(result="not_configured", length=len(question))
        return _resp(503, {"error": "지식 베이스가 아직 연결되지 않았습니다."})

    try:
        answer, sources = rag_answer(question)
    except Exception as exc:  # Bedrock 호출 실패는 사용자에게 일반 메시지로, 로그에는 오류 종류만
        ms = int((time.time() - started) * 1000)
        cls, detail = _error_info(exc)
        _log_metric(result="error", error=cls, detail=detail, length=len(question), ms=ms)
        status = 429 if cls in ("ThrottlingException", "TooManyRequestsException") else 502
        return _resp(status, {"error": "답변을 만드는 중 문제가 생겼습니다. 잠시 후 다시 시도해 주세요."})

    ms = int((time.time() - started) * 1000)
    result = "ok" if sources else "no_source"
    _log_metric(result=result, length=len(question), sources=len(sources), ms=ms)
    body = {"answer": answer, "sources": sources, "elapsed_ms": ms, "version": APP_VERSION}
    if not sources:
        body["note"] = CONTACT_NOTE
    return _resp(200, body)


def handler(event, context):
    http = (event.get("requestContext") or {}).get("http") or {}
    method = http.get("method", "GET")
    path = event.get("rawPath", "/")

    if method == "GET" and path in ("/", "/index.html"):
        return _resp(200, HTML, "text/html; charset=utf-8")
    if method == "GET" and path == "/health":
        return _resp(200, {
            "status": "ok",
            "version": APP_VERSION,
            "region": os.environ.get("AWS_REGION"),
            "docs_bucket": DOCS_BUCKET,
            "knowledge_base": KB_ID or "not-connected",
            "model": MODEL_ARN.rsplit("/", 1)[-1] if MODEL_ARN else "not-set",
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })
    if method == "POST" and path == "/ask":
        return handle_ask(event)
    return _resp(404, {"error": "not found"})
