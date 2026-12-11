"""Make the management workbench's current attention list an attributable question source."""

from app.repositories.analysis_reviews import digest
from app.services.project_attention import attention_order, current_items


INDEX_SOURCE = "workbench:attention-list"
ITEM_PREFIX = "workbench:attention-item:"
DISPLAY_LIMIT = 12


def include_workbench_overview(session, row, context):
    # Only the authenticated management workbench calls this projection. The group
    # and a member's private conversation have different disclosure rules.
    items = sorted(current_items(session, row.scope, row.chat_id), key=attention_order)
    shown = items[:DISPLAY_LIMIT]
    sources = context["sources"]
    keys = []
    for item in shown:
        key = ITEM_PREFIX + digest([row.scope, row.chat_id, item["attention_id"]])[:24]
        keys.append(key)
        questions = " ".join(item["questions"])
        detail = f"{item['title']}。调查记录：{item['summary']}"
        if questions:
            detail += f" 待核实：{questions}"
        sources[key] = {
            "source": "workbench_item",
            "label": f"《{item['title']}》第 {item['evidence_version']} 版",
            "text": detail,
            "version": item["evidence_version"],
            "evidence": [
                {"label": ref["label"], "quote": ref["quote"]}
                for ref in item["evidence"][:3]
            ],
        }
    total = len(items)
    names = "、".join(item["title"] for item in shown)
    covered = f"，其中本轮可见 {len(shown)} 项：{names}" if shown else ""
    sources[INDEX_SOURCE] = {
        "source": "workbench_index",
        "label": "本项目工作台待关注清单",
        "text": f"当前工作台列出 {total} 项待关注工作{covered}。",
        "item_sources": keys,
    }
    context["attention_overview"] = {
        "index_source": INDEX_SOURCE,
        "item_sources": keys,
        "total": total,
        "shown": len(shown),
    }


def overview_current(frozen, current, answer):
    if "attention_overview" not in frozen:
        return True
    # Even if table and chat hashes are unchanged, reviewing an investigation
    # can remove it from the workbench. Recheck the exact sources the answer used.
    cited = (answer or {}).get("source_ids") or []
    keys = [k for k in cited if k == INDEX_SOURCE or k.startswith(ITEM_PREFIX)]
    if not cited:
        keys = [INDEX_SOURCE, *frozen["attention_overview"]["item_sources"]]
    return all(frozen["sources"][k] == current["sources"].get(k) for k in keys)
