import logging
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from langchain_core.documents import Document
from langchain_mongodb import MongoDBAtlasVectorSearch

from apps.documents.service import document_service, get_embeddings
from core.mongo import get_database
from core.settings import settings

logger = logging.getLogger(__name__)

QUOTE_LENGTH = 200


def format_question_context(search_text: str, meta: dict) -> str:
    """Render a retrieved question, including its answer and explanation, as LLM context."""
    question = meta.get("content") or {}

    lines = []
    if meta.get("subject"):
        topic = " > ".join(meta.get("topic_path") or [])
        lines.append(f"Subject: {meta['subject']}" + (f" ({topic})" if topic else ""))
    if meta.get("exam_source") or meta.get("difficulty"):
        lines.append(f"Source: {meta.get('exam_source', 'Unknown')}, Difficulty: {meta.get('difficulty', 'Unknown')}")

    lines.append(f"Question: {question.get('question_stem') or search_text}")

    options = question.get("options") or []
    for option in options:
        lines.append(f"  {option.get('id')}. {option.get('text')}")

    correct_id = question.get("correct_option_id")
    if correct_id:
        correct_text = next((o.get("text") for o in options if o.get("id") == correct_id), None)
        lines.append(f"Correct answer: {correct_id}" + (f". {correct_text}" if correct_text else ""))

    if question.get("explanation"):
        lines.append(f"Explanation: {question['explanation']}")

    return "\n".join(lines)


@dataclass
class SourceBundle:
    """Numbered sources for a prompt, plus the server-side map from label to citation."""
    prompt_text: str
    citations: Dict[str, dict] = field(default_factory=dict)

    def resolve(self, labels) -> List[dict]:
        # Only labels we issued are accepted; anything else the model invents is dropped
        if not isinstance(labels, list):
            return []
        resolved, seen = [], set()
        for label in labels:
            key = str(label).strip().strip("[]").upper()
            if key in self.citations and key not in seen:
                seen.add(key)
                resolved.append(self.citations[key])
        return resolved


MATERIAL_QUERY_CHARS = 600  # of the text searched for; the search model reads little more than this


def material(items: str, sources: str, notes: str = "", previous: str = "") -> Tuple[str, List[dict]]:
    """The context blocks for a generated set, and what the system prompt has to add when there are several.

    They are named there by position, because a heading inside a block could be faked by its text.
    """
    blocks = []
    if notes:
        blocks.append((f"The student's own notes. All {items} must be about what these notes cover", notes))
    if previous:
        blocks.append((f"An earlier version. Cover the same material with new {items}: don't repeat or reword these", previous))
    blocks.append(("The numbered sources", sources))
    order = "\n".join(f"{i}. {name}." for i, (name, _) in enumerate(blocks, 1))
    note = f"\n\nThere are {len(blocks)} context blocks, in this order:\n{order}" if len(blocks) > 1 else ""
    return note, [{"role": "context", "content": text} for _, text in blocks]


class RetrievalService:
    def __init__(self):
        self.questions_store = MongoDBAtlasVectorSearch(
            collection=get_database()["questions"],
            embedding=get_embeddings(),
            index_name=settings.mongodb_vector_index_name,
            relevance_score_fn="cosine",
            text_key="search_text",
            embedding_key="embedding",
        )

    async def search_questions(self, query: str, k: int = 5) -> List[Tuple[Document, float]]:
        """Search the shared exam question bank, dropping weak matches."""
        hits = self.questions_store.similarity_search_with_score(query, k=k)
        return [(doc, score) for doc, score in hits if score >= settings.retrieval_min_score]

    async def search_user_chunks(self, user_id: str, query: str, k: int = 6, *, workspace_id: str) -> List[Tuple[Document, float]]:
        """Search only this user's chunks in one workspace, dropping weak matches."""
        hits = document_service.vector_store.similarity_search_with_score(
            query, k=k, pre_filter={"$and": [{"user_id": {"$eq": user_id}}, {"workspace_id": {"$eq": workspace_id}}]}
        )
        return [(doc, score) for doc, score in hits if score >= settings.retrieval_min_score]

    async def gather_sources(
        self,
        user_id: str,
        query: str,
        chunk_k: int = 6,
        question_k: int = 4,
        *,
        workspace_id: str,
    ) -> SourceBundle:
        """Retrieve the user's document chunks and question bank entries as numbered sources."""
        try:
            chunks = await self.search_user_chunks(user_id, query, k=chunk_k, workspace_id=workspace_id)
        except Exception as e:
            # Missing or outdated index should degrade to question bank only, not fail the request
            logger.warning(f"Document chunk search failed: {e}")
            chunks = []

        try:
            questions = await self.search_questions(query, k=question_k) if question_k else []
        except Exception as e:
            logger.warning(f"Question bank search failed: {e}")
            questions = []

        blocks, citations = [], {}

        filenames = document_service.get_filenames({doc.metadata.get("document_id") for doc, _ in chunks})
        for doc, _score in chunks:
            label = f"S{len(citations) + 1}"
            text = doc.page_content.strip()
            filename = filenames.get(doc.metadata.get("document_id"), "uploaded notes")
            blocks.append(f"[{label}] From the student's notes ({filename}):\n{text}")
            citations[label] = {
                "chunk_id": str(doc.id or doc.metadata.get("_id")),
                "doc_id": doc.metadata.get("document_id"),
                "quote": text[:QUOTE_LENGTH],
                "filename": filename,
                "page": doc.metadata.get("page"),
                "chunk_index": doc.metadata.get("chunk_index"),
            }

        for doc, _score in questions:
            label = f"S{len(citations) + 1}"
            blocks.append(f"[{label}] From the exam question bank:\n{format_question_context(doc.page_content, doc.metadata)}")
            citations[label] = {
                "chunk_id": f"question:{doc.id or doc.metadata.get('_id')}",
                "doc_id": None,
                "quote": doc.page_content.strip()[:QUOTE_LENGTH],
            }

        prompt_text = "\n\n".join(blocks) if blocks else "No sources found."
        return SourceBundle(prompt_text=prompt_text, citations=citations)


retrieval_service = RetrievalService()
