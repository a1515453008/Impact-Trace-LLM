import json
import secrets
from contextlib import asynccontextmanager
from pathlib import Path, PureWindowsPath
from typing import Literal
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import exporter, git_service as git, llm_service, repo_analyzer, topology_builder
from .bootstrap import DEMO_PASSWORD, DEMO_ROLES, uses_demo_password
from .config import Settings
from .models import (
    AnalysisTask, ChatMessage, ChatThread, LoginSession, MaintenanceNote, Project, ProjectMember,
    RepoOverview, RepoTopologyCache, ReviewRecord, User, database,
)
from .security import PASSWORDS, authenticate, timestamp, token_digest

COOKIE = "impact_session"
CONTRIBUTOR_ACCESS = ("maintainer", "collaborator")


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=256)


class UserCreate(Credentials):
    password: str = Field(min_length=8, max_length=256)
    role: Literal["user", "admin"]


class UserUpdate(BaseModel):
    role: Literal["admin", "user", "developer", "reviewer"] | None = None
    password: str | None = Field(default=None, min_length=8, max_length=256)


class UserSelection(BaseModel):
    user_id: int = Field(gt=0)


class MemberInput(UserSelection):
    access_level: Literal["maintainer", "collaborator", "viewer"]


class ProjectInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    repository_path: str = Field(min_length=1, max_length=1000)
    owner_id: int | None = None
    reviewer_id: int | None = None


class ProjectUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    reviewer_id: int | None = None


class LlmServiceInput(BaseModel):
    provider: str = Field(default="openai_compatible", max_length=40)
    base_url: str = Field(min_length=1, max_length=300)
    api_key: str = Field(default="", max_length=400)
    clear_key: bool = False


class LlmSettingsInput(LlmServiceInput):
    model: str = Field(min_length=1, max_length=120)


class OverviewGenerateInput(BaseModel):
    revision: str = Field(default="HEAD", min_length=1, max_length=200)
    use_llm: bool = True


class AnalysisInput(BaseModel):
    task_type: Literal["commit_compare", "ai_change", "pull_request"] = "commit_compare"
    title: str = Field(min_length=1, max_length=200)
    user_prompt: str = Field(default="", max_length=4000)
    raw_log: str = Field(default="", max_length=12000)
    base_ref: str = Field(default="HEAD~1", min_length=1, max_length=200)
    head_ref: str = Field(default="HEAD", min_length=1, max_length=200)
    use_llm: bool = False


class ReviewInput(BaseModel):
    verdict: Literal["approved", "attention", "needs_work"]
    comment: str = Field(min_length=1, max_length=4000)
    test_status: Literal["not_run", "passed", "failed", "blocked"] = "not_run"
    test_notes: str = Field(default="", max_length=4000)


class NoteInput(BaseModel):
    target_type: Literal["module", "submodule", "file", "line", "flow", "symbol"] = "module"
    target_key: str = Field(min_length=1, max_length=300)
    target_label: str = Field(min_length=1, max_length=200)
    kind: Literal["issue", "pitfall", "refactor", "note"] = "pitfall"
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=4000)
    file_path: str = Field(default="", max_length=500)
    line_number: int = Field(default=0, ge=0)
    task_id: int | None = Field(default=None, gt=0)


class NoteUpdate(BaseModel):
    resolved: bool | None = None
    file_path: str | None = Field(default=None, max_length=500)
    line_number: int | None = Field(default=None, ge=0)
    task_id: int | None = Field(default=None, gt=0)


class AskInput(BaseModel):
    question: str = Field(min_length=1, max_length=1500)
    revision: str = Field(default="HEAD", min_length=1, max_length=200)
    target_path: str = Field(default="", max_length=500)
    target_line: int = Field(default=0, ge=0, le=200000)
    target_label: str = Field(default="", max_length=200)


class ChatThreadInput(BaseModel):
    title: str = Field(default="新对话", max_length=200)


class ChatMessageInput(AskInput):
    thread_id: int | None = Field(default=None, gt=0)


class GitStageInput(BaseModel):
    files: list[str] = Field(default_factory=list)
    all: bool = False


class GitCommitInput(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class GitBranchInput(BaseModel):
    name: str = Field(min_length=1, max_length=200)


def user_json(user):
    return {"id": user.id, "username": user.username, "role": user.role}


def resolve_project_access(db, project: Project, user: User) -> str | None:
    if user.role == "admin":
        return "maintainer"
    member = db.get(ProjectMember, (project.id, user.id))
    if member:
        return member.access_level
    if project.owner_id == user.id:
        return "maintainer"
    if project.reviewer_id == user.id:
        return "collaborator"
    return None


def project_memberships(db, projects):
    memberships = {}
    for project in projects:
        members = {}
        if project.reviewer_id is not None:
            members[project.reviewer_id] = "collaborator"
        members[project.owner_id] = "maintainer"
        memberships[project.id] = members
    if memberships:
        for member in db.scalars(select(ProjectMember).where(ProjectMember.project_id.in_(memberships))):
            memberships[member.project_id][member.user_id] = member.access_level
    return memberships


def project_json(project, user, members):
    return {key: getattr(project, key) for key in (
        "id", "name", "description", "repository_path", "owner_id", "reviewer_id", "created_at"
    )} | {
        "my_access": "maintainer" if user.role == "admin" else members.get(user.id),
        "member_count": len(members),
    }


def review_json(row: ReviewRecord, users_by_id: dict[int, User]):
    author = users_by_id.get(row.author_id)
    return {
        "id": row.id,
        "task_id": row.task_id,
        "author_id": row.author_id,
        "author_username": author.username if author else f"user-{row.author_id}",
        "verdict": row.verdict,
        "comment": row.comment,
        "test_status": row.test_status,
        "test_notes": row.test_notes,
        "created_at": row.created_at,
    }


def note_json(row: MaintenanceNote, users_by_id: dict[int, User]):
    author = users_by_id.get(row.author_id)
    return {
        "id": row.id,
        "project_id": row.project_id,
        "author_id": row.author_id,
        "author_username": author.username if author else f"user-{row.author_id}",
        "target_type": row.target_type,
        "target_key": row.target_key,
        "target_label": row.target_label,
        "kind": row.kind,
        "title": row.title,
        "content": row.content,
        "file_path": row.file_path,
        "line_number": row.line_number,
        "task_id": row.task_id,
        "resolved": bool(row.resolved),
        "created_at": row.created_at,
    }


def chat_thread_json(row: ChatThread, message_count: int = 0):
    return {
        "id": row.id,
        "project_id": row.project_id,
        "title": row.title,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "message_count": message_count,
    }


def chat_message_json(row: ChatMessage):
    try:
        meta = json.loads(row.meta_json) if row.meta_json else {}
    except ValueError:
        meta = {}
    return {
        "id": row.id,
        "thread_id": row.thread_id,
        "role": row.role,
        "content": row.content,
        "meta": meta,
        "created_at": row.created_at,
    }


def task_summary_json(task: AnalysisTask, review_count: int = 0, latest_verdict: str | None = None):
    data = json.loads(task.result_json)
    return {
        "id": task.id,
        "project_id": task.project_id,
        "created_by": task.created_by,
        "task_type": task.task_type,
        "title": task.title,
        "user_prompt": task.user_prompt,
        "base_ref": task.base_ref,
        "head_ref": task.head_ref,
        "base_sha": task.base_sha,
        "head_sha": task.head_sha,
        **({"base_tip_sha": data["baseTipSha"]} if "baseTipSha" in data else {}),
        "status": task.status,
        "llm_status": task.llm_status,
        "headline": data.get("plainSummary", {}).get("headline", ""),
        "diagnostics": data.get("diagnostics", {}),
        "review_count": review_count,
        "latest_verdict": latest_verdict,
        "created_at": task.created_at,
    }


def task_detail_json(task: AnalysisTask, reviews: list[dict]):
    return {
        **task_summary_json(task, len(reviews), reviews[0]["verdict"] if reviews else None),
        "raw_log": task.raw_log,
        "result": json.loads(task.result_json),
        "reviews": reviews,
    }


def create_app(settings=None):
    settings = settings or Settings.from_env()
    server_mode = settings.mode == "server"
    engine, sessions = database(settings.database_url)
    public_authority = urlsplit(settings.public_url).netloc if settings.mode == "server" else ""

    @asynccontextmanager
    async def lifespan(_):
        try:
            if server_mode:
                with sessions() as db:
                    paths, metadata = [], []
                    for value in db.scalars(select(Project.repository_path)):
                        path = Path(value).resolve()
                        if any(git.same_directory(path, prior) for prior in paths):
                            raise RuntimeError("服务器数据库中有多个项目引用同一个工作副本，请使用独立的服务器数据库和仓库副本。")
                        paths.append(path)
                        if not path.is_dir():
                            continue
                        try:
                            common_dir = git.common_git_directory(path)
                        except git.RepositoryError:
                            continue
                        if any(git.same_directory(common_dir, prior) for prior in metadata):
                            raise RuntimeError("服务器数据库中有项目共享 Git 元数据，请为项目准备独立的仓库副本。")
                        metadata.append(common_dir)
            yield
        finally:
            engine.dispose()

    app = FastAPI(title="ImpactTrace", lifespan=lifespan)
    app.state.sessions = sessions
    app.state.settings = settings
    if settings.mode == "local":
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])

    @app.middleware("http")
    async def protect_mutations(request, call_next):
        if public_authority and [host.lower() for host in request.headers.getlist("host")] != [public_authority]:
            return JSONResponse({"detail": "请求的 Host 与服务器公开地址不符。"}, status_code=400)
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            if request.headers.get("x-requested-with") != "ImpactTrace":
                return JSONResponse({"detail": "请求缺少同源操作标识。"}, status_code=403)
            origins = request.headers.getlist("origin")
            allowed_origin = settings.public_url if public_authority else str(request.base_url).rstrip("/")
            if origins and origins != [allowed_origin]:
                return JSONResponse({"detail": "不允许跨站修改数据。"}, status_code=403)
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(git.RepositoryError)
    async def repository_error(_, exc):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(llm_service.LLMError)
    async def llm_error(_, exc):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    def db_session():
        with sessions() as db:
            yield db

    def current_user(request: Request, db=Depends(db_session)):
        token = request.cookies.get(COOKIE, "")
        session = db.get(LoginSession, token_digest(token)) if token else None
        if not session or session.expires_at <= timestamp():
            if session:
                db.delete(session)
                db.commit()
            raise HTTPException(401, "请登录，或会话已过期。")
        user = db.get(User, session.user_id)
        if not user or (settings.mode == "server" and user.username in DEMO_ROLES and uses_demo_password(user.password_hash)):
            raise HTTPException(401, "账号不可用。")
        return user

    def research_user(user=Depends(current_user)):
        if user.role == "reviewer":
            raise HTTPException(403, "此操作仅对研发用户开放。")
        return user

    def admin(user=Depends(current_user)):
        if user.role != "admin":
            raise HTTPException(403, "只有系统管理员可以执行此操作。")
        return user

    def can_configure_llm(user):
        return user.role == "admin" or (not server_mode and user.role in ("user", "developer"))

    def llm_configurator(user=Depends(current_user)):
        if not can_configure_llm(user):
            raise HTTPException(403, "当前账号无权配置 AI 模型。")
        return user

    def project_access(project_id: int, user=Depends(current_user), db=Depends(db_session)):
        project = db.get(Project, project_id)
        if not project or resolve_project_access(db, project, user) is None:
            raise HTTPException(404, "项目不存在或无权访问。")
        return project

    def project_contributor(project=Depends(project_access), user=Depends(current_user), db=Depends(db_session)):
        if resolve_project_access(db, project, user) not in CONTRIBUTOR_ACCESS:
            raise HTTPException(403, "此操作需要项目维护者或协作者权限。")
        return user

    def project_git_writer(project=Depends(project_access), user=Depends(current_user), db=Depends(db_session)):
        access = resolve_project_access(db, project, user)
        if access != "maintainer" and (access != "collaborator" or user.role == "reviewer"):
            raise HTTPException(403, "当前账号无权修改工作副本。")
        return user

    def project_maintainer(project=Depends(project_access), user=Depends(current_user), db=Depends(db_session)):
        if resolve_project_access(db, project, user) != "maintainer":
            raise HTTPException(403, "此操作需要项目维护者权限。")
        return project

    def validate_reviewer(db, reviewer_id):
        if reviewer_id is None:
            return
        reviewer = db.get(User, reviewer_id)
        if not reviewer or reviewer.role != "reviewer":
            raise HTTPException(422, "请选择有效的审核者。")

    def set_member(db, project_id, user_id, access_level, *, replace=True):
        values = dict(project_id=project_id, user_id=user_id, access_level=access_level, created_at=timestamp())
        if db.bind.dialect.name == "sqlite":
            insert = sqlite_insert(ProjectMember).values(**values)
            keys = (ProjectMember.project_id, ProjectMember.user_id)
            db.execute(insert.on_conflict_do_update(index_elements=keys, set_={"access_level": access_level})
                       if replace else insert.on_conflict_do_nothing(index_elements=keys))
        else:
            row = db.get(ProjectMember, (project_id, user_id))
            if row is None:
                db.add(ProjectMember(**values))
            elif replace:
                row.access_level = access_level

    def project_repository(project=Depends(project_access)):
        return git.repository_path(project.repository_path, settings.repository_roots)

    def issue_session(db, user, request, response):
        old = request.cookies.get(COOKIE)
        previous = db.get(LoginSession, token_digest(old)) if old else None
        if previous:
            db.delete(previous)
        token = secrets.token_urlsafe(32)
        db.add(LoginSession(token_hash=token_digest(token), user_id=user.id,
                            expires_at=timestamp() + settings.session_seconds))
        db.commit()
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict",
                            secure=settings.secure_cookies, max_age=settings.session_seconds)
        return user_json(user)

    @app.get("/api/health")
    def health():
        return {"status": "ok", "stage": "comprehension-workbench"}

    @app.post("/api/auth/login")
    def login(data: Credentials, request: Request, response: Response, db=Depends(db_session)):
        if server_mode and data.password == DEMO_PASSWORD:
            raise HTTPException(401, "用户名或密码错误。")
        user = authenticate(db, data.username, data.password)
        if not user:
            raise HTTPException(401, "用户名或密码错误。")
        return issue_session(db, user, request, response)

    @app.get("/api/auth/me")
    def me(user=Depends(current_user)):
        return user_json(user)

    @app.post("/api/auth/logout", status_code=204)
    def logout(request: Request, response: Response, db=Depends(db_session)):
        token = request.cookies.get(COOKIE)
        row = db.get(LoginSession, token_digest(token)) if token else None
        if row:
            db.delete(row)
            db.commit()
        response.delete_cookie(COOKIE, httponly=True, samesite="strict", secure=settings.secure_cookies)

    @app.get("/api/reviewers")
    def reviewers(_=Depends(research_user), db=Depends(db_session)):
        return [user_json(u) for u in db.scalars(select(User).where(User.role == "reviewer"))]

    @app.get("/api/config")
    def config(user=Depends(research_user)):
        return {"repository_roots": [str(p) for p in settings.repository_roots] if not server_mode else [],
                "can_create_projects": not server_mode and user.role != "reviewer", "mode": settings.mode}

    @app.get("/api/users/assignable")
    def assignable_users(project_id: int | None = None, user=Depends(current_user), db=Depends(db_session)):
        if user.role == "reviewer":
            if project_id is not None:
                candidates = [project_access(project_id, user, db)]
            else:
                maintained = select(ProjectMember.project_id).where(
                    ProjectMember.user_id == user.id, ProjectMember.access_level == "maintainer",
                )
                candidates = db.scalars(select(Project).where(or_(Project.owner_id == user.id, Project.id.in_(maintained))))
            if not any(resolve_project_access(db, project, user) == "maintainer" for project in candidates):
                raise HTTPException(403, "此操作需要研发账号或项目维护者权限。")
        return [user_json(row) for row in db.scalars(select(User).order_by(User.username))]

    def local_only():
        if server_mode:
            raise HTTPException(404, "接口不存在。")

    @app.get("/api/dev/accounts", dependencies=[Depends(local_only)])
    def dev_accounts(_=Depends(current_user), db=Depends(db_session)):
        return [user_json(row) for row in db.scalars(select(User).order_by(User.username))]

    @app.post("/api/dev/switch-user", dependencies=[Depends(local_only)])
    def switch_user(data: UserSelection, request: Request, response: Response,
                    _=Depends(current_user), db=Depends(db_session)):
        target = db.get(User, data.user_id)
        if target is None:
            raise HTTPException(404, "账号不存在。")
        return issue_session(db, target, request, response)

    def validate_account_password(password):
        if not password.strip():
            raise HTTPException(422, "密码不能为空白。")
        if server_mode and password == DEMO_PASSWORD:
            raise HTTPException(422, "服务器模式禁止使用演示密码。")

    @app.get("/api/admin/users")
    def admin_users(_=Depends(admin), db=Depends(db_session)):
        rows = list(db.scalars(select(Project).order_by(Project.id)))
        members_by_project = project_memberships(db, rows)
        memberships = {}
        for project in rows:
            for user_id, access in members_by_project[project.id].items():
                memberships.setdefault(user_id, []).append({
                    "project_id": project.id, "project_name": project.name, "access_level": access,
                })
        return {"users": [user_json(row) | {"memberships": memberships.get(row.id, [])}
                          for row in db.scalars(select(User).order_by(User.username))]}

    @app.post("/api/admin/users", status_code=201)
    def add_user(data: UserCreate, _=Depends(admin), db=Depends(db_session)):
        name = data.username.strip()
        if not name:
            raise HTTPException(422, "账号名称不能为空。")
        validate_account_password(data.password)
        row = User(username=name, role=data.role, password_hash=PASSWORDS.hash(data.password))
        db.add(row)
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(409, "账号名称已被使用。") from exc
        return user_json(row)

    @app.patch("/api/admin/users/{user_id}")
    def update_user(user_id: int, data: UserUpdate, _=Depends(admin), db=Depends(db_session)):
        row = db.get(User, user_id)
        if row is None:
            raise HTTPException(404, "账号不存在。")
        if data.password is not None:
            validate_account_password(data.password)
            row.password_hash = PASSWORDS.hash(data.password)
        if data.role is not None:
            row.role = data.role
        db.commit()
        return user_json(row)

    @app.get("/api/admin/project-setup")
    def project_setup(user=Depends(admin), db=Depends(db_session)):
        if not server_mode:
            return {"enabled": False, "developers": [], "reviewers": [], "repository_roots": [], "projects": []}
        users = list(db.scalars(select(User).order_by(User.username)))
        rows = list(db.scalars(select(Project).order_by(Project.id.desc())))
        members = project_memberships(db, rows)
        return {
            "enabled": True,
            "developers": [user_json(row) for row in users if row.role in ("user", "developer")],
            "reviewers": [user_json(row) for row in users if row.role == "reviewer"],
            "repository_roots": [str(p) for p in settings.repository_roots],
            "projects": [project_json(p, user, members[p.id]) for p in rows],
        }

    @app.get("/api/ai/status")
    def read_ai_status(user=Depends(current_user), db=Depends(db_session)):
        cfg = llm_service.get_llm_config(db, settings)
        return {"configured": bool(cfg["api_key"]), "model": cfg["model"],
                "can_configure": can_configure_llm(user)}

    @app.get("/api/settings/llm")
    def read_llm_settings(_=Depends(llm_configurator), db=Depends(db_session)):
        return llm_service.public_llm_config(llm_service.get_llm_config(db, settings))

    @app.put("/api/settings/llm")
    def update_llm_settings(data: LlmSettingsInput, _=Depends(llm_configurator), db=Depends(db_session)):
        cfg = llm_service.save_llm_config(
            db, settings, data.provider, data.base_url, data.model,
            api_key=data.api_key, clear_key=data.clear_key,
        )
        return llm_service.public_llm_config(cfg)

    @app.post("/api/settings/llm/test")
    def test_llm_settings(data: LlmSettingsInput, _=Depends(llm_configurator), db=Depends(db_session)):
        saved = llm_service.get_llm_config(db, settings)
        probe_cfg = llm_service.resolve_llm_config(
            saved, data.provider, data.base_url, data.api_key, data.clear_key, data.model,
        )
        probe_cfg["budget"] = llm_service.Budget.for_key(db, probe_cfg["api_key"])
        return llm_service.test_connection(probe_cfg)

    @app.post("/api/settings/llm/models")
    def read_llm_models(data: LlmServiceInput, _=Depends(llm_configurator), db=Depends(db_session)):
        saved = llm_service.get_llm_config(db, settings)
        cfg = llm_service.resolve_llm_config(saved, data.provider, data.base_url, data.api_key, data.clear_key)
        cfg["budget"] = llm_service.Budget.for_key(db, cfg["api_key"])
        return {"models": llm_service.list_models(cfg)}

    @app.get("/api/projects")
    def projects(user=Depends(current_user), db=Depends(db_session)):
        query = select(Project).order_by(Project.id.desc())
        if user.role != "admin":
            membership = select(ProjectMember.project_id).where(ProjectMember.user_id == user.id)
            query = query.where(or_(Project.owner_id == user.id, Project.reviewer_id == user.id,
                                    Project.id.in_(membership)))
        rows = list(db.scalars(query))
        members = project_memberships(db, rows)
        return [project_json(p, user, members[p.id]) for p in rows]

    @app.post("/api/projects", status_code=201)
    def create_project(data: ProjectInput, user=Depends(current_user), db=Depends(db_session)):
        if (server_mode and user.role != "admin") or (not server_mode and user.role == "reviewer"):
            raise HTTPException(403, "只有系统管理员可以分配服务器仓库。" if server_mode
                                else "此账号无权接入本地仓库。")
        if not data.name.strip():
            raise HTTPException(422, "项目名称不能为空。")
        owner_id = user.id
        if server_mode:
            owner = db.get(User, data.owner_id) if data.owner_id is not None else None
            if not owner or owner.role == "reviewer":
                raise HTTPException(422, "请选择有效的项目开发者。")
            owner_id = owner.id
        validate_reviewer(db, data.reviewer_id)
        path = git.repository_path(data.repository_path, settings.repository_roots)
        if server_mode:
            common_dir = git.common_git_directory(path)
            # The lock covers both the lookup and insert, including requests served by other processes.
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            for registered_path in db.scalars(select(Project.repository_path)):
                registered = Path(registered_path).resolve()
                if git.same_directory(registered, path):
                    raise HTTPException(409, "此工作副本已分配给项目。")
                if registered.is_dir():
                    try:
                        registered_git_dir = git.common_git_directory(registered)
                    except git.RepositoryError:
                        continue
                    if git.same_directory(registered_git_dir, common_dir):
                        raise HTTPException(409, "此工作副本与已分配的项目共享 Git 元数据，请使用独立的仓库副本。")
        project = Project(name=data.name.strip(), description=data.description.strip(),
                          repository_path=str(path), owner_id=owner_id, reviewer_id=data.reviewer_id,
                          created_at=timestamp())
        db.add(project)
        db.flush()
        set_member(db, project.id, owner_id, "maintainer")
        if project.reviewer_id is not None:
            set_member(db, project.id, project.reviewer_id, "collaborator", replace=False)
        db.commit()
        return project_json(project, user, project_memberships(db, [project])[project.id])

    @app.get("/api/projects/{project_id}")
    def get_project(project=Depends(project_access), user=Depends(current_user), db=Depends(db_session)):
        return project_json(project, user, project_memberships(db, [project])[project.id])

    @app.patch("/api/projects/{project_id}")
    def update_project(project_id: int, data: ProjectUpdate, user=Depends(current_user), db=Depends(db_session)):
        if server_mode and user.role != "admin":
            raise HTTPException(403, "只有系统管理员可以调整服务器项目分配。")
        project = project_maintainer(project_access(project_id, user, db), user, db)
        if not data.name.strip():
            raise HTTPException(422, "项目名称不能为空。")
        if "reviewer_id" in data.model_fields_set and project.reviewer_id != data.reviewer_id:
            validate_reviewer(db, data.reviewer_id)
            if project.reviewer_id is not None and project.reviewer_id != project.owner_id:
                previous = db.get(ProjectMember, (project.id, project.reviewer_id))
                if previous is not None and previous.access_level == "collaborator":
                    db.delete(previous)
            project.reviewer_id = data.reviewer_id
            if project.reviewer_id is not None:
                set_member(db, project.id, project.reviewer_id, "collaborator", replace=False)
        project.name = data.name.strip()
        project.description = data.description.strip()
        db.commit()
        return project_json(project, user, project_memberships(db, [project])[project.id])

    @app.get("/api/projects/{project_id}/members")
    def list_members(project=Depends(project_access), db=Depends(db_session)):
        members = project_memberships(db, [project])[project.id]
        return [user_json(row) | {"access_level": members[row.id], "is_owner": row.id == project.owner_id}
                for row in db.scalars(select(User).where(User.id.in_(members)).order_by(User.id))]

    @app.put("/api/projects/{project_id}/members")
    def put_member(data: MemberInput, project=Depends(project_maintainer), db=Depends(db_session)):
        row = db.get(User, data.user_id)
        if row is None:
            raise HTTPException(404, "账号不存在。")
        set_member(db, project.id, row.id, data.access_level)
        db.commit()
        return user_json(row) | {"access_level": data.access_level, "is_owner": row.id == project.owner_id}

    @app.delete("/api/projects/{project_id}/members/{user_id}", status_code=204)
    def delete_member(user_id: int, project=Depends(project_maintainer), db=Depends(db_session)):
        if user_id == project.owner_id:
            raise HTTPException(422, "不能移除项目所有者。")
        member = db.get(ProjectMember, (project.id, user_id))
        if member is not None:
            db.delete(member)
        if project.reviewer_id == user_id:
            project.reviewer_id = None
        db.commit()

    @app.get("/api/projects/{project_id}/refs")
    def list_refs(path=Depends(project_repository)):
        return git.refs(path)

    @app.get("/api/projects/{project_id}/commits")
    def commits(revision: str = "HEAD", offset: int = Query(0, ge=0, le=100000),
                limit: int = Query(20, ge=1, le=50), path=Depends(project_repository)):
        return git.history(path, revision, offset, limit)

    @app.get("/api/projects/{project_id}/commits/{revision}")
    def get_commit_detail(revision: str, path=Depends(project_repository)):
        return git.commit_detail(path, revision)

    @app.get("/api/projects/{project_id}/git/status")
    def get_git_status(path=Depends(project_repository)):
        return git.worktree_status(path)

    @app.get("/api/projects/{project_id}/git/diff")
    def get_git_diff(file: str, staged: bool = False, path=Depends(project_repository)):
        return git.worktree_diff(path, file, staged=staged)

    @app.post("/api/projects/{project_id}/git/branches", status_code=201)
    def new_feature_branch(data: GitBranchInput, _=Depends(project_git_writer), path=Depends(project_repository)):
        return git.create_branch(path, data.name)

    @app.post("/api/projects/{project_id}/git/fetch")
    def fetch_git_origin(_=Depends(project_git_writer), path=Depends(project_repository)):
        if not server_mode:
            raise HTTPException(403, "同步远端分支仅在服务器模式可用。")
        return git.fetch_origin(path)

    @app.post("/api/projects/{project_id}/git/stage")
    def stage_git_files(data: GitStageInput, _=Depends(project_git_writer), path=Depends(project_repository)):
        return git.stage_files(path, data.files, all_changes=data.all)

    @app.post("/api/projects/{project_id}/git/unstage")
    def unstage_git_files(data: GitStageInput, _=Depends(project_git_writer), path=Depends(project_repository)):
        return git.unstage_files(path, data.files, all_changes=data.all)

    @app.post("/api/projects/{project_id}/git/commit", status_code=201)
    def commit_git_changes(data: GitCommitInput, user=Depends(project_git_writer), path=Depends(project_repository)):
        identity = (user.username, f"impacttrace-user-{user.id}@users.noreply.invalid") if server_mode else None
        return git.create_commit(path, data.message, identity=identity)

    @app.get("/api/projects/{project_id}/files")
    def files(revision: str, limit: int = Query(1000, ge=1, le=5000), path=Depends(project_repository)):
        return git.tree(path, revision, limit=limit)

    @app.get("/api/projects/{project_id}/source")
    def read_source(revision: str, file: str, path=Depends(project_repository)):
        return git.source(path, revision, file)

    @app.get("/api/projects/{project_id}/source/pdf")
    def read_pdf(revision: str, file: str, path=Depends(project_repository)):
        return Response(
            git.pdf_content(path, revision, file),
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="preview.pdf"'},
        )

    @app.get("/api/projects/{project_id}/overview")
    def get_overview(revision: str = "HEAD", project=Depends(project_access),
                     path=Depends(project_repository), db=Depends(db_session)):
        resolved = "WORKTREE" if revision == "WORKTREE" else git.resolve_revision(path, revision)
        if resolved != "WORKTREE":
            cached = db.scalar(
                select(RepoOverview)
                .where(RepoOverview.project_id == project.id, RepoOverview.revision == resolved)
                .order_by(RepoOverview.id.desc())
            )
            if cached:
                return json.loads(cached.overview_json)

        lang, profile, snap = repo_analyzer.load_snapshot(path, resolved)
        overview, _, _ = repo_analyzer.build_plain_overview(project.name, lang, profile, snap)
        if resolved != "WORKTREE":
            db.add(RepoOverview(
                project_id=project.id, revision=resolved, language=lang,
                source_mode="heuristic", model_name="",
                overview_json=json.dumps(overview, ensure_ascii=False),
                created_at=timestamp(),
            ))
            db.commit()
        return overview

    @app.get("/api/projects/{project_id}/topology")
    def get_topology(revision: str = "HEAD", project=Depends(project_access),
                     path=Depends(project_repository), db=Depends(db_session)):
        resolved = "WORKTREE" if revision == "WORKTREE" else git.resolve_revision(path, revision)
        query = select(RepoTopologyCache).where(
            RepoTopologyCache.project_id == project.id, RepoTopologyCache.revision == resolved,
        )
        cached = db.scalar(query) if resolved != "WORKTREE" else None
        if cached is not None:
            topology = json.loads(cached.topology_json)
        else:
            topology = topology_builder.build_topology(path, project.name, resolved)
            if resolved != "WORKTREE":
                values = dict(project_id=project.id, revision=resolved, created_at=timestamp(),
                              topology_json=json.dumps(topology, ensure_ascii=False))
                if db.bind.dialect.name == "sqlite":
                    db.execute(sqlite_insert(RepoTopologyCache).values(**values).on_conflict_do_nothing(
                        index_elements=(RepoTopologyCache.project_id, RepoTopologyCache.revision),
                    ))
                    db.commit()
                else:
                    db.add(RepoTopologyCache(**values))
                    try:
                        db.commit()
                    except IntegrityError:
                        db.rollback()
                        if db.scalar(query) is None:
                            raise
        notes = [dict(row) for row in db.execute(
            select(MaintenanceNote.target_type, MaintenanceNote.target_key, MaintenanceNote.file_path)
            .where(MaintenanceNote.project_id == project.id, MaintenanceNote.resolved == 0)
        ).mappings()]
        return topology_builder.overlay_note_counts(topology | {"repoName": project.name}, notes)

    @app.post("/api/projects/{project_id}/overview/generate")
    def generate_overview(data: OverviewGenerateInput, project=Depends(project_access),
                          path=Depends(project_repository), db=Depends(db_session)):
        resolved = "WORKTREE" if data.revision == "WORKTREE" else git.resolve_revision(path, data.revision)
        lang, profile, snap = repo_analyzer.load_snapshot(path, resolved)
        overview, valid_paths, llm_pack = repo_analyzer.build_plain_overview(project.name, lang, profile, snap)
        source_mode, model_name = "heuristic", ""
        if data.use_llm:
            cfg = llm_service.get_llm_config(db, settings)
            overview = llm_service.generate_overview_with_llm(cfg, llm_pack, valid_paths, overview)
            source_mode, model_name = "llm", cfg["model"]

        if resolved != "WORKTREE":
            existing = db.scalar(
                select(RepoOverview)
                .where(RepoOverview.project_id == project.id, RepoOverview.revision == resolved)
                .order_by(RepoOverview.id.desc())
            )
            if existing:
                existing.source_mode = source_mode
                existing.model_name = model_name
                existing.overview_json = json.dumps(overview, ensure_ascii=False)
                existing.created_at = timestamp()
            else:
                db.add(RepoOverview(
                    project_id=project.id, revision=resolved, language=lang,
                    source_mode=source_mode, model_name=model_name,
                    overview_json=json.dumps(overview, ensure_ascii=False),
                    created_at=timestamp(),
                ))
            db.commit()
        return overview

    def review_stats(db, task_ids):
        """批量取每个任务的审阅条数与最新结论，列表和导出共用。"""
        if not task_ids:
            return {}, {}
        counts = dict(db.execute(
            select(ReviewRecord.task_id, func.count(ReviewRecord.id))
            .where(ReviewRecord.task_id.in_(task_ids))
            .group_by(ReviewRecord.task_id)
        ).all())
        latest = {}
        for rev in db.scalars(
            select(ReviewRecord).where(ReviewRecord.task_id.in_(task_ids)).order_by(ReviewRecord.id.desc())
        ):
            latest.setdefault(rev.task_id, rev.verdict)
        return counts, latest

    @app.get("/api/projects/{project_id}/analyses")
    def list_analyses(project=Depends(project_access), db=Depends(db_session)):
        tasks = list(db.scalars(
            select(AnalysisTask).where(AnalysisTask.project_id == project.id).order_by(AnalysisTask.id.desc())
        ))
        counts, latest_verdict = review_stats(db, [t.id for t in tasks])
        return [task_summary_json(t, counts.get(t.id, 0), latest_verdict.get(t.id)) for t in tasks]

    def export_row(task: AnalysisTask, users_by_id: dict[int, User], counts, verdicts) -> dict:
        data = json.loads(task.result_json)
        author = users_by_id.get(task.created_by)
        return {
            "id": task.id,
            "title": task.title,
            "task_type": task.task_type,
            "status": task.status,
            "llm_status": task.llm_status,
            "creator": author.username if author else f"user-{task.created_by}",
            "base_sha": task.base_sha,
            "head_sha": task.head_sha,
            "diagnostics": data.get("diagnostics", {}),
            "headline": data.get("plainSummary", {}).get("headline", ""),
            "review_count": counts.get(task.id, 0),
            "latest_verdict": verdicts.get(task.id),
            "created_at": task.created_at,
        }

    @app.get("/api/projects/{project_id}/analyses/export")
    def export_analyses(start: str = "", end: str = "", project=Depends(project_access),
                        db=Depends(db_session)):
        created_at = AnalysisTask.created_at
        try:
            first, last = exporter.parse_day_bounds(start, end)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        query = select(AnalysisTask).where(AnalysisTask.project_id == project.id)
        if first is not None:
            query = query.where(created_at >= first)
        if last is not None:
            query = query.where(created_at <= last)
        tasks = list(db.scalars(query.order_by(AnalysisTask.id.desc())))
        counts, verdicts = review_stats(db, [t.id for t in tasks])
        users_by_id = {u.id: u for u in db.scalars(select(User))}
        markdown = exporter.render_markdown(
            project.name,
            [export_row(t, users_by_id, counts, verdicts) for t in tasks],
            start=start.strip(), end=end.strip(), generated_at=timestamp(),
        )
        return Response(
            markdown,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{exporter.export_filename(timestamp())}"'},
        )

    @app.post("/api/projects/{project_id}/analyses", status_code=201)
    def create_analysis(data: AnalysisInput, project=Depends(project_access),
                        user=Depends(project_contributor), path=Depends(project_repository), db=Depends(db_session)):
        if not data.title.strip():
            raise HTTPException(422, "请填写变更说明或任务标题。")
        if data.task_type == "ai_change" and not data.user_prompt.strip():
            raise HTTPException(422, "记录 AI 修改任务时，请填写当时提出的修改要求。")
        base_ref, head_ref = data.base_ref.strip(), data.head_ref.strip()
        base, head = base_ref, head_ref
        pr_files, base_tip = None, None
        if data.task_type == "pull_request":
            if not {"base_ref", "head_ref"} <= data.model_fields_set:
                raise HTTPException(422, "请选择 Pull Request 的目标和来源版本。")
            base, head, base_tip = git.pull_request_revisions(path, base_ref, head_ref)
            pr_files = git.pull_request_files(path, base, head)
            if not pr_files:
                raise HTTPException(422, "来源版本相对于共同祖先没有文件改动。")
        use_llm = data.use_llm and pr_files is None
        cfg = llm_service.get_llm_config(db, settings) if use_llm else None
        result = repo_analyzer.analyze_change(
            path, project.name, base, head,
            user_prompt=data.user_prompt.strip(), llm_cfg=cfg, use_llm=use_llm,
            pull_request_files=pr_files,
        )
        if base_tip is not None:
            result["baseTipSha"] = base_tip
        task = AnalysisTask(
            project_id=project.id,
            created_by=user.id,
            task_type=data.task_type,
            title=data.title.strip(),
            user_prompt=data.user_prompt.strip(),
            raw_log=data.raw_log.strip(),
            base_ref=base_ref,
            head_ref=head_ref,
            base_sha=result["baseSha"],
            head_sha=result["headSha"],
            status=result["status"],
            llm_status=result["llmStatus"],
            result_json=json.dumps(result, ensure_ascii=False),
            created_at=timestamp(),
        )
        db.add(task)
        db.commit()
        return task_detail_json(task, [])

    @app.get("/api/projects/{project_id}/analyses/{task_id}")
    def get_analysis(task_id: int, project=Depends(project_access), db=Depends(db_session)):
        task = db.get(AnalysisTask, task_id)
        if not task or task.project_id != project.id:
            raise HTTPException(404, "审阅记录不存在。")
        rows = list(db.scalars(
            select(ReviewRecord).where(ReviewRecord.task_id == task.id).order_by(ReviewRecord.id.desc())
        ))
        users_map = {u.id: u for u in db.scalars(select(User))} if rows else {}
        return task_detail_json(task, [review_json(r, users_map) for r in rows])

    @app.post("/api/projects/{project_id}/analyses/{task_id}/explain")
    def explain_analysis(task_id: int, project=Depends(project_access),
                         _=Depends(project_contributor), path=Depends(project_repository), db=Depends(db_session)):
        task = db.get(AnalysisTask, task_id)
        if not task or task.project_id != project.id:
            raise HTTPException(404, "审阅记录不存在。")
        cfg = llm_service.get_llm_config(db, settings)
        existing = json.loads(task.result_json) if task.task_type == "pull_request" else None
        updated = repo_analyzer.analyze_change(
            path, project.name, task.base_sha, task.head_sha,
            user_prompt=task.user_prompt, llm_cfg=cfg, use_llm=True,
            pull_request_files=existing["fileChanges"] if existing is not None else None,
        )
        if existing is not None:
            updated["baseTipSha"] = existing["baseTipSha"]
        if updated["llmStatus"] == "not_configured":
            raise llm_service.LLMError("尚未配置 API Key，请先在右上角「AI 模型设置」中填入密钥。")
        if updated["llmStatus"] == "failed":
            raise llm_service.LLMError(updated["plainSummary"].get("llmError") or "AI 解读生成未完成。")
        task.llm_status = updated["llmStatus"]
        task.status = updated["status"]
        task.result_json = json.dumps(updated, ensure_ascii=False)
        db.commit()
        rows = list(db.scalars(
            select(ReviewRecord).where(ReviewRecord.task_id == task.id).order_by(ReviewRecord.id.desc())
        ))
        users_map = {u.id: u for u in db.scalars(select(User))} if rows else {}
        return task_detail_json(task, [review_json(r, users_map) for r in rows])

    @app.post("/api/projects/{project_id}/analyses/{task_id}/reviews", status_code=201)
    def create_review(task_id: int, data: ReviewInput, project=Depends(project_access),
                      user=Depends(project_contributor), db=Depends(db_session)):
        task = db.get(AnalysisTask, task_id)
        if not task or task.project_id != project.id:
            raise HTTPException(404, "审阅记录不存在。")
        if task.task_type == "pull_request" and task.created_by == user.id:
            members = project_memberships(db, [project])[project.id]
            collab_count = sum(access in CONTRIBUTOR_ACCESS for access in members.values())
            if collab_count >= 2:
                raise HTTPException(403, "多人协作仓库中，请由其他成员审阅你发起的合并请求。")
        if not data.comment.strip():
            raise HTTPException(422, "请填写具体的审阅意见。")
        if data.test_status != "not_run" and not data.test_notes.strip():
            raise HTTPException(422, "记录测试结果时，请补充验证步骤或结果说明。")
        record = ReviewRecord(
            task_id=task.id,
            author_id=user.id,
            verdict=data.verdict,
            comment=data.comment.strip(),
            test_status=data.test_status,
            test_notes=data.test_notes.strip(),
            created_at=timestamp(),
        )
        db.add(record)
        db.commit()
        return review_json(record, {user.id: user})

    @app.get("/api/projects/{project_id}/notes")
    def list_notes(project=Depends(project_access), db=Depends(db_session)):
        rows = list(db.scalars(
            select(MaintenanceNote).where(MaintenanceNote.project_id == project.id).order_by(MaintenanceNote.id.desc())
        ))
        users_map = {u.id: u for u in db.scalars(select(User))} if rows else {}
        return [note_json(r, users_map) for r in rows]

    def note_file_path(value):
        path = value.strip().replace("\\", "/")
        if path and (PureWindowsPath(path).drive or path.startswith("/") or "\0" in path
                     or any(part in ("", ".", "..", ".git") for part in path.lower().split("/"))):
            raise HTTPException(422, "请填写仓库内的相对文件路径。")
        return path

    def validate_note_task(db, project, task_id):
        if task_id is not None:
            task = db.get(AnalysisTask, task_id)
            if task is None or task.project_id != project.id:
                raise HTTPException(404, "审阅记录不存在。")

    @app.post("/api/projects/{project_id}/notes", status_code=201)
    def create_note(data: NoteInput, project=Depends(project_access),
                    user=Depends(project_contributor), db=Depends(db_session)):
        if not data.title.strip() or not data.content.strip():
            raise HTTPException(422, "便签标题与内容不能为空。")
        validate_note_task(db, project, data.task_id)
        note = MaintenanceNote(
            project_id=project.id,
            author_id=user.id,
            target_type=data.target_type,
            target_key=data.target_key.strip(),
            target_label=data.target_label.strip(),
            kind=data.kind,
            title=data.title.strip(),
            content=data.content.strip(),
            file_path=note_file_path(data.file_path),
            line_number=data.line_number,
            task_id=data.task_id,
            resolved=0,
            created_at=timestamp(),
        )
        db.add(note)
        db.commit()
        return note_json(note, {user.id: user})

    @app.patch("/api/projects/{project_id}/notes/{note_id}")
    def update_note(note_id: int, data: NoteUpdate, project=Depends(project_access),
                    _=Depends(project_contributor), db=Depends(db_session)):
        note = db.get(MaintenanceNote, note_id)
        if not note or note.project_id != project.id:
            raise HTTPException(404, "维护便签不存在。")
        if data.resolved is not None:
            note.resolved = int(data.resolved)
        if data.file_path is not None:
            note.file_path = note_file_path(data.file_path)
        if data.line_number is not None:
            note.line_number = data.line_number
        if "task_id" in data.model_fields_set:
            validate_note_task(db, project, data.task_id)
            note.task_id = data.task_id
        db.commit()
        users_map = {u.id: u for u in db.scalars(select(User).where(User.id == note.author_id))}
        return note_json(note, users_map)

    @app.delete("/api/projects/{project_id}/notes/{note_id}", status_code=204)
    def delete_note(note_id: int, project=Depends(project_access),
                    _=Depends(project_contributor), db=Depends(db_session)):
        note = db.get(MaintenanceNote, note_id)
        if not note or note.project_id != project.id:
            raise HTTPException(404, "维护便签不存在。")
        db.delete(note)
        db.commit()

    def active_note_summaries(db, project_id: int):
        return [
            {"title": n.title, "content": n.content, "target_label": n.target_label}
            for n in db.scalars(
                select(MaintenanceNote).where(MaintenanceNote.project_id == project_id, MaintenanceNote.resolved == 0)
            )
        ]

    def owned_chat_thread(db, project_id: int, user_id: int, thread_id: int) -> ChatThread:
        thread = db.get(ChatThread, thread_id)
        if not thread or thread.project_id != project_id or thread.user_id != user_id:
            raise HTTPException(404, "对话不存在或无权访问。")
        return thread

    def thread_messages(db, thread_id: int) -> list[ChatMessage]:
        return list(db.scalars(
            select(ChatMessage)
            .where(ChatMessage.thread_id == thread_id)
            .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
        ))

    @app.post("/api/projects/{project_id}/ask")
    def ask_repo(data: AskInput, project=Depends(project_access),
                 path=Depends(project_repository), db=Depends(db_session)):
        if not data.question.strip():
            raise HTTPException(422, "请输入你想了解的问题。")
        active_notes = active_note_summaries(db, project.id)
        cfg = llm_service.get_llm_config(db, settings)
        return repo_analyzer.ask_repository(
            path, project.name, data.question.strip(), revision=data.revision.strip(),
            target_path=data.target_path.strip(), target_line=data.target_line,
            target_label=data.target_label.strip(), notes=active_notes, llm_cfg=cfg,
        )

    @app.get("/api/projects/{project_id}/chats")
    def list_project_chats(project=Depends(project_access), user=Depends(current_user), db=Depends(db_session)):
        threads = list(db.scalars(
            select(ChatThread)
            .where(ChatThread.project_id == project.id, ChatThread.user_id == user.id)
            .order_by(ChatThread.updated_at.desc(), ChatThread.id.desc())
        ))
        counts: dict[int, int] = {}
        if threads:
            rows = db.execute(
                select(ChatMessage.thread_id, func.count(ChatMessage.id))
                .where(ChatMessage.thread_id.in_([t.id for t in threads]))
                .group_by(ChatMessage.thread_id)
            ).all()
            counts = {int(tid): int(cnt) for tid, cnt in rows}
        active = None
        if threads:
            first = threads[0]
            msgs = thread_messages(db, first.id)
            active = {**chat_thread_json(first, len(msgs)), "messages": [chat_message_json(m) for m in msgs]}
        return {
            "threads": [chat_thread_json(t, counts.get(t.id, 0)) for t in threads],
            "active_thread": active,
        }

    @app.post("/api/projects/{project_id}/chats", status_code=201)
    def create_project_chat(data: ChatThreadInput, project=Depends(project_access),
                            user=Depends(current_user), db=Depends(db_session)):
        now = timestamp()
        thread = ChatThread(
            project_id=project.id, user_id=user.id,
            title=data.title.strip() or "新对话", created_at=now, updated_at=now,
        )
        db.add(thread)
        db.commit()
        db.refresh(thread)
        return {**chat_thread_json(thread, 0), "messages": []}

    @app.get("/api/projects/{project_id}/chats/{thread_id}")
    def get_project_chat(thread_id: int, project=Depends(project_access),
                         user=Depends(current_user), db=Depends(db_session)):
        thread = owned_chat_thread(db, project.id, user.id, thread_id)
        msgs = thread_messages(db, thread.id)
        return {**chat_thread_json(thread, len(msgs)), "messages": [chat_message_json(m) for m in msgs]}

    @app.delete("/api/projects/{project_id}/chats/{thread_id}", status_code=204)
    def delete_project_chat(thread_id: int, project=Depends(project_access),
                            user=Depends(current_user), db=Depends(db_session)):
        thread = owned_chat_thread(db, project.id, user.id, thread_id)
        db.execute(delete(ChatMessage).where(ChatMessage.thread_id == thread.id))
        db.delete(thread)
        db.commit()

    @app.post("/api/projects/{project_id}/chats/messages")
    def send_project_chat_message(data: ChatMessageInput, project=Depends(project_access),
                                  user=Depends(current_user), path=Depends(project_repository),
                                  db=Depends(db_session)):
        question = data.question.strip()
        if not question:
            raise HTTPException(422, "请输入你想了解的问题。")
        thread = owned_chat_thread(db, project.id, user.id, data.thread_id) if data.thread_id is not None else None
        prior_msgs = thread_messages(db, thread.id) if thread is not None else []
        history = [{"role": m.role, "content": m.content} for m in prior_msgs[-6:]]
        cfg = llm_service.get_llm_config(db, settings)
        active_notes = active_note_summaries(db, project.id)
        target_label = data.target_label.strip()
        target_path = data.target_path.strip()
        revision = data.revision.strip() or "HEAD"
        # Run repository/LLM work before any DB writes so SQLite holds no write lock while budget reserves quota.
        answer = repo_analyzer.ask_repository(
            path, project.name, question, revision=revision,
            target_path=target_path, target_line=data.target_line,
            target_label=target_label, notes=active_notes,
            llm_cfg=cfg, history=history,
        )
        now = timestamp()
        if thread is None:
            thread = ChatThread(
                project_id=project.id, user_id=user.id, title=question[:36], created_at=now, updated_at=now,
            )
            db.add(thread)
            db.flush()
        elif not prior_msgs and thread.title in ("默认对话", "新对话"):
            thread.title = question[:36]
        user_meta = {
            "targetLabel": target_label, "targetPath": target_path,
            "targetLine": data.target_line, "revision": revision,
        }
        assistant_meta = {
            "mode": answer.get("mode", "heuristic"),
            "model": answer.get("model", ""),
            "keyPoints": answer.get("keyPoints", []),
            "anchors": answer.get("anchors", []),
            "targetLabel": target_label,
            "revision": revision,
        }
        user_msg = ChatMessage(
            thread_id=thread.id, role="user", content=question,
            meta_json=json.dumps(user_meta, ensure_ascii=False), created_at=now,
        )
        assistant_msg = ChatMessage(
            thread_id=thread.id, role="assistant", content=answer.get("answer", ""),
            meta_json=json.dumps(assistant_meta, ensure_ascii=False), created_at=now,
        )
        thread.updated_at = now
        db.add_all([user_msg, assistant_msg])
        db.commit()
        db.refresh(thread)
        db.refresh(user_msg)
        db.refresh(assistant_msg)
        return {
            "thread": chat_thread_json(thread, len(prior_msgs) + 2),
            "user_message": chat_message_json(user_msg),
            "assistant_message": chat_message_json(assistant_msg),
        }

    if settings.frontend_dist.is_dir():
        app.mount("/assets", StaticFiles(directory=settings.frontend_dist / "assets"), name="assets")

        @app.get("/")
        def index():
            return FileResponse(
                settings.frontend_dist / "index.html",
                headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
            )

    return app
