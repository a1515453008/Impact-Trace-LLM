import json
from datetime import datetime, timezone

import pytest

from app import exporter
from app.models import AnalysisTask
from conftest import create_project, login

RESULT = {
    "plainSummary": {"headline": "本次改动涉及 2 个文件。"},
    "diagnostics": {"changedFileCount": 2, "changedFlowCount": 1, "impactCount": 3, "parseErrorFiles": 0},
}


def utc(y, m, d, hour=0) -> int:
    return int(datetime(y, m, d, hour, tzinfo=timezone.utc).timestamp())


def add_task(app, project_id, *, title, created_at, user_id, task_type="pull_request",
             status="completed", llm_status="not_requested", result=None):
    with app.state.sessions() as db:
        task = AnalysisTask(
            project_id=project_id, created_by=user_id, task_type=task_type, title=title,
            user_prompt="", raw_log="", base_ref="main", head_ref="feature",
            base_sha="a" * 40, head_sha="b" * 40,
            status=status, llm_status=llm_status,
            result_json=json.dumps(result or RESULT, ensure_ascii=False),
            created_at=created_at,
        )
        db.add(task)
        db.commit()
        db.refresh(task)
        return task.id


def test_parse_day_bounds_accepts_empty_sides():
    assert exporter.parse_day_bounds("", "") == (None, None)


def test_parse_day_bounds_rejects_reversed_range():
    with pytest.raises(ValueError):
        exporter.parse_day_bounds("2026-11-30", "2026-11-01")


def test_parse_day_bounds_covers_whole_day():
    first, last = exporter.parse_day_bounds("2026-11-30", "2026-11-30")
    assert first == utc(2026, 11, 30)
    assert last - first == 86399


def test_export_returns_markdown_document(client, app, repository):
    project = create_project(client, repository)
    add_task(app, project["id"], title="导出审阅记录", created_at=utc(2026, 11, 30, 8),
             user_id=project["owner_id"])

    response = client.get(f"/api/projects/{project['id']}/analyses/export")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")
    body = response.text
    assert body.startswith("# Demo 审阅记录")
    assert "#1 导出审阅记录" in body
    assert "2 个文件" in body
    assert "attachment" in response.headers["content-disposition"]


def test_export_filters_by_day_range(client, app, repository):
    project = create_project(client, repository)
    add_task(app, project["id"], title="十一月一日记录", created_at=utc(2026, 11, 1, 10),
             user_id=project["owner_id"])
    add_task(app, project["id"], title="十一月三十日记录", created_at=utc(2026, 11, 30, 10),
             user_id=project["owner_id"])

    response = client.get(
        f"/api/projects/{project['id']}/analyses/export",
        params={"start": "2026-11-30", "end": "2026-11-30"},
    )

    assert response.status_code == 200
    assert "十一月三十日记录" in response.text
    assert "十一月一日记录" not in response.text
    assert "记录数量：1" in response.text


def test_export_on_empty_range_says_so(client, repository):
    project = create_project(client, repository)

    response = client.get(
        f"/api/projects/{project['id']}/analyses/export",
        params={"start": "2026-01-01", "end": "2026-01-02"},
    )

    assert response.status_code == 200
    assert "所选范围内没有审阅记录。" in response.text


def test_export_rejects_bad_date(client, repository):
    project = create_project(client, repository)

    response = client.get(f"/api/projects/{project['id']}/analyses/export", params={"start": "2026/11/30"})

    assert response.status_code == 422


def test_export_rejects_reversed_range(client, repository):
    project = create_project(client, repository)

    response = client.get(
        f"/api/projects/{project['id']}/analyses/export",
        params={"start": "2026-11-30", "end": "2026-11-01"},
    )

    assert response.status_code == 422
    assert "起始日期不能晚于结束日期" in response.json()["detail"]


def test_export_hidden_from_unrelated_account(client, app, repository):
    project = create_project(client, repository)
    add_task(app, project["id"], title="导出审阅记录", created_at=utc(2026, 11, 30, 8),
             user_id=project["owner_id"])
    client.post("/api/auth/logout")
    login(client, "other")

    response = client.get(f"/api/projects/{project['id']}/analyses/export")

    assert response.status_code == 404


def test_analysis_list_still_reports_review_counts(client, app, repository):
    """导出功能重构了审阅统计的取法，这里守住原有列表接口的行为。"""
    project = create_project(client, repository)
    # 由审核者发起、开发者审阅：多人仓库中不能审自己提交的合并请求。
    author = client.get("/api/reviewers").json()[0]["id"]
    task_id = add_task(app, project["id"], title="待审阅记录", created_at=utc(2026, 11, 30, 8),
                       user_id=author)
    reviewed = client.post(f"/api/projects/{project['id']}/analyses/{task_id}/reviews",
                           json={"verdict": "attention", "comment": "已核对影响范围。"})
    assert reviewed.status_code == 201

    body = client.get(f"/api/projects/{project['id']}/analyses").json()

    assert body[0]["review_count"] == 1
    assert body[0]["latest_verdict"] == "attention"