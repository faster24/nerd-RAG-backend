"""Re-split and re-embed already uploaded documents with the current chunking settings.

The original files are not stored, so each document's text is rebuilt from its existing
chunks by removing the overlap between neighbours.

Usage:
    python scripts/rechunk_documents.py --dry-run
    python scripts/rechunk_documents.py [--user UID] [--document DOC_ID]
"""
import argparse
import asyncio
import os
import sys
from datetime import datetime, timezone

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from apps.documents.service import chunk_text, document_service


def merge_chunks(chunks):
    """Join consecutive chunks, dropping the longest suffix/prefix overlap between each pair."""
    if not chunks:
        return ""
    text = chunks[0]
    for chunk in chunks[1:]:
        overlap = 0
        for size in range(min(len(text), len(chunk)), 0, -1):
            if text.endswith(chunk[:size]):
                overlap = size
                break
        text += chunk[overlap:] if overlap else "\n" + chunk
    return text


async def rechunk(doc: dict, dry_run: bool):
    old = list(document_service.collection.find({"document_id": doc["id"]}).sort("chunk_index", 1))
    if not old:
        print(f"skip {doc['id']} ({doc['filename']}): no chunks")
        return

    new_chunks = chunk_text(merge_chunks([c["text"] for c in old]))
    print(f"{doc['id']} ({doc['filename']}): {len(old)} -> {len(new_chunks)} chunks")
    if dry_run or not new_chunks:
        return

    # Insert the new chunks first so a failure never leaves the document without any
    await document_service.save_chunks(doc["id"], doc["user_id"], new_chunks, [], workspace_id=doc.get("workspace_id"))
    document_service.collection.delete_many({"_id": {"$in": [c["_id"] for c in old]}})
    document_service.db.metadata.update_one(
        {"id": doc["id"]},
        {"$set": {"chunks_count": len(new_chunks), "updated_at": datetime.now(timezone.utc).isoformat()}},
    )


async def main(args):
    query = {"status": "completed"}
    if args.user:
        query["user_id"] = args.user
    if args.document:
        query["id"] = args.document

    docs = list(document_service.db.metadata.find(query))
    print(f"{len(docs)} document(s){' (dry run)' if args.dry_run else ''}")
    for doc in docs:
        await rechunk(doc, args.dry_run)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Re-chunk and re-embed uploaded documents")
    parser.add_argument("--user", help="Only documents owned by this uid")
    parser.add_argument("--document", help="Only this document id")
    parser.add_argument("--dry-run", action="store_true", help="Show what would change without writing")
    asyncio.run(main(parser.parse_args()))
