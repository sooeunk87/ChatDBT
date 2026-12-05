"""Check real Responses API function calling without accessing a project or printing credentials."""
import json
import os
import sys

from openai import OpenAI
from dotenv import load_dotenv
from pathlib import Path

from backend.agent import TOOLS


def main():
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        print("OPENAI_API_KEY 미설정. ChatDBT-v2/.env 또는 서버 환경 변수에 설정하세요.")
        return 2
    model = os.getenv("OPENAI_MODEL", "gpt-4.1-mini")
    try:
        with OpenAI(api_key=key, timeout=25, max_retries=0) as client:
            request = [dict(role="user", content="Call get_design, then summarize its empty test result in one sentence.")]
            result = client.responses.create(model=model, input=request, tools=TOOLS[:1],
                tool_choice={"type": "function", "name": "get_design"}, parallel_tool_calls=False, store=False)
            calls = [item for item in result.output if item.type == "function_call" and item.name == "get_design"]
            if len(calls) != 1:
                print("Function Calling 확인 실패: 예상한 도구 호출을 받지 못했습니다.")
                return 1
            request.extend(item.model_dump(exclude_none=True) for item in result.output)
            request.append(dict(type="function_call_output", call_id=calls[0].call_id,
                                output=json.dumps(dict(status="ok", design=dict(tables=[])))))
            reply = client.responses.create(model=model, input=request, tools=TOOLS[:1], tool_choice="none", store=False)
            if not reply.output_text.strip():
                print("도구 실행 결과에 대한 후속 응답이 없었습니다.")
                return 1
            print("Responses API 호출, get_design 도구 요청, 도구 결과 제출 및 후속 답변 확인 완료.")
            return 0
    except Exception as error:
        status = getattr(error, "status_code", None)
        print(f"실제 API 연결 확인 실패: {type(error).__name__}" + (f" (HTTP {status})" if status else ""))
        return 1


if __name__ == "__main__":
    sys.exit(main())
