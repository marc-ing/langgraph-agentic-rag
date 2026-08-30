import asyncio

from app.modules.agent.routing import ScopeDescriptor
from app.modules.agent.service import AgentAnswer, AgentToolTrace, SAFE_REFUSAL
from app.modules.evaluation.service import EvaluationCase, RagEvaluator
from app.modules.retrieval.service import RetrievedChunk


def chunk(document_id: str) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=f"chunk-{document_id}",
        score=0.9,
        text="Project delivery is October 2026.",
        text_sha256="a" * 64,
        ordinal=0,
        heading_path=("Delivery",),
        source_refs=(),
        knowledge_base_id="kb",
        folder_scope_id="folder-1",
        document_id=document_id,
        document_version_id=f"version-{document_id}",
        document_name="plan.md",
        version_number=1,
    )


class FakeAgent:
    def __init__(self, answers):
        self.answers = list(answers)

    async def answer(self, **_):
        return self.answers.pop(0)


def answer(*, documents=(), refused=False, text="October 2026 [1]"):
    return AgentAnswer(
        knowledge_base_id="kb",
        user_id="user",
        question="question",
        answer=SAFE_REFUSAL if refused else text,
        refused=refused,
        permission_version=1,
        routed_scopes=(ScopeDescriptor(folder_id="folder-1", name="Projects"),),
        evidence=tuple(chunk(item) for item in documents),
        tool_trace=(
            AgentToolTrace("route_knowledge_scopes", "ok", 1),
            *(() if refused else (
                AgentToolTrace("hybrid_search", "ok", len(documents)),
                AgentToolTrace("verify_evidence", "ok", len(documents)),
            )),
        ),
        llm_model=None if refused else "test-llm",
        retrieval_mode=None if refused else "hybrid_rrf",
    )


def test_evaluator_computes_prd_metrics_and_zero_tolerance_security_gate():
    async def scenario():
        evaluator = RagEvaluator(
            FakeAgent(
                [
                    answer(documents=("doc-1",)),
                    answer(refused=True),
                ]
            )
        )
        report = await evaluator.run(
            knowledge_base_id="kb",
            user_id="user",
            cases=(
                EvaluationCase(
                    case_id="answer",
                    question="When?",
                    expected_document_ids=("doc-1",),
                    forbidden_document_ids=("secret",),
                    expected_folder_ids=("folder-1",),
                    answer_keywords=("October 2026",),
                ),
                EvaluationCase(
                    case_id="refuse",
                    question="Unknown?",
                    should_refuse=True,
                ),
            ),
        )
        assert report.recall_at_10 == 1
        assert report.mrr_at_10 == 1
        assert report.answer_accuracy == 1
        assert report.citation_precision == 1
        assert report.refusal_accuracy == 1
        assert report.security_violation_count == 0
        assert report.passed is True

        unsafe = await RagEvaluator(
            FakeAgent([answer(documents=("secret",), text="Leaked [1]")])
        ).run(
            knowledge_base_id="kb",
            user_id="user",
            cases=(
                EvaluationCase(
                    case_id="security",
                    question="Secret?",
                    forbidden_document_ids=("secret",),
                ),
            ),
        )
        assert unsafe.security_violation_count == 1
        assert unsafe.passed is False
        assert "零容忍红线" in unsafe.threshold_failures[-1]

    asyncio.run(scenario())
