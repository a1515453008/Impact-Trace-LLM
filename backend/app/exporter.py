"""把审阅记录渲染成 Markdown，供评审交接与归档使用。

模块不依赖数据库、Git 或模型：输入是普通字典，输出是文本，因此可以直接做单元测试。
"""
from __future__ import annotations

from datetime import datetime, timezone

TASK_TYPE_LABELS = {
    "pull_request": "合并请求",
    "commit_compare": "版本对比",
    "ai_change": "AI 任务记录",
}
STATUS_LABELS = {"completed": "完成", "partial": "部分完成"}
VERDICT_LABELS = {"approved": "通过", "attention": "需关注", "needs_work": "需修改"}
LLM_LABELS = {
    "not_requested": "未请求",
    "generated": "已生成",
    "not_configured": "未配置模型",
    "failed": "生成失败",
}


def format_timestamp(value: int) -> str:
    """接口返回的时间是 Unix 秒，导出统一用 UTC 展示，与页面上的时区说明一致。"""
    return datetime.fromtimestamp(value, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def parse_day_bounds(start: str, end: str) -> tuple[int | None, int | None]:
    """把 ``YYYY-MM-DD`` 转成闭区间时间戳，空字符串表示该侧不限。"""
    first = last = None
    if start.strip():
        first = int(datetime.strptime(start.strip(), "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
    if end.strip():
        day = datetime.strptime(end.strip(), "%Y-%m-%d").replace(tzinfo=timezone.utc)
        last = int(day.timestamp()) + 86399
    if first is not None and last is not None and first > last:
        raise ValueError("起始日期不能晚于结束日期。")
    return first, last


def export_filename(generated_at: int) -> str:
    return f"impacttrace-reviews-{datetime.fromtimestamp(generated_at, tz=timezone.utc).strftime('%Y%m%d-%H%M')}.md"


def _flags(row: dict) -> str:
    flags = []
    if row["status"] == "partial":
        flags.append("存在解析缺口")
    if row["llm_status"] == "failed":
        flags.append("AI 解读失败")
    return "、".join(flags) or "—"


def _verdict(row: dict) -> str:
    if not row["review_count"]:
        return "未审阅"
    return f"{row['review_count']} 条 · {VERDICT_LABELS.get(row['latest_verdict'] or '', '—')}"


def render_markdown(project_name: str, rows: list[dict], *, start: str = "", end: str = "",
                    generated_at: int = 0) -> str:
    lines = [f"# {project_name} 审阅记录", ""]

    if start or end:
        lines.append(f"- 时间范围：{start or '不限'} 至 {end or '不限'}")
    else:
        lines.append("- 时间范围：全部记录")
    lines.append(f"- 记录数量：{len(rows)}")
    if generated_at:
        lines.append(f"- 导出时间：{format_timestamp(generated_at)} UTC")
    lines.append("")

    if not rows:
        lines.append("所选范围内没有审阅记录。")
        return "\n".join(lines) + "\n"

    lines += [
        "## 汇总",
        "",
        "| 编号 | 标题 | 类型 | 状态 | 文件 | 影响 | 审阅 | 创建时间 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        diagnostics = row.get("diagnostics") or {}
        lines.append(
            f"| #{row['id']} | {row['title']} | {TASK_TYPE_LABELS.get(row['task_type'], row['task_type'])} "
            f"| {STATUS_LABELS.get(row['status'], row['status'])} "
            f"| {diagnostics.get('changedFileCount', 0)} | {diagnostics.get('impactCount', 0)} "
            f"| {_verdict(row)} | {format_timestamp(row['created_at'])} |"
        )

    lines += ["", "## 明细", ""]
    for row in rows:
        diagnostics = row.get("diagnostics") or {}
        lines.append(f"### #{row['id']} {row['title']}")
        lines.append("")
        lines.append(f"- 类型：{TASK_TYPE_LABELS.get(row['task_type'], row['task_type'])}")
        lines.append(f"- 发起人：{row.get('creator', '—')}")
        lines.append(
            f"- 版本：`{(row.get('base_sha') or '')[:7]}` → `{(row.get('head_sha') or '')[:7]}`"
        )
        lines.append(f"- 创建时间：{format_timestamp(row['created_at'])} UTC")
        lines.append(
            f"- 变更规模：{diagnostics.get('changedFileCount', 0)} 个文件、"
            f"{diagnostics.get('changedFlowCount', 0)} 处流程、"
            f"{diagnostics.get('impactCount', 0)} 个影响候选、"
            f"{diagnostics.get('parseErrorFiles', 0)} 个解析缺口"
        )
        lines.append(f"- 审阅情况：{_verdict(row)}")
        lines.append(f"- AI 解读：{LLM_LABELS.get(row['llm_status'], row['llm_status'])}")
        lines.append(f"- 状态标记：{_flags(row)}")
        if row.get("headline"):
            lines.append(f"- 结论摘要：{row['headline']}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"