"""Page AI: replies about a page, and suggested new text the student accepts or dismisses. It never edits a page."""
import re
from typing import List, Optional, Tuple

from fastapi import status

from apps.chat.llm import LLMError, llm_client, preferences
from apps.notebook import favorites, threads
from apps.notebook.service import NotebookError, _storable
from apps.retrieval.service import SourceBundle, retrieval_service
from apps.usage import service as usage
from apps.workspaces import service as workspaces
from core.settings import settings

TASK = "notebook"
MAX_FAVORITES = 5
FAVORITE_CHARS = 4000
QUERY_CHARS = 600  # of the text it's about; the search model reads little more than this

SYSTEM_PROMPT = """You are a study assistant working inside a student's own notes.

- Write plainly and neutrally. No persona, greeting, praise or closing offer.
- Be accurate. Never invent facts; if you are unsure, say so.
- Suit a secondary-school exam student, unless their preferences ask for another level.
- Use Markdown, and LaTeX in $...$ or $$...$$ for formulas. No images and no HTML."""

SUGGESTION_RULES = """You are changing text on the student's page.

- Return ONLY the new text as Markdown: no introduction, explanation, quotation marks or code fence around it.
- Keep the student's language and tone, unless they ask you to change them.
- Keep the same kind of block (a list stays a list, a heading stays a heading), and keep formulas, links and code intact.
- Don't add facts that aren't in the text, unless the student asks for them."""

REPLY_RULES = """You are answering beside the student's page, not changing it.

- Answer in the language the student writes in.
- When you use one of the numbered sources, put its label right after the statement, like [S1]. Use only labels you were given.
- If the sources are missing or unrelated, answer from general knowledge, without labels."""

DIAGRAM_RULE = """Draw the student's text as one Mermaid diagram. Return only a ```mermaid code block, with nothing before or after it.
- Use the kind that suits the text: flowchart, mindmap, sequenceDiagram or timeline.
- Keep it to about 15 boxes, with short labels in the language of the text. Put flowchart labels in double quotes, like A["Label"].
- Write formulas in labels as plain characters (H₂O, x²), not LaTeX. No links, images, colours, styling or settings."""

# Action -> (what the student is recorded as asking, extra rule for the AI)
SUGGESTIONS = {
    "rewrite": ("Rewrite this so it's clearer.", "Make it clearer and better organised, at about the same length."),
    "shorten": ("Make this shorter.", "Make it clearly shorter and keep every key point."),
    "translate": ("Translate this into {language}.", "Translate all of it and add nothing."),
    "fix": ("Fix this diagram so it can be drawn.", "The text is a Mermaid diagram that can't be drawn; the nearby text, if any, is the "
            "error. Return the whole diagram as a ```mermaid code block, with only the mistakes corrected."),
}
REPLIES = {
    "explain": ("Explain this.", "Explain the idea and the reasoning behind it in one or two short paragraphs, "
                "under 120 words in all. No headings, summary or extra background."),
    "example": ("Give an example of this.", "Give one or two concrete worked examples."),
    "quiz": ("Quiz me on this.", "Quiz the student. First ask three short questions, numbered, without the answers. Each "
             "asks one thing only, in one sentence, with no second part. When the student answers, mark each "
             "one, explain any mistake briefly, and offer no new questions unless asked."),
    "diagram": ("Make a diagram of this.", DIAGRAM_RULE),
    "ask": (None, "Answer the student's question about the text."),
    "write": (None, "Write what the student asks for, ready to go into their notes: only that text, with no introduction."),
}
ACTIONS = (*SUGGESTIONS, *REPLIES)

_LABELS = re.compile(r"\s?\[\s*(S\d+(?:\s*[,;]\s*S\d+)*)\s*\]", re.IGNORECASE)
_NUMBERS = re.compile(r"\s?\[\d+(?:, \d+)*\]")
_FENCE = re.compile(r"```(?:markdown|md)?[ \t]*\n(.*)\n```", re.DOTALL | re.IGNORECASE)


def _bad(message: str) -> NotebookError:
    return NotebookError(message, status.HTTP_400_BAD_REQUEST)


def number_citations(text: str, bundle: SourceBundle) -> Tuple[str, List[dict]]:
    """Turn [S3] labels into [1], [2]... in order of use, and drop any label we never gave out."""
    used: List[str] = []

    def swap(match):
        known = [k for k in re.split(r"\s*[,;]\s*", match[1].upper()) if k in bundle.citations]
        used.extend(k for k in dict.fromkeys(known) if k not in used)
        return f" [{', '.join(str(used.index(k) + 1) for k in dict.fromkeys(known))}]" if known else ""

    return _LABELS.sub(swap, text).strip(), [bundle.citations[k] for k in used]


async def _sources(user_id: str, workspace_id: str, query: str, picked: List[dict]) -> SourceBundle:
    bundle = await retrieval_service.gather_sources(user_id, query, question_k=0, workspace_id=workspace_id)
    blocks, citations = [bundle.prompt_text] if bundle.citations else [], dict(bundle.citations)
    for favorite in picked:
        label = f"S{len(citations) + 1}"
        text = favorite["text"][:FAVORITE_CHARS]
        if favorite["kind"] == "passage":
            origin = favorite["sources"][0]
            citations[label] = {**{k: origin.get(k) for k in ("doc_id", "filename", "page", "chunk_index")}, "quote": text[:200]}
        else:
            citations[label] = {"doc_id": None, "label": f"Saved answer: {(favorite.get('question') or 'chat')[:100]}", "quote": text[:200]}
        blocks.append(f"[{label}] Saved by the student:\n{text}")
    return SourceBundle(prompt_text="\n\n".join(blocks) or "No sources found.", citations=citations)


def build_messages(rules: str, blocks: List[Tuple[str, str]], history: List[dict], request: str, instructions: str) -> List[dict]:
    # The blocks are named here by position, because a heading inside a block could be faked by its text
    order = "\n".join(f"{i}. {name}" for i, (name, _) in enumerate(blocks, 1))
    system = f"{SYSTEM_PROMPT}\n\n{rules}" + (f"\n\nThe context blocks are, in this order:\n{order}" if blocks else "")
    turns = []
    for m in history[-settings.chat_history_limit:]:
        # Old numbers mean nothing next to this call's labels
        content = _NUMBERS.sub("", m["content"]) if m["sources"] else m["content"]
        turns.append({"role": m["role"], "content": content})
    return [{"role": "system", "content": system}, *preferences(instructions),
            *({"role": "context", "content": text} for _, text in blocks), *turns, {"role": "user", "content": request}]


async def _answer(user_id: str, workspace_id: str, *, suggest: bool, rule: str, request: str, text: str, focus: str = "",
                  nearby: str = "", history: List[dict] = (), favorite_ids: List[str] = (),
                  block_ids: List[str] = (), search: bool = True) -> Tuple[List[dict], Optional[str]]:
    """Ask the AI. Returns the two turns to store and the usage record to count once they are."""
    picked = [favorites.get(user_id, f) for f in dict.fromkeys(favorite_ids)]
    blocks = [("The text from the student's page" + (", all of which you return with your changes" if suggest else ""), text)] if text else []
    if focus:
        blocks.append(("The part of that text the student selected. " +
                       ("Change only this part and return everything else exactly as it is" if suggest else "The request is about this part"), focus))
    if nearby:
        blocks.append(("Text around it on the page, only to help you understand it", nearby))
    bundle = SourceBundle(prompt_text="")
    if search and not suggest:
        # "Explain this" finds nothing by itself, so search for the text too
        bundle = await _sources(user_id, workspace_id, f"{request}\n{(focus or text)[:QUERY_CHARS]}".strip(), picked)
        blocks.append(("Numbered sources", bundle.prompt_text))
    rules = f"{SUGGESTION_RULES if suggest else REPLY_RULES}\n- {rule}"
    # New writing takes longer than a chat reply
    reply = await llm_client.complete(
        build_messages(rules, blocks, list(history), request, workspaces.instructions_for(user_id, workspace_id)),
        user_id=user_id, task=TASK, timeout=settings.llm_generation_timeout_seconds)
    content = _storable(reply.content).strip()
    fenced = _FENCE.fullmatch(content)
    if suggest and fenced and not text.lstrip().startswith("```"):
        content = fenced[1].strip()
    content, sources = (content, []) if suggest or not search else number_citations(content, bundle)
    if not content:
        raise LLMError("The AI returned an empty answer. Please try again.", status.HTTP_502_BAD_GATEWAY)
    suggestion = {"block_ids": list(block_ids), "original": text, "status": "open"} if suggest else None
    return [threads.message("user", request), threads.message("assistant", content, sources, suggestion)], reply.usage_id


async def start(user_id: str, page_id: str, action: str, *, selected: str = "", focus: str = "", nearby: str = "",
                block_ids: List[str] = (), message: str = "", language: str = "", favorite_ids: List[str] = ()) -> dict:
    page = threads.open_page(user_id, page_id)
    selected, focus, nearby, message, language = (_storable(s).strip() for s in (selected, focus, nearby, message, language))
    suggest = action in SUGGESTIONS
    request, rule = (SUGGESTIONS if suggest else REPLIES)[action]
    if action != "write" and not (selected and block_ids):
        raise _bad("Choose some text on the page first.")
    if request is None and not message:
        raise _bad("Write what you'd like to ask.")
    if action == "translate" and not language:
        raise _bad("Choose a language to translate into.")
    threads.check_room(user_id, page_id)
    messages, usage_id = await _answer(
        user_id, page["workspace_id"], suggest=suggest, rule=rule, request=request.format(language=language) if request else message,
        text=selected, focus=focus, nearby=nearby, favorite_ids=favorite_ids, block_ids=block_ids, search=action != "diagram")
    # An accepted suggestion keeps the first block's id; a reply is inserted below the last one
    block_id = block_ids[0 if suggest else -1] if block_ids else None
    thread = threads.create(user_id, page_id, action, selected or message, block_id, messages)
    usage.mark_counted(usage_id)
    return thread


async def follow_up(user_id: str, thread_id: str, *, message: str = "", suggest: bool = False, selected: str = "",
                    block_ids: List[str] = (), favorite_ids: List[str] = ()) -> dict:
    """The next turn. With `suggest`, the reply is new text for the block as it is now (`selected`)."""
    thread = threads.owned(user_id, thread_id)
    threads.open_page(user_id, thread["page_id"])
    message, selected = _storable(message).strip(), _storable(selected).strip()
    if suggest and not (selected and block_ids):
        raise _bad("The text this was about is no longer on the page.")
    if not message and not suggest:
        raise _bad("Write what you'd like to ask.")
    threads.check_room(user_id, thread["page_id"], thread)
    action = thread["action"]
    if suggest:
        rule = SUGGESTIONS[action][1] if action in SUGGESTIONS and not message else "Change it the way the student asks."
        # "Suggest again" repeats the first request, which also names the language for a translation
        request = message or (thread["messages"][0]["content"] if action in SUGGESTIONS else "Change the text the way we discussed.")
    else:
        rule = REPLIES[action][1] if action in ("quiz", "diagram") else "Answer the student's latest message."
        request = message
    messages, usage_id = await _answer(
        user_id, thread["workspace_id"], suggest=suggest, rule=rule, request=request,
        text=selected if suggest else ("" if action == "write" else thread["text"]),
        history=thread["messages"], favorite_ids=favorite_ids, block_ids=block_ids,
        # A diagram draws only the text it's given. Its boxes can also look like source labels: A[S1]
        search=action != "diagram")
    updated = threads.append(user_id, thread_id, messages, text=selected if suggest else None)
    usage.mark_counted(usage_id)
    return updated
