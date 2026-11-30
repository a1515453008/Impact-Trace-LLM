# 变更记录

本文件记录面向使用者的变化。格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号在正式发布前保持 0.x。

## [Unreleased]

### 新增

- 审阅记录导出：合并请求页可按日期范围导出 Markdown（`GET /api/projects/{id}/analyses/export`），包含汇总表与每条记录的影响规模、审阅结论。
- 接口文档 `docs/api.md`：鉴权、权限模型、核心资源、错误码与调用示例。
- 文档索引 `docs/README.md`，按读者给出阅读路线。
- 架构决策记录 [ADR-0002](docs/adr/0002-analysis-result-storage.md)：分析结果为何以整份 JSON 存储。
- 文档检查脚本 `scripts/check_docs.py` 与 CI 工作流，校验 Markdown 相对链接与本地绝对路径。

### 变更

- README 补充环境要求、配置项一览与常见问题。

## [0.4.0] - 2026-11-30

### 新增

- 服务器模式：Docker 部署、`IMPACT_PUBLIC_URL` 与 Host 校验、按工作副本分配项目。
- 架构拓扑画布：模块 / 子域 / 组件三层，支持下钻、缩放与源码定位。
- 仓库成员与三档访问级别（`maintainer` / `collaborator` / `viewer`）。
- 项目问答：单轮问答、多轮会话、批注（维护热点）与未解决计数。
- 文件预览：HTML、Markdown 与 PDF。

### 变更

- 会话改为 Cookie + 服务端 token 摘要，写请求增加同源校验。
- 分析任务支持 `pull_request` 三点比较，冻结 merge-base 与 head tip。

## [0.3.0] - 2026-11-18

### 新增

- 审阅工作台检查点：项目接入、提交历史、固定版本源码浏览、发起审阅、审阅结论与手工测试状态。
- 变更分析：文件差异、前后流程对照、反向调用候选、影响拓扑与诊断。
- 全站 AI 配置：多协议适配（OpenAI 兼容 / Gemini / Anthropic）、模型列表探测与连接测试。

### 变更

- 产品方向调整为 Git 代码审阅工作台，测试与覆盖率作为审阅证据。

## [0.2.0] - 2026-10-02

### 新增

- 产品设计 v0.3、需求规格 v0.2、实施计划与测试方案。
- 仓库审阅原型 v0.4 与早期流程原型 v0.2（静态数据，不连接模型）。

### 变更

- 课程范围收敛为 Python + TinyDB 固定历史样例。

## [0.1.0] - 2026-10-02

### 新增

- 项目初始化：目录结构、协作约定、Issue/文档模板与基础配置。
- 后端骨架（FastAPI + SQLAlchemy + SQLite）与前端骨架（Vue 3 + TypeScript + Vite）。
- 登录、项目权限、Git 历史与源码浏览的首批接口与页面。

[Unreleased]: https://github.com/Flysky701/Impact-Trace-LLM/compare/main...HEAD
[0.4.0]: https://github.com/Flysky701/Impact-Trace-LLM/commits/ab9b07e
[0.3.0]: https://github.com/Flysky701/Impact-Trace-LLM/commits/5ec322c
[0.2.0]: https://github.com/Flysky701/Impact-Trace-LLM/commits/df19b3e
[0.1.0]: https://github.com/Flysky701/Impact-Trace-LLM/commits/eeb7cd0
