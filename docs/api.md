# 接口文档

本文档面向需要调用 ImpactTrace 后端接口的开发者，覆盖鉴权约定、权限模型、核心资源与错误码。全部端点由 FastAPI 声明，完整 schema 可在服务启动后访问 `/docs`（Swagger UI）或 `/openapi.json` 查看。

**核对基准**：`backend/app/main.py`（2026-11-30，`ab9b07e`）。文中每条业务规则均可在源码中找到对应实现，路径与行为不符时以源码为准。

## 1. 通用约定

### 1.1 地址

前后端同源部署：浏览器访问的 `http://<host>:8765/` 即前端，接口统一位于 `/api/` 前缀下。开发模式下 Vite 将 `/api` 代理到 8765 端口。

### 1.2 认证与会话

- 登录成功后由服务端下发 Cookie：`impact_session`，`HttpOnly`、`SameSite=Strict`；`IMPACT_MODE=server` 且公开地址为 HTTPS 时额外带 `Secure`。
- 数据库只保存 `sha256(token)`，不保存明文 token；会话有效期 8 小时（`Settings.session_seconds`），过期后由服务端惰性删除。
- 除 `/api/health`、`POST /api/auth/login` 外，所有端点都要求有效会话，否则返回 `401`。
- 登录接口本身不接受已存在的演示密码（`12345678`）在 server 模式下使用。

### 1.3 写请求校验（CSRF）

所有 `POST` / `PUT` / `PATCH` / `DELETE` 请求必须满足两项：

1. 请求头 `X-Requested-With: ImpactTrace`；
2. 若请求带 `Origin`，必须与本站公开地址一致。

缺任一条件返回 `403`（`请求缺少同源操作标识。` / `不允许跨站修改数据。`）。这是纯前端调用时最容易遗漏的一条，curl 调试必须手动加上。

### 1.4 错误响应

所有业务错误统一为：

```json
{ "detail": "请填写变更说明或任务标题。" }
```

`detail` 为可直接展示给用户的中文提示，前端原样呈现，不需要前端再维护一张错误码文案表。

### 1.5 时间与版本

- 所有 `created_at` / `expires_at` 字段均为 **Unix 秒**（`int(time.time())`，UTC），不是 ISO 字符串，也不带时区。
- 版本引用（`revision`、`base_ref`、`head_ref`）接受分支名、标签名、短 SHA、完整 SHA，以及特殊值 `WORKTREE`（工作区当前状态，不落盘缓存）。
- 分析任务会把解析结果解析为完整 SHA 存库（`base_sha` / `head_sha`），分支移动不会改变历史结果。

### 1.6 权限模型

账号角色（`users.role`）与项目内访问级别（`project_members.access_level`）是两套正交概念：

| 项目内级别 | 可浏览 | 可分析 / 写批注 | 可改工作副本 | 可管成员 |
| --- | --- | --- | --- | --- |
| `viewer` | 是 | 否 | 否 | 否 |
| `collaborator` | 是 | 是 | 是（`reviewer` 角色除外） | 否 |
| `maintainer` | 是 | 是 | 是 | 是 |

补充规则：

- `admin` 对所有项目视为 `maintainer`；server 模式下只有 admin 能创建、调整项目分配。
- 项目 `owner` 自动是 `maintainer`，`reviewer_id` 指向的账号自动是 `collaborator`。
- `reviewer` 角色的账号不能创建项目、不能修改工作副本，但可以提交审阅结论。
- 无权访问的项目统一返回 `404`（而不是 `403`），避免泄露项目是否存在。

## 2. 端点总览

| 分组 | 端点 | 说明 |
| --- | --- | --- |
| 健康检查 | `GET /api/health` | 返回 `{"status": "ok", "stage": "comprehension-workbench"}` |
| 认证 | `POST /api/auth/login`、`GET /api/auth/me`、`POST /api/auth/logout` | 登录、当前用户、登出 |
| 配置 | `GET /api/config` | 仓库根目录、是否允许建项目、运行模式 |
| 项目 | `GET/POST /api/projects`、`GET/PATCH /api/projects/{id}` | 项目列表与维护 |
| 成员 | `GET/PUT /api/projects/{id}/members`、`DELETE .../{user_id}` | 协作者与级别 |
| 版本 | `GET .../refs`、`GET .../commits`、`GET .../commits/{revision}` | 分支、标签、提交历史与详情 |
| 文件 | `GET .../files`、`GET .../source`、`GET .../source/pdf` | 固定版本目录树、源码、PDF |
| 工作副本 | `GET .../git/status`、`GET .../git/diff`、`POST .../git/{branches,fetch,stage,unstage,commit}` | 提交与分支操作 |
| 架构 | `GET .../overview`、`GET .../topology`、`POST .../overview/generate` | 结构说明与关系图 |
| 分析 | `GET/POST .../analyses`、`GET .../{task_id}`、`POST .../{task_id}/explain` | 变更分析 |
| 审阅 | `POST .../analyses/{task_id}/reviews` | 审阅结论与测试状态 |
| 批注 | `GET/POST .../notes`、`PATCH/DELETE .../notes/{note_id}` | 代码批注与维护热点 |
| 问答 | `POST .../ask`、`GET/POST .../chats`、`POST .../chats/messages` | 单轮问答与多轮会话 |
| 管理 | `GET/POST /api/admin/users`、`PATCH /api/admin/users/{id}`、`GET /api/admin/project-setup` | 账号管理（仅 admin） |
| 模型 | `GET /api/ai/status`、`GET/PUT /api/settings/llm`、`POST /api/settings/llm/{test,models}` | 全站 AI 配置 |
| 本地调试 | `GET /api/dev/accounts`、`POST /api/dev/switch-user` | **仅 local 模式**，server 模式返回 `404` |

## 3. 认证

### POST /api/auth/login

请求：

```json
{ "username": "developer", "password": "12345678" }
```

响应 `200`：

```json
{ "id": 2, "username": "developer", "role": "developer" }
```

同时通过 `Set-Cookie` 下发 `impact_session`。账号不存在、密码错误、server 模式使用演示密码，一律返回 `401` `用户名或密码错误。`（不区分具体原因）。

### GET /api/auth/me

返回当前会话对应的用户对象 `{id, username, role}`；未登录返回 `401`。

### POST /api/auth/logout

删除会话记录并清除 Cookie，返回 `204`。重复调用不报错。

## 4. 项目

### GET /api/projects

返回当前账号可见的项目数组。`admin` 看到全部；其他角色只看到自己是 owner、reviewer 或成员的项目。

单个项目对象：

```json
{
  "id": 1,
  "name": "TinyDB 演示",
  "description": "",
  "repository_path": "D:\\WorkSpace\\Impact-Trace-LLM\\data\\local\\tinydb",
  "owner_id": 2,
  "reviewer_id": 3,
  "created_at": 1761962400,
  "my_access": "maintainer",
  "member_count": 2
}
```

`my_access` 决定前端显示哪些按钮（`maintainer` / `collaborator` / `viewer`）；`admin` 恒为 `maintainer`。

### POST /api/projects

请求：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string(1–100) | 是 | 项目名，去除首尾空白后不能为空 |
| `description` | string(≤2000) | 否 | 项目描述 |
| `repository_path` | string(1–1000) | 是 | 本机仓库绝对路径，必须落在 `IMPACT_REPOSITORY_ROOTS` 内 |
| `owner_id` | int | 否 | 仅 server 模式生效，由管理员指定开发者 |
| `reviewer_id` | int | 否 | 指定审核者，角色必须是 `reviewer` |

响应 `201`，返回项目对象。错误：`403` 无权重（reviewer 在 local 模式不能建项目）、`409` 工作副本或 Git 元数据已被其他项目占用、`422` 路径不在允许目录 / 不是 Git 仓库 / 审核者无效。

### GET /api/projects/{project_id}

返回单个项目对象。无权访问返回 `404`。

### PATCH /api/projects/{project_id}

请求 `{name, description, reviewer_id}`，需要 `maintainer`。变更 `reviewer_id` 时会同步增删对应的 `collaborator` 成员记录。

### 成员

- `GET .../members` → `[{id, username, role, access_level, is_owner}]`
- `PUT .../members`，请求 `{user_id, access_level}`（`maintainer` / `collaborator` / `viewer`），返回更新后的成员。
- `DELETE .../members/{user_id}` → `204`；删除 owner 返回 `422`。

## 5. 版本与文件

| 端点 | 关键参数 | 返回 |
| --- | --- | --- |
| `GET .../refs` | — | `{current_branch, head_sha, branches[], tags[], has_origin, remote_branches[]}`，分支项含 `{name, sha, short_sha, date, subject, current}` |
| `GET .../commits` | `revision`、`offset`(≥0)、`limit`(1–50，默认 20) | `{revision, total, commits[]}`，提交项含 `{sha, short_sha, author, date, subject}` |
| `GET .../commits/{revision}` | — | 提交详情：作者、时间、父提交、`files[]`（含 `additions` / `deletions` / `status`） |
| `GET .../files` | `revision`（必填）、`limit`(1–5000) | 该版本的扁平文件列表（含 `path`、`size` 等） |
| `GET .../source` | `revision`、`file`（必填） | `{path, revision, text, truncated}`；超过大小上限会截断并标记 |
| `GET .../source/pdf` | `revision`、`file` | `application/pdf` 字节流；仅对 PDF 路径有效 |

所有读取都走 Git 对象（`ls-tree` / `show`），**不 checkout、不执行**被分析仓库的代码。`file` 只接受仓库内相对路径，含 `..`、绝对路径或盘符的请求返回 `422`。

## 6. 架构概览

### GET .../overview

参数 `revision`（默认 `HEAD`）。返回单版本结构说明：`{repoName, language, metrics, roles[], stories[], ...}`，其中 `roles[]` 每项含 `id / title / subtitle / plainHow / fileCount / lineCount / anchors[]`。固定 SHA 的结果会写入 `repo_overviews` 缓存，重复请求直接命中。

### GET .../topology

参数 `revision`。返回三层架构图：`{repoName, level1[], level2, level3, edges, ...}`，节点携带 `anchors[]` 供前端跳转源码；同时叠加未解决批注的计数。按 `(project_id, revision)` 唯一缓存。

### POST .../overview/generate

请求 `{revision, use_llm}`。先跑启发式概览，`use_llm=true` 时再调用模型润色；模型失败时保留启发式结果并标记 `source_mode`。需要项目 `collaborator` 及以上权限。

## 7. 变更审阅（核心）

### POST /api/projects/{project_id}/analyses

请求：

```json
{
  "task_type": "pull_request",
  "title": "为导出增加时间范围过滤",
  "user_prompt": "",
  "raw_log": "",
  "base_ref": "main",
  "head_ref": "feature/export",
  "use_llm": false
}
```

字段约束：

| 字段 | 说明 |
| --- | --- |
| `task_type` | `commit_compare`（默认，任意两个版本）、`ai_change`（记录一次 AI 修改任务）、`pull_request`（三点比较） |
| `title` | 必填，1–200 字 |
| `user_prompt` | `ai_change` 必填，记录当时对 AI 提出的要求 |
| `base_ref` / `head_ref` | `pull_request` 时必须显式传入，否则 `422`；解析为 base tip、head tip 与 merge-base 三个 SHA |
| `use_llm` | 是否顺带生成 AI 解读；`pull_request` 场景下会被强制关闭，改为事后调用 `explain` |

`pull_request` 的旧图与 diff 使用 **merge-base**，新图使用 head tip，`base_tip_sha` 单独保存。若来源版本相对共同祖先没有文件改动，返回 `422`。

响应 `201` 为任务详情（见下）。错误：`403` 需要 `collaborator` 及以上、`422` 标题/需求为空或版本无改动。

### GET .../analyses

按 `id` 倒序返回摘要数组，每项：

```json
{
  "id": 12,
  "project_id": 1,
  "created_by": 2,
  "task_type": "pull_request",
  "title": "为导出增加时间范围过滤",
  "base_ref": "main",
  "head_ref": "feature/export",
  "base_sha": "8a2dc204...",
  "head_sha": "76d21d26...",
  "base_tip_sha": "9f31c0aa...",
  "status": "completed",
  "llm_status": "not_requested",
  "headline": "本次 Pull Request 涉及 3 个文件……",
  "diagnostics": { "changedFileCount": 3, "changedFlowCount": 2, "impactCount": 4, "parseErrorFiles": 0 },
  "review_count": 1,
  "latest_verdict": "needs_work",
  "created_at": 1761962400
}
```

- `status`：`completed` / `partial`（存在解析缺口或模型失败）。
- `llm_status`：`not_requested` / `generated` / `not_configured` / `failed`。
- `latest_verdict`：最新一条审阅结论，可能为 `null`。

### GET .../analyses/export

把项目内的审阅记录导出为 Markdown 文件，供评审交接、周报或归档使用。

| 参数 | 类型 | 说明 |
| --- | --- | --- |
| `start` | string | 起始日期，格式 `YYYY-MM-DD`，含当天；留空表示不限 |
| `end` | string | 结束日期，格式 `YYYY-MM-DD`，含当天；留空表示不限 |

响应为 `text/markdown; charset=utf-8`，带 `Content-Disposition: attachment`，文件名形如 `impacttrace-reviews-20261130-1530.md`。内容由“汇总表 + 每条记录的明细”两部分组成。

日期区间按 **UTC** 解析：`start` 取当天 `00:00`，`end` 取当天 `23:59:59`。页面上的列表时间按浏览器本地时区显示，两者在非 UTC 时区下会相差若干小时。

错误：`422` 日期格式不合法，或起始日期晚于结束日期。

> 参数校验在路由匹配之后进行，日期非法时返回的是 `422` 而不是 `404`。

### GET .../analyses/{task_id}

返回摘要字段 + `raw_log` + `result` + `reviews[]`。`result` 是完整分析结果：

| 字段 | 说明 |
| --- | --- |
| `plainSummary` | `headline` / `beforeVsAfter` / `riskPoints[]` / `testSuggestions[]` |
| `flowComparisons[]` | 前后流程对照，每步带 `changeTag`（`added` / `modified` / `deleted` / `unchanged`）与 `anchors[]` |
| `impactRadius[]` | 反向调用候选，每项含 `plainName` / `chain` / `distance` / `anchor` |
| `impactTopology` | 影响拓扑的节点与边 |
| `fileChanges[]` | 文件差异，含 `diff`（统一格式文本）与增删行数 |
| `diagnostics` | 变更文件数、流程数、影响数、解析缺口文件数 |
| `baseSha` / `headSha` / `baseTipSha` | 本次结果冻结的版本 |

### POST .../analyses/{task_id}/explain

无请求体。重新跑一次分析并调用模型生成解读；成功后覆盖 `result_json` 中的 `plainSummary` 并把 `llm_status` 置为 `generated`。模型未配置或调用失败返回 `422`（保留原有静态结果，不会写坏数据）。

### POST .../analyses/{task_id}/reviews

请求：

```json
{
  "verdict": "needs_work",
  "comment": "导出时未处理单元格中的竖线与换行，会把表格撑坏。",
  "test_status": "failed",
  "test_notes": "手动构造含 | 的标题后导出，列错位。"
}
```

| 字段 | 取值 |
| --- | --- |
| `verdict` | `approved` / `attention` / `needs_work` |
| `comment` | 必填，1–4000 字 |
| `test_status` | `not_run`（默认）/ `passed` / `failed` / `blocked` |
| `test_notes` | `test_status != not_run` 时必填，否则 `422` |

两条业务规则容易被忽略：

1. **不能审自己的 PR**：当项目里有 2 个及以上可写成员时，对自己发起的 `pull_request` 提交结论返回 `403`。
2. 审阅记录是追加式的，不支持修改或删除；界面展示按时间倒序，列表取最新一条作为 `latest_verdict`。

响应 `201` 返回审阅记录 `{id, task_id, author_id, author_username, verdict, comment, test_status, test_notes, created_at}`。

## 8. 批注

- `GET .../notes`：项目全部批注，倒序。
- `POST .../notes`：需要 `collaborator`。`target_type` 取 `module` / `submodule` / `file` / `line` / `flow` / `symbol`；`kind` 取 `issue` / `pitfall` / `refactor` / `note`；`file_path` 必须是仓库内相对路径（Windows 盘符、绝对路径、`..`、`.git` 均返回 `422`）。
- `PATCH .../notes/{note_id}`：可更新 `resolved`、`file_path`、`line_number`、`task_id`。
- `DELETE .../notes/{note_id}`：`204`。

批注会叠加到架构拓扑节点上，作为维护热点计数显示。

## 9. 问答

| 端点 | 请求 | 说明 |
| --- | --- | --- |
| `POST .../ask` | `{question, revision, target_path, target_line, target_label}` | 单轮问答，不落库；回答带 `keyPoints[]` 与 `anchors[]` |
| `GET .../chats` | — | 返回 `{threads[], active_thread}`，只含当前账号的会话 |
| `POST .../chats` | `{title}` | 新建会话 |
| `GET .../chats/{thread_id}` | — | 会话详情与全部消息 |
| `DELETE .../chats/{thread_id}` | — | `204`，级联删除消息 |
| `POST .../chats/messages` | `{question, thread_id?, revision, target_*}` | 追加一轮问答，`thread_id` 为空时自动建会话；返回 `{thread, user_message, assistant_message}` |

会话最后 6 条消息会作为上下文交给模型；未解决批注与选中代码锚点随问题一起发送。

## 10. 错误码

| 状态码 | 语义 | 典型场景 |
| --- | --- | --- |
| `400` | 请求与部署配置不符 | server 模式下 `Host` 与 `IMPACT_PUBLIC_URL` 不一致 |
| `401` | 未登录或会话过期 | 缺少 `impact_session`、token 失效、账号不可用 |
| `403` | 已登录但无权限 | 缺少同源标识、跨站请求、reviewer 写工作副本、审自己的 PR |
| `404` | 资源不存在或无权访问 | 项目/任务/会话不归属当前账号；server 模式访问 `/api/dev/*` |
| `409` | 资源冲突 | 同一工作副本或共享 Git 元数据被重复分配 |
| `422` | 参数或业务校验失败 | 字段为空、版本无改动、路径越界、模型未配置 |
| `500` | 未处理异常 | 出现时应带日志上报，不应作为正常流程使用 |

## 11. local 与 server 模式差异

以 `IMPACT_MODE` 区分，同一份代码行为不同：

| 能力 | local | server |
| --- | --- | --- |
| 建项目 | 除 `reviewer` 外均可 | 仅 `admin` |
| 项目 `owner_id` | 固定为当前账号 | 由 admin 指定 |
| `/api/dev/accounts`、`/api/dev/switch-user` | 可用 | `404` |
| `POST .../git/fetch` | `403` | 可用 |
| 允许的 `Host` | `localhost` / `127.0.0.1` | 仅公开地址 |
| 演示密码登录 | 允许 | 拒绝 |
| `GET /api/config` 的 `repository_roots` | 返回实际白名单 | 返回空数组 |

## 12. 调用示例

以下流程在 local 模式下可直接执行（把 base/head 换成仓库里真实存在的版本）：

```bash
BASE=http://127.0.0.1:8765
JAR=/tmp/impact-cookie.txt

# 0. 本机演示账号与密码见 data/local/demo-credentials.txt，用环境变量传入，避免把密码写进脚本
export DEMO_USER='<演示账号>'
export DEMO_PASSWORD='<本机演示密码>'

# 1. 登录，保存 Cookie
curl -s -c "$JAR" -H 'Content-Type: application/json' \
  -d "{\"username\":\"$DEMO_USER\",\"password\":\"$DEMO_PASSWORD\"}" \
  "$BASE/api/auth/login"

# 2. 当前用户
curl -s -b "$JAR" "$BASE/api/auth/me"

# 3. 项目列表（取第一个 id）
curl -s -b "$JAR" "$BASE/api/projects"

# 4. 分支与提交
curl -s -b "$JAR" "$BASE/api/projects/1/refs"
curl -s -b "$JAR" "$BASE/api/projects/1/commits?revision=HEAD&limit=5"

# 5. 发起一次 PR 分析（写请求必须带 X-Requested-With）
curl -s -b "$JAR" -H 'Content-Type: application/json' -H 'X-Requested-With: ImpactTrace' \
  -d '{"task_type":"pull_request","title":"演示审阅","base_ref":"main","head_ref":"feature/demo"}' \
  "$BASE/api/projects/1/analyses"

# 6. 生成 AI 解读
curl -s -b "$JAR" -X POST -H 'X-Requested-With: ImpactTrace' \
  "$BASE/api/projects/1/analyses/1/explain"

# 7. 提交审阅结论
curl -s -b "$JAR" -H 'Content-Type: application/json' -H 'X-Requested-With: ImpactTrace' \
  -d '{"verdict":"attention","comment":"已核对影响范围，建议补充边界测试。","test_status":"not_run"}' \
  "$BASE/api/projects/1/analyses/1/reviews"
```

## 13. 已知限制

- 分析接口是**同步**的：请求会等到解析与（可选的）模型调用结束才返回，大仓库可能达到数十秒，网关超时需相应放宽。
- 没有分页的分析历史接口：`GET .../analyses` 一次返回该项目全部记录。
- 分析结果以整份 JSON 存储在 `analysis_tasks.result_json`，不支持按图查询或增量更新。
- `explain` 会整份重写 `result_json`，历史解读不单独留档。
