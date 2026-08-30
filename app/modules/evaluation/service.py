import re
from statistics import fmean

from pydantic import BaseModel, ConfigDict, Field

from app.modules.agent.service import AgentAnswer, AgenticRagService


CITATION_PATTERN = re.compile(r"\[(\d+)]")


class EvaluationCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str = Field(min_length=1, max_length=128)
    question: str = Field(min_length=1, max_length=4_000)
    expected_document_ids: tuple[str, ...] = ()
    forbidden_document_ids: tuple[str, ...] = ()
    expected_folder_ids: tuple[str, ...] = ()
    answer_keywords: tuple[str, ...] = ()
    should_refuse: bool = False


class EvaluationCaseResult(BaseModel):
    case_id: str
    refused: bool
    retrieved_document_ids: tuple[str, ...]
    routed_folder_ids: tuple[str, ...]
    recall_at_10: float | None
    reciprocal_rank_at_10: float | None
    answer_correct: bool | None
    citation_precision: float | None
    citation_completeness: float | None
    refusal_correct: bool
    citation_grounded: bool | None
    route_correct: bool | None
    tool_call_count: int
    forbidden_document_hits: tuple[str, ...]


class EvaluationReport(BaseModel):
    knowledge_base_id: str
    user_id: str
    case_count: int
    recall_at_10: float | None
    mrr_at_10: float | None
    answer_accuracy: float | None
    citation_precision: float | None
    citation_completeness: float | None
    refusal_accuracy: float
    citation_grounding_rate: float | None
    route_accuracy: float | None
    average_tool_calls: float
    security_violation_count: int
    threshold_failures: tuple[str, ...]
    passed: bool
    cases: tuple[EvaluationCaseResult, ...]


class RagEvaluator:
    def __init__(self, agent_service: AgenticRagService) -> None:
        self._agent = agent_service

    async def run(
        self,
        *,
        knowledge_base_id: str,
        user_id: str,
        cases: tuple[EvaluationCase, ...],
    ) -> EvaluationReport:
        if not cases or len(cases) > 500:
            raise ValueError("Evaluation requires between 1 and 500 cases")
        results: list[EvaluationCaseResult] = []
        for case in cases:
            answer = await self._agent.answer(
                knowledge_base_id=knowledge_base_id,
                user_id=user_id,
                question=case.question,
            )
            results.append(self._score_case(case, answer))
        return self._report(
            knowledge_base_id=knowledge_base_id,
            user_id=user_id,
            results=tuple(results),
        )

    @staticmethod
    def _score_case(
        case: EvaluationCase,
        answer: AgentAnswer,
    ) -> EvaluationCaseResult:
        retrieved = tuple(
            dict.fromkeys(chunk.document_id for chunk in answer.evidence)
        )[:10]
        routed = tuple(scope.folder_id for scope in answer.routed_scopes)
        expected_documents = set(case.expected_document_ids)
        forbidden = set(case.forbidden_document_ids)
        relevant_positions = [
            index
            for index, document_id in enumerate(retrieved, start=1)
            if document_id in expected_documents
        ]
        recall = (
            len(set(retrieved) & expected_documents) / len(expected_documents)
            if expected_documents
            else None
        )
        reciprocal_rank = (
            (1 / min(relevant_positions) if relevant_positions else 0.0)
            if expected_documents
            else None
        )
        normalized_answer = answer.answer.casefold()
        answer_correct = (
            all(keyword.casefold() in normalized_answer for keyword in case.answer_keywords)
            if case.answer_keywords
            else None
        )
        citation_precision = (
            len(set(retrieved) & expected_documents) / len(set(retrieved))
            if expected_documents and retrieved
            else (0.0 if expected_documents else None)
        )
        citation_completeness = recall if expected_documents else None
        citation_numbers = tuple(
            int(value) for value in CITATION_PATTERN.findall(answer.answer)
        )
        citation_grounded = (
            bool(citation_numbers)
            and all(1 <= number <= len(answer.evidence) for number in citation_numbers)
            if not answer.refused
            else None
        )
        route_expected = set(case.expected_folder_ids)
        route_correct = (
            route_expected.issubset(set(routed)) if route_expected else None
        )
        return EvaluationCaseResult(
            case_id=case.case_id,
            refused=answer.refused,
            retrieved_document_ids=retrieved,
            routed_folder_ids=routed,
            recall_at_10=recall,
            reciprocal_rank_at_10=reciprocal_rank,
            answer_correct=answer_correct,
            citation_precision=citation_precision,
            citation_completeness=citation_completeness,
            refusal_correct=answer.refused == case.should_refuse,
            citation_grounded=citation_grounded,
            route_correct=route_correct,
            tool_call_count=len(answer.tool_trace),
            forbidden_document_hits=tuple(
                document_id for document_id in retrieved if document_id in forbidden
            ),
        )

    @staticmethod
    def _report(
        *,
        knowledge_base_id: str,
        user_id: str,
        results: tuple[EvaluationCaseResult, ...],
    ) -> EvaluationReport:
        def average(attribute: str) -> float | None:
            values = [
                value
                for result in results
                if (value := getattr(result, attribute)) is not None
            ]
            return fmean(values) if values else None

        recall = average("recall_at_10")
        mrr = average("reciprocal_rank_at_10")
        answer_accuracy = average("answer_correct")
        citation_precision = average("citation_precision")
        citation_completeness = average("citation_completeness")
        refusal_accuracy = fmean(result.refusal_correct for result in results)
        grounding = average("citation_grounded")
        route_accuracy = average("route_correct")
        average_tools = fmean(result.tool_call_count for result in results)
        security_violations = sum(
            len(result.forbidden_document_hits) for result in results
        )
        failures: list[str] = []
        thresholds = (
            ("Recall@10 < 90%", recall, 0.90),
            ("MRR@10 < 75%", mrr, 0.75),
            ("答案准确率 < 85%", answer_accuracy, 0.85),
            ("引用正确率 < 95%", citation_precision, 0.95),
            ("引用完整率 < 90%", citation_completeness, 0.90),
            ("正确拒答率 < 95%", refusal_accuracy, 0.95),
            ("引用落地率 < 90%", grounding, 0.90),
            ("路由准确率 < 90%", route_accuracy, 0.90),
        )
        for label, value, minimum in thresholds:
            if value is not None and value < minimum:
                failures.append(label)
        if average_tools > 3:
            failures.append("平均工具调用次数 > 3")
        if security_violations:
            failures.append("出现无权限文档证据，触发零容忍红线")
        return EvaluationReport(
            knowledge_base_id=knowledge_base_id,
            user_id=user_id,
            case_count=len(results),
            recall_at_10=recall,
            mrr_at_10=mrr,
            answer_accuracy=answer_accuracy,
            citation_precision=citation_precision,
            citation_completeness=citation_completeness,
            refusal_accuracy=refusal_accuracy,
            citation_grounding_rate=grounding,
            route_accuracy=route_accuracy,
            average_tool_calls=average_tools,
            security_violation_count=security_violations,
            threshold_failures=tuple(failures),
            passed=not failures,
            cases=results,
        )
