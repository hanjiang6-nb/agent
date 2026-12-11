"""Render user-facing answer text from the same verified sources kept in the audit."""

import re


def source_label(key, source):
    kind = key.partition(":")[0]
    if source.get("label"):
        return str(source["label"])
    if kind == "table":
        name = (source.get("fields") or {}).get("任务名称")
        return f"任务表《{name}》" if name else "项目任务表"
    if kind == "task":
        return (
            f"口头任务《{source['title']}》" if source.get("title") else "群内任务记录"
        )
    if kind == "duty":
        return (
            f"职责记录（{source['work_type']}）"
            if source.get("work_type")
            else "项目职责记录"
        )
    return {
        "message": "项目群原话",
        "assistant": "助理的群内回复",
        "attention": "提醒依据",
        "channel": "问答渠道记录",
    }.get(kind, "项目来源")


def present_answer(answer, sources):
    if not answer:
        return answer
    labels = {
        key: source_label(key, sources[key])
        for key in answer.get("source_ids", [])
        if key in sources
    }
    if not labels:
        return dict(answer)
    # Only complete, verified IDs qualify. Never turn the prefix of a different ID
    # into a citation, nor alter IDs inside the separate machine-readable fields.
    pattern = re.compile(
        r"(?<![A-Za-z0-9_-])(?:"
        + "|".join(re.escape(key) for key in sorted(labels, key=len, reverse=True))
        + r")(?![A-Za-z0-9_:-])"
    )
    result = dict(answer)
    for field in ("answer", "follow_up"):
        if result.get(field):
            result[field] = pattern.sub(lambda match: labels[match[0]], result[field])
    return result


def reply_text(answer):
    return "\n".join(
        value for value in (answer["answer"], answer.get("follow_up")) if value
    )
