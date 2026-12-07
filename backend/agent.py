"""Responses API tool loop. All edits remain provisional until the HTTP transaction commits."""
import json
import os
import time
from dataclasses import dataclass, field
from typing import Literal


from pydantic import ValidationError

from backend.data import Query, RowBatch, RowChange
from backend.design import Batch, Design, InitialDesign, OP_FIELDS, Shape, apply_batch, initial_design
from backend.production import AILimit
from backend.review import analyze, coverage, structured


INSTRUCTIONS = """당신은 ChatDBT의 관계형 데이터베이스 설계 전문가 DBT입니다.
설계 작업 전 get_design을 호출해 현재 구조와 ID를 확인하세요. 빈 프로젝트의 초기 요청에는 합리적인 구조를 제안하고 가정을 짧게 설명하세요.
기존 설계는 필요한 부분만 변경하세요. 요청하지 않은 객체를 제거하지 말고 이름 변경에는 같은 ID를 쓰세요.
빈 설계에는 create_initial_design으로 전체 테이블과 제약조건을 한 번에 제출하세요.
초기 설계와 신규 객체에는 ID를 지정하지 마세요. 서버가 발급합니다. 테이블과 컬럼 참조는 해당 이름을 사용하세요.
업무상 구별하는 상태의 허용값이 나열되면 CHECK IN 또는 제한된 참조 테이블을 사용하세요.
경과 시간, 수량처럼 음수가 의미 없는 값은 CHECK >= 0을 고려하고, 같은 대상·시점의 중복 금지에는 복합 UNIQUE를 사용하세요.
보존이 명시된 기록은 직접 또는 간접 CASCADE 삭제 경로가 없도록 구성하세요.
컬럼간 조건과 자동화 요구처럼 현재 설계 모델로 강제할 수 없는 정책은 별도 업무 로직으로 설명하세요.
기존 설계는 apply_design_changes를 사용하세요. 연관된 작업은 한 배열에 순서대로 넣고, 추가한 객체도 이름으로 참조하세요.
add_table에는 name과 description만, add_column에는 table과 완전한 column 정의만 넣으세요.
기존 테이블과 컬럼은 현재 이름 또는 조회한 ID로 지정하세요. 수정할 필요가 없는 nullable 인자는 null로 전달하세요.
edit_column에서 DEFAULT 삭제는 clear_default=true를 사용하세요. 새 외래키를 추가하는 put_fk의 target은 null, 기존 외래키 수정은 기존 ID입니다.
비어 있는 목록은 []를 사용하세요. 컬럼의 기본값이 없으면 default는 null입니다.
삭제 전 참조 제약을 제거하거나 변경하는 연관 작업을 같은 배열에 넣으세요. 사용자가 요청하지 않은 파괴적 변경은 제안하지 마세요.
도구 결과 staged는 검증된 변경 제안입니다. 최종 저장과 사용자 확인은 서버가 처리하므로 답변에서 성공을 선행 선언하지 마세요.
도구가 errors를 반환하면 원인을 확인해 연관 작업을 함께 수정하거나 사용자에게 알려주세요.
설계 초안과 실제 DB는 별개입니다. 실제 데이터 요청에는 get_database_schema로 실제 구조를 확인하세요.
사용자가 실제 DB 구축을 명시적으로 요청한 경우에만 build_database를 호출하세요. 이 도구의 성공 결과가 있어야 구축 완료라고 말할 수 있습니다.
가져온 DECIMAL과 넓은 정수는 원본 정밀도를 위해 숫자 문자열로 저장될 수 있습니다. 정확한 합계나 정렬을 SQLite CAST나 SUM으로 보장한다고 답하지 마세요.
실제 데이터 조회 전에 get_database_schema를 호출하고, 답변에는 query_database의 결과만 사용하세요. 조회 SQL과 결과는 화면에 별도로 표시됩니다.
결과가 비어 있고 잘리지 않았으면 데이터가 없음을 알려 주세요. 잘린 경우 전체 결과인 것처럼 설명하지 마세요.
단일 행은 propose_row_change, 여러 행 또는 가상 데이터는 propose_row_batch로 한 번에 제안하세요.
여러 행을 추가할 때는 inserts에 테이블별 columns와 값 배열 rows를 한 번씩 넣으세요. changes는 기본키를 직접 지정한 여러 행 수정·삭제, matching은 조건 변경에 사용합니다. 한 방식만 쓰고 나머지는 [] 또는 null입니다.
테스트용 데이터나 아무 이름처럼 가상의 데이터가 요청되면 synthetic=true로 설정하세요. 외래키와 제약을 확인하고 부모부터 순서대로 넣으세요.
SQLite의 단일 INTEGER 기본키가 자동 배정 가능하고 참조 대상이 아니라면, 가상 행 등록에서 사용자가 직접 지정하지 않은
키 컬럼은 inserts.columns와 rows에서 생략하세요. 자식 행이 새 부모 키를 참조해야 한다면 현재 키를 조회해 충돌을 피하세요.
조건 변경은 where에 실제 컬럼과 명확한 비교만 지정하세요. 수정·삭제 대상이나 조건이 모호하면 먼저 사용자에게 확인하세요.
조건부 수정·삭제 전에는 query_database로 실제 저장값과 대상 범위를 확인하세요. 의미상 상태 이름은 번역해서 추측하지 말고
SELECT DISTINCT 같은 조회로 실제 값이나 CHECK 제약을 대조하세요. 첫 조건에 일치하는 행이 없으면 단정하지 말고 실제 저장값을 조회하세요.
대상과 변경 내용이 확정된 현재 요청에만 변경 도구를 사용하세요. 모호하면 자연어로 질문하세요.
오류 후 같은 입력을 반복하지 마세요. 고칠 수 없거나 사용자 정보가 부족하면 도구 없이 답변하세요.
이번 요청에 대응하는 도구 결과가 없으면 실행이나 제안이 완료됐다고 답변하지 마세요.
수정·삭제에는 실제 DB의 기본키 전체를 key에 전달하세요. 추가에는 key를 [], 삭제에는 values를 []로 전달하세요.
한 요청에서 설계 변경과 실제 DB 구축 또는 데이터 변경을 함께 처리하지 마세요.
"""

def strict_parameters(model):
    """Use the validation schema with the Responses API's required-field rules."""
    def normalize(node):
        if isinstance(node, dict):
            node.pop("default", None)
            if "const" in node:
                node["enum"] = [node.pop("const")]
            if "properties" in node:
                node["additionalProperties"] = False
                node["required"] = list(node["properties"])
            for field, child in node.items():
                if field in ("properties", "$defs"):
                    for definition in child.values():
                        normalize(definition)
                else:
                    normalize(child)
        elif isinstance(node, list):
            for child in node:
                normalize(child)

    schema = model.model_json_schema()
    definitions = schema.get("$defs", {})
    sqlite_types = {"INTEGER", "TEXT", "REAL", "BLOB", "NUMERIC"}
    definitions.pop("NativeColumn", None)
    definitions.pop("SourceColumn", None)
    for name in ("ColumnSpec", "ColumnPatch"):
        properties = definitions.get(name, {}).get("properties", {})
        properties.pop("native", None)
        choices = properties.get("type", {})
        for node in choices.get("anyOf", [choices]):
            if "enum" in node:
                node["enum"] = [kind for kind in node["enum"] if kind in sqlite_types]
    normalize(schema)
    return schema


MUTATIONS = {
    "create_initial_design": (InitialDesign, initial_design, "빈 프로젝트의 전체 초기 설계를 검증합니다."),
    "apply_design_changes": (Batch, apply_batch, "기존 설계에 연관 변경을 한 배치로 검증합니다."),
}


class NoArguments(Shape):
    pass


class TurnIntent(Shape):
    scope: Literal["answer", "clarify", "design", "read", "change", "build", "diagnose"]
    actions: list[Literal["insert", "update", "delete"]]
    question: str | None


INTENT_INSTRUCTIONS = """마지막 사용자 메시지에 대해 이번 요청의 작업 범위만 분류하세요.
이전 메시지는 명시적으로 이어지는 대상이나 직전 확인 질문에 대한 답을 해석하는 데만 활용하세요.
이전 작업을 자동으로 재시도하거나 재개하지 마세요. 일반 설명은 answer, 조회와 상태 확인은 read,
설계 초안 생성·구조 변경은 design, 실제 DB 최초 구축을 명시적으로 요청한 경우만 build입니다.
기존 데이터를 세거나 집계·비교·조인해 결과를 알려 달라는 요청은 read입니다. SQL이 언급돼도 구조 변경 요청이 아닙니다.
컬럼·테이블·관계·제약 추가, 업무 규칙이나 삭제 정책을 '설계'에 반영하라는 요청은 design입니다.
특정 행을 지금 삭제하라는 요청과 향후 적용할 삭제 정책을 정의하라는 요청을 구분하세요.
설계 요청의 충돌·세부 모호함은 후속 설계 분석이 담당하므로 분류 단계에서 clarify로 가로채지 마세요.
현재 설계 자체의 문제나 품질을 명시적으로 진단해 달라는 요청은 diagnose입니다.
이 애플리케이션에서 관리할 대상이나 만들고 싶은 업무 시스템만 말해도 초기 데이터베이스 설계 요청입니다.
파일 형식이나 프로그램 종류를 되묻지 말고 design으로 분류하세요.
직전 설계 충돌·모호함에 대한 정책 답변은 원래 설계 요청을 이어가는 design입니다.
실제 행 변경은 change이며 허용할 실제 동작을 actions에 넣으세요. 다른 범위의 actions는 []입니다.
이미 존재하는 테이블을 가상·샘플 레코드로 채우거나 실제 행 추가의 확인용 제안을 요청하면 change와 insert입니다.
샘플 행의 값을 생성하라는 의도를 테이블이나 스키마 생성으로 해석하지 마세요.
실제 행 수정·삭제는 어떤 행인지 식별할 수 있어야 합니다. 수정하는 값도 명확해야 합니다.
현재 저장된 행을 조작하라는 요청에서 불필요함·이상함 등의 기준이나 대상·조건·새 값이 부족할 때만 clarify입니다.
미래에 적용되는 동작 규칙, 현재 설계가 준수할 업무 정책, 상충하는 설계 조건은 항상 design으로 라우팅하세요.
명시적 구조 설계 의도가 있으면 삭제·수정 같은 단어가 등장해도 행 조작으로 분류하지 마세요.
요청한 작업 자체가 불분명하면 삭제 등 특정 동작을 가정하지 말고 원하는 작업도 물어보세요.
clarify에서는 사용자 언어로 짧고 자연스러운 확인 질문을 question에 넣으세요. 가정한 조건이나 실제 작업 결과를 말하지 마세요.
가상 데이터 추가에 필드값 생성을 맡긴 경우 창작할 값 자체는 확인 질문의 이유가 아닙니다.
분류 결과는 작업 승인이 아닙니다."""


def classify_turn(client, model, history):
    response = client.responses.create(
        model=model, instructions=INTENT_INSTRUCTIONS, input=history, store=False, max_output_tokens=350,
        text={"format": {"type": "json_schema", "name": "turn_intent", "strict": True,
                         "schema": strict_parameters(TurnIntent)}},
    )
    return TurnIntent.model_validate_json(response.output_text)


TOOLS = [
    dict(type="function", name="get_design", description="현재 프로젝트의 설계 초안과 객체 ID를 읽습니다.",
         parameters=strict_parameters(NoArguments), strict=True),
    *(dict(type="function", name=name, description=description, parameters=strict_parameters(model), strict=True)
      for name, (model, _, description) in MUTATIONS.items()),
]
DATA_MODELS = {
    "get_database_status": (NoArguments, "프로젝트의 실제 DB 구축 상태와 적용 설계 버전을 읽습니다."),
    "get_database_schema": (NoArguments, "실제 DB의 테이블, 컬럼, 키와 DDL을 읽습니다."),
    "build_database": (NoArguments, "저장된 설계를 검증하여 실제 프로젝트 DB를 최초 구축합니다."),
    "query_database": (Query, "실제 프로젝트 DB에서 제한된 읽기 전용 SELECT를 실행합니다."),
    "diagnose_design": (NoArguments, "현재 설계 초안을 읽기 전용으로 진단하고 진단 탭에 저장합니다."),
    "propose_row_change": (RowChange, "실제 DB의 한 행 변경을 사용자 확인용으로 제안합니다."),
    "propose_row_batch": (RowBatch, "최대 100행을 일괄 제안합니다. 명시적 행 목록 또는 조건 변경과 가상 데이터 추가를 지원합니다."),
}
ROW_PROPOSALS = {"propose_row_change", "propose_row_batch"}
DATA_TOOLS = [
    dict(type="function", name=name, description=description, strict=True,
         parameters=strict_parameters(model))
    for name, (model, description) in DATA_MODELS.items()
]


def argument_errors(exc, arguments, model):
    if model is not Batch:
        return exc.errors(include_input=False, include_url=False, include_context=False)
    # A union reports every other action too. Retain only the selected action's errors.
    try:
        operations = json.loads(arguments).get("operations")
    except (ValueError, AttributeError):
        operations = None
    errors = []
    for issue in exc.errors(include_input=False, include_url=False, include_context=False):
        path = issue["loc"]
        if isinstance(operations, list) and len(path) >= 3 and path[0] == "operations" and isinstance(path[1], int):
            operation = operations[path[1]]
            action = operation.get("op") if isinstance(operation, dict) else None
            if action not in OP_FIELDS or path[2] != action:
                continue
        errors.append(issue)
    return errors or [{"loc": ["operations"], "msg": "지원하는 op와 작업별 입력 필드를 확인하세요."}]


MAX_ROUNDS = 7
MAX_CALLS = 12
ROUND_START_WINDOW = 165


@dataclass
class AgentResult:
    reply: str
    design: Design | None = None
    changes: list[str] = field(default_factory=list)
    destructive: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    data_events: list[dict] = field(default_factory=list)
    data_proposal: tuple[int, RowChange | RowBatch, dict] | None = None
    analysis: dict | None = None


def run_agent(client, model, history, design, database=None, trace=None, pending_quotes=(), dummy=None):
    context = list(history)
    tools = TOOLS
    intent = (TurnIntent(scope="change", actions=["insert"], question=None) if dummy
              else classify_turn(client, model, history) if database else None)
    if dummy:
        context.insert(0, dict(role="developer", content=(
            f"이번 요청은 {dummy[0]} 테이블에 정확히 {dummy[1]}행의 가상 데이터를 제안하는 작업입니다. "
            "propose_row_batch에서 synthetic=true와 inserts만 사용하세요. 다른 테이블은 조회만 허용됩니다. "
            "실제 스키마와 기존 키를 확인하고 필요한 FK 값은 SELECT로 부모 테이블에서 확인하세요. "
            "AUTOINCREMENT와 생성 컬럼은 생략하고, 생략한 필드는 실제 DEFAULT를 사용합니다. "
            "CHECK·UNIQUE·NOT NULL을 만족하고 기존 행과 충돌하지 않아야 합니다. 제약을 만족할 수 없으면 원인을 설명하세요."
        )))
    analysis = None
    if intent and intent.scope == "design":
        try:
            preflight = analyze(client, model, history, design)
        except AILimit:
            raise
        except Exception as exc:
            return AgentResult("요구사항 분석을 완료하지 못했습니다. 설계를 변경하지 않았습니다.",
                               errors=[f"설계 전 분석 실패 ({type(exc).__name__})"])
        analysis = preflight.model_dump()
        if preflight.state in ("ambiguity", "conflict"):
            question = preflight.question or "아래 요구사항이 동시에 적용되기 어렵습니다. 적용할 정책을 알려 주세요."
            return AgentResult(question, analysis=analysis)
        context.insert(0, dict(role="developer", content=(
            "확인된 설계 가정: " + json.dumps(preflight.assumptions, ensure_ascii=False)
            + " 선택적 요구에 입력 강제를 추가하지 마세요. PK가 보장하는 고유성에 UNIQUE를 중복 선언하지 마세요. "
            "복합 PK의 개별 컬럼을 고유값으로 가정하지 마세요. 이미 결정한 업무 정책을 존중하고 위임된 기술 결정은 직접 "
            "처리하세요. 이력 컬럼 추가는 자동 복사가 아닙니다. 관련 키, NULL 허용, 참조 정책과 DDL 전체를 확인하세요."
            + (" 직전 충돌의 관련 구절은 다음과 같습니다. 실제로 교체된 정책만 제외하세요. "
               + json.dumps(pending_quotes, ensure_ascii=False) if pending_quotes else "")
        )))
    if intent:
        if intent.scope == "clarify" or (intent.scope == "change" and not intent.actions):
            if trace is not None:
                trace.append("clarify")
            return AgentResult((intent.question or "").strip() or "어느 데이터에 어떤 변경을 원하시는지 알려 주시겠어요?")
        readable = {"get_design", "get_database_status", "get_database_schema", "query_database"}
        allowed = {
            "answer": set(), "read": readable, "design": {"get_design", *MUTATIONS},
            "change": readable | ROW_PROPOSALS, "build": {"get_database_status", "build_database"},
            "diagnose": {"diagnose_design"},
        }[intent.scope]
        if dummy:
            allowed.discard("propose_row_change")
        tools = [tool for tool in TOOLS + DATA_TOOLS if tool["name"] in allowed]
    allowed_names = {tool["name"] for tool in tools}
    draft = design
    read = False
    calls = 0
    changes, destructive, errors = [], [], []
    invalid_edit = False
    data_events = []
    proposal = None
    database_read = False
    data_queried = False
    recover_schema = False
    recover_query = False
    checked_empty = False
    database_built = False
    failed_calls = set()
    failure_limit = False
    deadline = time.monotonic() + ROUND_START_WINDOW
    for round_number in range(MAX_ROUNDS):
        if time.monotonic() >= deadline:
            break
        tool_choice = "auto"
        if not failure_limit and recover_schema:
            tool_choice = {"type": "function", "name": "get_database_schema"}
            recover_schema = False
        if (not failure_limit and intent and intent.scope == "read" and round_number == 0
                and any(table.imported for table in design.tables)):
            tool_choice = {"type": "function", "name": "get_database_schema"}
        if not failure_limit and intent and intent.scope == "design" and round_number == 0:
            tool_choice = {"type": "function", "name": "get_design"}
        if not failure_limit and intent and intent.scope == "diagnose":
            if round_number == 0:
                tool_choice = {"type": "function", "name": "diagnose_design"}
            else:
                tools = []
        if not failure_limit and intent and intent.scope == "change":
            if round_number == 0:
                tool_choice = {"type": "function", "name": "get_database_schema"}
            elif recover_query:
                tool_choice = {"type": "function", "name": "query_database"}
                context.append({"role": "developer", "content": (
                    "조건 조회가 비어 있습니다. 방금 추정한 조건값으로 다시 좁히지 말고 실제 컬럼의 저장값을 "
                    "SELECT DISTINCT 또는 GROUP BY로 확인하세요. 확인한 값과 사용자 조건을 대조한 후에만 변경을 제안하세요."
                )})
                recover_query = False
                checked_empty = True
        response = client.responses.create(model=model, instructions=INSTRUCTIONS, input=context,
                                           tools=[] if failure_limit else tools,
                                           parallel_tool_calls=False, store=False, max_output_tokens=10000,
                                           tool_choice=tool_choice)
        requested = [item for item in response.output if item.type == "function_call"]
        if not requested:
            reply = response.output_text.strip()
            if not reply:
                raise ValueError("empty_response")
            if invalid_edit:
                return AgentResult("검증 오류로 설계를 저장하지 않았습니다." if analysis else reply,
                                   errors=errors, data_events=data_events, analysis=analysis)
            if draft != design and analysis:
                stage = "반영 검사"
                # The reviewer must see prior policies individually to identify genuinely replaced clauses.
                try:
                    report, unverified = coverage(client, model, history, draft)
                    repairable = [item.model_dump() for item in report.items
                                  if item.essential and item.repairable and item.status in ("missing", "partial")]
                    if repairable:
                        stage = "후보 보완"
                        patch = structured(client, model, Batch, """
검증된 인용의 누락만 보완할 최소 변경 배치를 작성하세요. 기존 테이블과 컬럼은 변경 대상이 아니면 유지하세요.
기존 키 및 CHECK 설정을 변경할 때 무관한 제약을 보존하세요. 신규 참조는 이름으로 지정하세요.
set_checks는 checks 목록 전체를 설정하며 CHECK의 column은 컬럼 이름 또는 내부 ID입니다.
외래키 수정 put_fk의 target에는 기존 외래키 내부 ID를 넣고 foreign_key에 columns, target_table, target_columns,
on_delete, on_update를 모두 지정하세요. 새 외래키에만 target=null을 사용합니다.
""", dict(current=draft.model_dump(), omissions=repairable))
                        draft, extra, risk = apply_batch(draft, patch)
                        changes.extend(extra)
                        destructive.extend(risk)
                        stage = "보완 후 반영 검사"
                        report, unverified = coverage(client, model, history, draft)
                    analysis["coverage"] = [item.model_dump() for item in report.items]
                    analysis["unverified"] = unverified
                except AILimit:
                    raise
                except Exception as exc:
                    return AgentResult("요구사항 반영 검사를 완료하지 못했습니다. 설계를 저장하지 않았습니다.",
                                       errors=[f"{stage} 실패 ({type(exc).__name__})"], analysis=analysis)
                blockers = [item.detail for item in report.items if item.essential and item.status != "covered"]
                if unverified:
                    blockers.append("일부 검사 결과의 사용자 원문을 확인하지 못했습니다.")
                if blockers:
                    return AgentResult("핵심 요구사항을 반영하지 못해 기존 설계를 유지했습니다.",
                                       errors=blockers, analysis=analysis)
                if not design.tables:
                    destructive.clear()
            return AgentResult(reply, draft if draft != design else None, changes, destructive,
                               data_events=data_events, data_proposal=proposal, analysis=analysis)
        calls += len(requested)
        if calls > MAX_CALLS:
            break
        context.extend(item.model_dump(exclude_none=True) for item in response.output)
        for call in requested:
            try:
                fingerprint = json.dumps(json.loads(call.arguments), sort_keys=True)
            except ValueError:
                fingerprint = call.arguments
            signature = (call.name, fingerprint, read, database_read, data_queried, len(changes), bool(proposal))
            try:
                if failure_limit or signature in failed_calls:
                    raise ValueError("같은 작업의 반복을 중단했습니다. 수정된 조건이 필요합니다.")
                if call.name not in allowed_names:
                    raise ValueError("현재 요청 범위에서 이 도구는 사용할 수 없습니다.")
                if call.name == "get_design":
                    NoArguments.model_validate_json(call.arguments)
                    read = True
                    output = dict(status="ok", design=draft.model_dump())
                elif call.name in MUTATIONS and read:
                    if database_built or proposal:
                        raise ValueError("설계 변경은 실제 DB 구축 또는 데이터 변경 제안과 별도 요청으로 진행하세요.")
                    model_type, apply, _ = MUTATIONS[call.name]
                    if call.name == "apply_design_changes" and not draft.tables:
                        raise ValueError("빈 프로젝트는 create_initial_design을 호출하세요.")
                    try:
                        arguments = model_type.model_validate_json(call.arguments)
                    except ValidationError as exc:
                        details = argument_errors(exc, call.arguments, model_type)
                        raise ValueError(" / ".join(f"{'.'.join(map(str, item['loc']))}: {item['msg']}"
                                                  for item in details[:8])) from exc
                    draft, applied, risk = apply(draft, arguments)
                    changes.extend(applied)
                    destructive.extend(risk)
                    invalid_edit = False
                    output = dict(status="staged", changes=applied, confirmation_required=bool(destructive),
                                  design=draft.model_dump())
                elif database and call.name in DATA_MODELS:
                    wire = DATA_MODELS[call.name][0]
                    arguments = wire.model_validate_json(call.arguments)
                    proposing = call.name in ROW_PROPOSALS
                    if proposing and intent:
                        if isinstance(arguments, RowChange):
                            actions = {arguments.action}
                        elif arguments.matching:
                            actions = {arguments.matching.action}
                            if not data_queried:
                                raise ValueError("조건 변경 전에 query_database로 실제 저장값과 대상 범위를 확인하세요.")
                        else:
                            actions = {"insert"} if arguments.inserts else {row.action for row in arguments.changes}
                        if not actions <= set(intent.actions):
                            raise ValueError("현재 요청에서 확인된 작업과 다른 행 변경을 실행할 수 없습니다.")
                    if (call.name == "query_database" or proposing) and not database_read:
                        recover_schema = bool(intent and intent.scope == "read")
                        raise ValueError("먼저 get_database_schema를 호출해 실제 DB 구조를 확인하세요.")
                    if (call.name == "build_database" or proposing) and (draft != design or proposal):
                        raise ValueError("설계 변경이나 다른 변경 제안은 별도 요청으로 처리하세요.")
                    output = database(call.name, arguments)
                    if call.name == "get_database_schema":
                        database_read = True
                    if call.name == "query_database":
                        data_queried = True
                        if not dummy and intent.scope == "change" and not output.get("rows") and not checked_empty:
                            recover_query = True
                    if call.name == "build_database":
                        database_built = output.get("status") in ("built", "outdated")
                    if proposing:
                        proposal = (output["revision"], arguments, output["preview"])
                        output = {**output, "preview": {key: value for key, value in output["preview"].items() if key != "targets"}}
                    if not dummy and call.name in ("query_database", "build_database"):
                        data_events.append(dict(tool=call.name, result=output))
                    if call.name == "build_database" or proposing or (call.name == "query_database" and intent.scope == "read"):
                        invalid_edit = False
                else:
                    raise ValueError("설계 변경 전에 get_design을 호출해야 합니다.")
            except ValueError as exc:
                failure_limit = signature in failed_calls or len(errors) >= 2
                failed_calls.add(signature)
                errors.append(str(exc)[:400])
                invalid_edit = True
                output = dict(status="error", errors=[errors[-1]])
            if trace is not None:
                trace.append(f"{call.name}:{output.get('status', 'ok')}")
            context.append(dict(type="function_call_output", call_id=call.call_id,
                                output=json.dumps(output, ensure_ascii=False)))
    return AgentResult("도구 실행 한도에 도달했습니다. 요청을 나눠 다시 시도해 주세요.",
                       errors=[*errors, "도구 실행 한도 초과"], data_events=data_events)


def openai_agent(history, design, database=None, trace=None, pending_quotes=(), dummy=None, *, client_factory):
    with client_factory() as client:
        return run_agent(client, os.getenv("OPENAI_MODEL", "gpt-4.1-mini"), history, design, database, trace, pending_quotes, dummy)
