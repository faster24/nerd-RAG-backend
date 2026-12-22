"""Give every user a General workspace and put their records from before workspaces into it.

Safe to run more than once. Run before deploying the workspaces release:
    python scripts/migrate_workspaces.py
"""
import os
import sys

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from apps.workspaces import service as workspaces
from core.mongo import get_database


def main() -> dict:
    workspaces.ensure_indexes()
    db = get_database()
    user_ids = {u["uid"] for u in db["users"].find({}, {"uid": 1}) if u.get("uid")}
    for coll in workspaces._content_collections():
        user_ids |= {uid for uid in coll.distinct("user_id") if uid}
    for uid in sorted(user_ids):
        # get_default adopts only when it creates General; adopt again for records left by an interrupted run
        workspaces.adopt_existing(uid, workspaces.get_default(uid)["id"])
    left = sum(c.count_documents({"workspace_id": {"$exists": False}, "user_id": {"$in": list(user_ids)}})
               for c in workspaces._content_collections())
    return {"users": len(user_ids), "records_without_workspace": left}


if __name__ == "__main__":
    print(main())
