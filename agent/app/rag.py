"""RAG agents: indexing (index_invoice) and question answering (retrieve -> augment -> generate -> reflect).

Structured questions are answered straight from PostgreSQL; only open-ended ones go through Qdrant."""

import asyncio
import json
import logging
import math
import re
import uuid
from functools import lru_cache
from typing import TypedDict

import litellm
from langgraph.graph import END, START, StateGraph
from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    MatchValue,
    PointStruct,
    VectorParams,
)
from ragas.embeddings.base import embedding_factory
from ragas.llms.base import InstructorBaseRagasLLM
from ragas.metrics.collections import (
    AnswerRelevancy,
    ContextRelevance,
    ResponseGroundedness,
)

from . import db
from .llm import ask_llm, embed_texts, load_prompt
from .rag_sql import answer_with_sql
from .reporter import report_as_text
from .settings import settings

log = logging.getLogger("agent.rag")

COLLECTION = "invoices"

qdrant = QdrantClient(url=settings.qdrant_url)


def invoice_filter(invoice_id: str) -> Filter:

    return Filter(
        must=[FieldCondition(key="invoice_id", match=MatchValue(value=invoice_id))]
    )


# ---- Indexing agent -------------------------------------------------------------------------------------


def chunk_text(text: str, size: int = 800, overlap: int = 100) -> list[str]:

    return (
        [text[start : start + size] for start in range(0, len(text), size - overlap)]
        if text.strip()
        else []
    )


def index_invoice(invoice_id: str) -> None:
    """Chunk the invoice text and its report, embed them and (re)write the invoice's points in Qdrant."""

    invoice, _ = db.get_effective_invoice(invoice_id)

    sources = [("invoice", invoice["translated_text"] or "")]

    if invoice["report_json"]:
        sources.append(("report", report_as_text(invoice["report_json"])))

    chunks = [
        (kind, number, chunk)
        for kind, text in sources
        for number, chunk in enumerate(chunk_text(text))
    ]

    if not chunks:
        return

    vectors = embed_texts([chunk for _, _, chunk in chunks])

    if not qdrant.collection_exists(COLLECTION):
        qdrant.create_collection(
            COLLECTION,
            vectors_config=VectorParams(size=len(vectors[0]), distance=Distance.COSINE),
        )

    qdrant.delete(
        COLLECTION, points_selector=invoice_filter(invoice_id)
    )  # replace what was indexed before

    qdrant.upsert(
        COLLECTION,
        points=[
            PointStruct(
                id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{invoice_id}:{kind}:{number}")),
                vector=vector,
                payload={
                    "invoice_id": invoice_id,
                    "chunk_text": chunk,
                    "source_type": kind,
                    "vendor": invoice["vendor_name"],
                    "language": invoice["source_language"],
                    "invoice_number": invoice["invoice_number"],
                },
            )
            for (kind, number, chunk), vector in zip(chunks, vectors)
        ],
    )

    log.info("indexed %s: %d chunks", invoice_id, len(chunks))


# ---- Question answering ---------------------------------------------------------------------------------


class RagState(TypedDict, total=False):
    question: str

    invoice_id: str | None

    chunks: list[dict]

    context: str

    answer: str

    scores: dict

    evaluation_status: str


def retrieve(state: RagState) -> dict:
    """Retrieval agent: vector search, optionally restricted to one invoice."""

    if not qdrant.collection_exists(COLLECTION):
        return {"chunks": []}

    hits = qdrant.query_points(
        COLLECTION,
        query=embed_texts([state["question"]])[0],
        limit=20,
        with_payload=True,
        query_filter=invoice_filter(state["invoice_id"])
        if state.get("invoice_id")
        else None,
    ).points

    return {"chunks": [{"score": hit.score, **hit.payload} for hit in hits]}


def augment(state: RagState) -> dict:
    """Augmentation agent: rerank (vector score plus a bonus for question words in the chunk), drop duplicates,
    keep the best five and assemble the context."""

    words = {w for w in re.findall(r"\w+", state["question"].lower()) if len(w) > 3}

    def rank(chunk: dict) -> float:

        text = chunk["chunk_text"].lower()

        return chunk["score"] + 0.1 * (
            sum(w in text for w in words) / len(words) if words else 0
        )

    best, seen = [], set()

    for chunk in sorted(state["chunks"], key=rank, reverse=True):
        if chunk["chunk_text"] not in seen:
            seen.add(chunk["chunk_text"])
            best.append(chunk)

    best = best[:5]

    context = "\n\n".join(
        f"[{c['source_type']} - invoice {c['invoice_number']}]\n{c['chunk_text']}"
        for c in best
    )

    return {"chunks": best, "context": context}


def generate(state: RagState) -> dict:
    """Generation agent."""

    if not state.get("context"):
        return {"answer": "I could not find this in the processed invoices."}

    prompt = load_prompt("rag_answer")

    user = (
        prompt["user"]
        .replace("{context}", state["context"])
        .replace("{question}", state["question"])
    )

    return {"answer": ask_llm(settings.model_generation, prompt["system"], user)}


@lru_cache(maxsize=1)
def _ragas_metrics():
    """Build RAGAS metrics once, reusing this application's LiteLLM/Bedrock models."""

    evaluator_llm = BedrockRagasEvaluator()
    evaluator_embeddings = embedding_factory(
        "litellm",
        model=settings.model_embedding,
        aws_region_name=settings.aws_region,
    )

    return {
        "answer_relevance": AnswerRelevancy(
            llm=evaluator_llm, embeddings=evaluator_embeddings
        ),
        "groundedness": ResponseGroundedness(llm=evaluator_llm),
        "context_relevance": ContextRelevance(llm=evaluator_llm),
    }


async def _evaluate_with_ragas(
    question: str, answer: str, retrieved_contexts: list[str]
) -> dict[str, float]:
    """Run the three RAG Triad metrics against the actual retrieval result."""
    metrics = _ragas_metrics()
    # Run sequentially: Bedrock has provider/account-specific rate limits and each
    # metric can make multiple judge calls.
    relevance = await metrics["answer_relevance"].ascore(
        user_input=question, response=answer
    )
    groundedness = await metrics["groundedness"].ascore(
        response=answer, retrieved_contexts=retrieved_contexts
    )
    context_relevance = await metrics["context_relevance"].ascore(
        user_input=question, retrieved_contexts=retrieved_contexts
    )

    values = {
        "answer_relevance": float(relevance.value),
        "groundedness": float(groundedness.value),
        "context_relevance": float(context_relevance.value),
    }
    if not all(
        math.isfinite(value) and 0.0 <= value <= 1.0 for value in values.values()
    ):
        raise ValueError("RAGAS returned a score outside the expected [0, 1] range")
    return values


def reflect(state: RagState) -> dict:
    """Reflection node: evaluate the generated answer with RAGAS RAG Triad metrics.

    Evaluation is observational only. If RAGAS or its provider is unavailable, the
    answer remains usable and the response explicitly reports evaluation unavailability.
    """
    retrieved_contexts = [
        chunk["chunk_text"]
        for chunk in state.get("chunks", [])
        if chunk.get("chunk_text")
    ]
    if not state.get("context") or not retrieved_contexts or not state.get("answer"):
        return {"scores": {}, "evaluation_status": "unavailable"}

    try:
        scores = asyncio.run(
            asyncio.wait_for(
                _evaluate_with_ragas(
                    state["question"], state["answer"], retrieved_contexts
                ),
                timeout=120,
            )
        )
        return {"scores": scores, "evaluation_status": "evaluated"}
    except Exception:
        log.exception("RAGAS reflection failed; returning answer without scores")
        return {"scores": {}, "evaluation_status": "unavailable"}


def build_rag_graph():

    graph = StateGraph(RagState)

    steps = [
        ("retrieve", retrieve),
        ("augment", augment),
        ("generate", generate),
        ("reflect", reflect),
    ]

    for name, function in steps:
        graph.add_node(name, function)

    graph.add_edge(START, "retrieve")

    for (current, _), (following, _) in zip(steps, steps[1:]):
        graph.add_edge(current, following)

    graph.add_edge("reflect", END)

    return graph.compile()


rag_graph = build_rag_graph()


def answer_question(question: str, invoice_id: str | None = None) -> dict:

    structured = answer_with_sql(question, invoice_id)

    if structured is not None:
        return {"route": "sql", "answer": structured}

    result = rag_graph.invoke({"question": question, "invoice_id": invoice_id})

    sources = sorted(
        {
            (c["invoice_number"] or "?", c["source_type"])
            for c in result.get("chunks", [])
        }
    )

    return {
        "route": "rag",
        "answer": result["answer"],
        "scores": result.get("scores", {}),
        "evaluation_status": result.get("evaluation_status", "unavailable"),
        "sources": [
            {"invoice_number": number, "source_type": kind} for number, kind in sources
        ],
    }


class BedrockRagasEvaluator(InstructorBaseRagasLLM):
    """Plain-JSON RAGAS evaluator compatible with LiteLLM/Bedrock structured calls."""

    def generate(self, prompt: str, response_model):
        return asyncio.run(self.agenerate(prompt, response_model))

    async def agenerate(self, prompt: str, response_model):
        fields = []
        for name, field in response_model.model_fields.items():
            annotation = str(field.annotation).replace("<class '", "").replace("'>", "")
            fields.append(
                f'- "{name}" ({annotation}): {field.description or "required value"}'
            )
        schema = json.dumps(response_model.model_json_schema(), ensure_ascii=False)
        response = await litellm.acompletion(
            model=settings.model_reasoning,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Return only one valid JSON object containing concrete values for the required fields. "
                        "Do not return a JSON Schema, an object named 'properties', or explanatory text."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"{prompt}\n\nRequired result fields:\n"
                        f"{chr(10).join(fields)}\n\n"
                        f"JSON Schema for validation (for reference only):\n{schema}"
                    ),
                },
            ],
            max_tokens=1024,
            temperature=0,
            aws_region_name=settings.aws_region,
            num_retries=2,
            timeout=120,
        )
        text = response.choices[0].message.content or ""
        decoder = json.JSONDecoder()
        index = 0
        while index < len(text):
            brace = text.find("{", index)
            if brace == -1:
                break
            try:
                candidate, end = decoder.raw_decode(text, brace)
            except json.JSONDecodeError:
                index = brace + 1
                continue
            try:
                return response_model.model_validate(candidate)
            except Exception:
                index = end
        raise ValueError("RAGAS evaluator did not return a valid JSON result")
