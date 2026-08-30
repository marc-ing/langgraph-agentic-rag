import argparse
import asyncio
import json
from pathlib import Path

from pydantic import TypeAdapter

from app.core.config import Settings
from app.core.database import Database
from app.modules.evaluation.service import EvaluationCase, RagEvaluator
from app.modules.provider_config.runtime import ProviderRuntime
from app.modules.retrieval.qdrant import build_vector_store


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a permission-aware RAG eval set")
    parser.add_argument("--knowledge-base-id", required=True)
    parser.add_argument("--user-id", required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    return parser.parse_args()


async def _run(arguments: argparse.Namespace) -> None:
    settings = Settings()
    database = Database(settings)
    vector_store = build_vector_store(settings)
    if vector_store is None:
        await database.dispose()
        raise RuntimeError("Qdrant must be enabled")
    runtime = ProviderRuntime(
        database=database,
        settings=settings,
        vector_store=vector_store,
    )
    agent = await runtime.agent_service()
    providers = await runtime.providers()
    if agent is None or providers.llm is None:
        await database.dispose()
        raise RuntimeError("Embedding and LLM providers must be enabled")
    try:
        raw_cases = json.loads(arguments.cases.read_text(encoding="utf-8"))
        cases = tuple(TypeAdapter(list[EvaluationCase]).validate_python(raw_cases))
        report = await RagEvaluator(agent).run(
            knowledge_base_id=arguments.knowledge_base_id,
            user_id=arguments.user_id,
            cases=cases,
        )
        encoded = report.model_dump_json(indent=2)
        if arguments.output:
            arguments.output.write_text(encoded + "\n", encoding="utf-8")
        else:
            print(encoded)
    finally:
        await database.dispose()


def main() -> None:
    asyncio.run(_run(_arguments()))


if __name__ == "__main__":
    main()
