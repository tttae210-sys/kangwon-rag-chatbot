"""lambda/app.py 로컬 테스트 (Bedrock 호출은 가짜 클라이언트로 대체).

실행: python3 -m unittest discover -s tests -v
"""
import json
import os
import sys
import unittest

os.environ.update(KNOWLEDGE_BASE_ID="KBTEST", MODEL_ARN="arn:aws:bedrock:ap-northeast-2:1:inference-profile/test",
                  DOCS_BUCKET="bucket", AWS_REGION="ap-northeast-2")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lambda"))
import app  # noqa: E402


def ev(method, path, body=None):
    e = {"rawPath": path, "requestContext": {"http": {"method": method}}}
    if body is not None:
        e["body"] = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
    return e


def ref(title, uri, text, url="https://kangwon.ac.kr/x"):
    return {"content": {"text": text}, "location": {"s3Location": {"uri": uri}},
            "metadata": {"title": title, "source_url": url, "posted_date": "2026-06-08", "doc_type": "학사공지",
                         "x-amz-bedrock-kb-source-uri": uri}}


class FakeClient:
    def __init__(self, resp=None, exc=None):
        self.resp, self.exc, self.calls = resp, exc, []

    def retrieve_and_generate(self, **kw):
        self.calls.append(kw)
        if self.exc:
            raise self.exc
        return self.resp


class ClientError(Exception):
    def __init__(self, code):
        self.response = {"Error": {"Code": code}}


class T(unittest.TestCase):
    def setUp(self):
        app.KB_ID, app.MODEL_ARN = "KBTEST", os.environ["MODEL_ARN"]

    def call(self, e):
        r = app.handler(e, None)
        return r["statusCode"], (json.loads(r["body"]) if "json" in r["headers"]["Content-Type"] else r["body"])

    def test_page(self):
        s, b = self.call(ev("GET", "/"))
        self.assertEqual(s, 200)
        self.assertIn("원문 보기", b)

    def test_health(self):
        s, b = self.call(ev("GET", "/health"))
        self.assertEqual((s, b["knowledge_base"], b["version"]), (200, "KBTEST", "week3-mvp"))

    def test_answer_with_sources_dedup(self):
        uri = "s3://bucket/docs/knu/leave-return-2026-2.md"
        app._client = FakeClient({"output": {"text": "복학 1차 신청은 2026. 7. 13.부터 8. 31.까지입니다."},
                                  "citations": [{"retrievedReferences": [ref("2026-2 휴복학", uri, "복학 1차 " * 50)]},
                                                {"retrievedReferences": [ref("2026-2 휴복학", uri, "중복")]}]})
        s, b = self.call(ev("POST", "/ask", {"question": "복학 신청 기간이 언제야?"}))
        self.assertEqual(s, 200)
        self.assertEqual(len(b["sources"]), 1)
        self.assertTrue(b["sources"][0]["excerpt"].endswith("…"))
        cfg = app._client.calls[0]["retrieveAndGenerateConfiguration"]["knowledgeBaseConfiguration"]
        self.assertIn("$search_results$", cfg["generationConfiguration"]["promptTemplate"]["textPromptTemplate"])

    def test_excerpt_skips_doc_header(self):
        raw = "# 2026학년도 2학기 휴학 및 복학 신청 안내\n\n> 출처: 강원대학교 학사공지\n> 수집일: 2026-12-02\n\n## 일정\n|---|---|\n| 복학 1차 | 2026. 7. 13. ~ 8. 31. |"
        self.assertEqual(app.clean_excerpt(raw), "복학 1차 2026. 7. 13. ~ 8. 31.")
        self.assertEqual(app.clean_excerpt("이수학점을 적용한다. ## 조기졸업 - 대상: 6학기"), "이수학점을 적용한다. 조기졸업 - 대상: 6학기")

    def test_no_citation_becomes_no_evidence(self):
        app._client = FakeClient({"output": {"text": "학식은 맛있습니다."}, "citations": []})
        s, b = self.call(ev("POST", "/ask", {"question": "학식 메뉴 알려줘"}))
        self.assertEqual((s, b["answer"], b["sources"]), (200, app.NO_EVIDENCE, []))
        self.assertIn("학과사무실", b["note"])

    def test_bedrock_error(self):
        app._client = FakeClient(exc=ClientError("AccessDeniedException"))
        s, b = self.call(ev("POST", "/ask", {"question": "장학금"}))
        self.assertEqual(s, 502)
        app._client = FakeClient(exc=ClientError("ThrottlingException"))
        self.assertEqual(self.call(ev("POST", "/ask", {"question": "장학금"}))[0], 429)

    def test_validation(self):
        self.assertEqual(self.call(ev("POST", "/ask", {"question": "  "}))[0], 400)
        self.assertEqual(self.call(ev("POST", "/ask", {"question": "가" * 301}))[0], 400)
        self.assertEqual(self.call(ev("POST", "/ask", "{bad"))[0], 400)
        self.assertEqual(self.call(ev("GET", "/nope"))[0], 404)

    def test_not_configured(self):
        app.KB_ID = ""
        self.assertEqual(self.call(ev("POST", "/ask", {"question": "복학"}))[0], 503)


if __name__ == "__main__":
    unittest.main()
