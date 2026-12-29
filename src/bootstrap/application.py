"""PanWatch 的 ASGI 应用装配根。

这里是进程启动时唯一创建 :class:`fastapi.FastAPI` 实例的位置。它只连接
HTTP 中间件、认证依赖和各模块 router；具体业务规则仍由 ``modules`` 与
``platform`` 承担，避免把应用入口演变成新的通用业务层。
"""

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

from src.modules.administration.api import (
    auth,
    channels,
    datasources,
    health,
    logs,
    mcp,
    onboarding,
    pats,
    providers,
    settings,
)
from src.modules.administration.api.auth import get_current_user
from src.modules.administration.api.settings import get_app_version
from src.modules.notifications import api as notifications_api
from src.modules.assistant import api as assistant_api
from src.modules.assistant.task_runner import assistant_task_runner
from src.modules.assistant.export_jobs import context_export_runner
from src.modules.automation.api import agents, suggestions, templates
from src.modules.market.api import (
    discovery,
    klines,
    market,
    markets,
    news,
    price_alerts,
    quotes,
    stocks,
)
from src.modules.mobile import api as mobile_api
from src.modules.paper_trading.api import paper_trading
from src.modules.portfolio.api import accounts, dashboard, history, source_imports
from src.modules.research.api import (
    context,
    evaluations,
    insights,
    recommendations,
)
from src.modules.strategy.api import factors
from src.platform.markets.scope import MarketScopeError
from src.web.errors import api_error
from src.web.response import ResponseWrapperMiddleware

app = FastAPI(
    title="PanWatch API",
    version="0.1.0",
    redirect_slashes=False,  # 避免重定向丢失 Authorization header
)

app.add_middleware(ResponseWrapperMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 认证路由（无需登录）
app.include_router(auth.router, prefix="/api/auth", tags=["auth"])
app.include_router(
    mobile_api.create_router(
        get_current_user=get_current_user,
        get_password_hash=auth.get_password_hash,
        get_stored_username=auth.get_stored_username,
        verify_login_credentials=auth.verify_login_credentials,
        get_app_version=get_app_version,
        get_avatar_data_url=settings.avatar_data_url,
        get_portfolio_summary=lambda db: accounts.get_portfolio_summary(db=db),
        get_base_portfolio_summary=lambda db: accounts.get_portfolio_summary(db=db, valuation="base"),
        load_positions_without_quotes=lambda db, account_id: accounts.get_portfolio_summary(
            account_id=account_id, include_quotes=False, db=db,
        ),
        read_agent_health=lambda db: agents.agents_health(include_internal=False, db=db),
        aggregate_klines=klines._aggregate_klines,
    ),
    prefix="/api/mobile/v1",
    tags=["mobile"],
)
# 市场指数（公共数据，无需登录）
app.include_router(market.router, prefix="/api/market", tags=["market"])

# 需要登录的路由
protected = [Depends(get_current_user)]


def require_management_session(user=Depends(get_current_user)) -> None:
    if user is None:
        raise api_error(401, "auth_required", "请先初始化密码并登录")


@app.exception_handler(MarketScopeError)
async def market_scope_error(_request: Request, exc: MarketScopeError):
    return JSONResponse(
        status_code=exc.status_code, content={"detail": {"code": exc.code, "message": exc.message}},
    )


app.include_router(markets.router, prefix="/api/markets", tags=["markets"],
                   dependencies=[Depends(require_management_session)])
app.include_router(onboarding.router, prefix="/api/onboarding", tags=["onboarding"], dependencies=protected)
app.include_router(
    stocks.router, prefix="/api/stocks", tags=["stocks"], dependencies=protected
)
app.include_router(
    quotes.router, prefix="/api/quotes", tags=["quotes"], dependencies=protected
)
app.include_router(
    klines.router, prefix="/api/klines", tags=["klines"], dependencies=protected
)
app.include_router(
    insights.router, prefix="/api/insights", tags=["insights"], dependencies=protected
)
app.include_router(
    accounts.router, prefix="/api", tags=["accounts"], dependencies=protected
)
app.include_router(accounts.private_router, prefix="/api", tags=["accounts"],
                   dependencies=[Depends(require_management_session)])
app.include_router(
    source_imports.create_router(get_current_user=get_current_user, get_jwt_secret=auth.get_jwt_secret),
    prefix="/api/source-imports",
    tags=["source-imports"],
)
app.include_router(
    agents.router, prefix="/api/agents", tags=["agents"], dependencies=protected
)
app.include_router(
    providers.router,
    prefix="/api/providers",
    tags=["providers"],
    dependencies=protected,
)
app.include_router(
    channels.router, prefix="/api/channels", tags=["channels"], dependencies=protected
)
app.include_router(
    datasources.router,
    prefix="/api/datasources",
    tags=["datasources"],
    dependencies=protected,
)
app.include_router(
    settings.router, prefix="/api/settings", tags=["settings"], dependencies=protected
)
app.include_router(
    logs.router, prefix="/api/logs", tags=["logs"], dependencies=protected
)
app.include_router(
    history.router, prefix="/api", tags=["history"], dependencies=protected
)
app.include_router(
    context.router, prefix="/api", tags=["context"], dependencies=protected
)
app.include_router(
    evaluations.router,
    prefix="/api/evaluations",
    tags=["evaluations"],
    dependencies=protected,
)
app.include_router(
    news.router, prefix="/api/news", tags=["news"], dependencies=protected
)
app.include_router(
    suggestions.router,
    prefix="/api/suggestions",
    tags=["suggestions"],
    dependencies=protected,
)
app.include_router(
    templates.router,
    prefix="/api/templates",
    tags=["templates"],
    dependencies=protected,
)

app.include_router(
    discovery.router,
    prefix="/api/discovery",
    tags=["discovery"],
    dependencies=protected,
)
app.include_router(
    price_alerts.router,
    prefix="/api/price-alerts",
    tags=["price-alerts"],
    dependencies=protected,
)
app.include_router(
    recommendations.router,
    prefix="/api/recommendations",
    tags=["recommendations"],
    dependencies=protected,
)
app.include_router(
    dashboard.router,
    prefix="/api/dashboard",
    tags=["dashboard"],
    dependencies=protected,
)
app.include_router(
    factors.router,
    prefix="/api/factors",
    tags=["factors"],
    dependencies=protected,
)
app.include_router(
    health.router,
    prefix="/api/health",
    tags=["health"],
    dependencies=protected,
)
app.include_router(
    paper_trading.router,
    prefix="/api/paper-trading",
    tags=["paper-trading"],
    dependencies=protected,
)
app.include_router(
    assistant_api.router,
    prefix="/api/assistant",
    tags=["assistant"],
    dependencies=protected,
)


app.include_router(notifications_api.router, prefix="/api/notifications", tags=["notifications"], dependencies=protected)

app.router.on_startup.append(assistant_task_runner.recover_pending)
app.router.on_startup.append(context_export_runner.recover_pending)
app.router.on_shutdown.append(context_export_runner.shutdown)
# PAT 管理(需登录):创建/列出/吊销 MCP 用的个人访问令牌
app.include_router(
    pats.router, prefix="/api/pats", tags=["pats"], dependencies=protected
)
# MCP Server:挂在顶层 /mcp(不在 /api/ 下,绕开响应包装中间件保证 JSON-RPC 原样),
# 自带 PAT 鉴权,不走登录 JWT
app.include_router(mcp.router, prefix="/mcp", tags=["mcp"])


@app.get("/.well-known/oauth-protected-resource", include_in_schema=False)
@app.get(
    "/.well-known/oauth-protected-resource/{_resource_path:path}",
    include_in_schema=False,
)
def oauth_protected_resource_metadata(request: Request, _resource_path: str = ""):
    """RFC 9728 元数据:MCP 客户端握手前会探测此端点决定鉴权方式。

    PanWatch 用静态 PAT(无 OAuth server),返回 authorization_servers=[] +
    bearer_methods_supported=["header"],告诉客户端直接用 Authorization Bearer。
    即便不用 OAuth 此端点也必须存在,否则客户端拿到 404 会因 schema 不匹配报错。
    """
    base = str(request.base_url).rstrip("/")
    return {
        "resource": f"{base}/mcp",
        "authorization_servers": [],
        "bearer_methods_supported": ["header"],
    }


@app.get("/api/health")
async def health():
    return {"status": "ok"}


@app.get("/api/version")
async def version():
    """获取应用版本号（公开接口）"""
    return {"version": get_app_version()}


# Capture the native context at the assembly root. The server entrypoint can
# be imported as __mp_main__ and server in one reload worker; capturing the
# mutable router context there would nest two complete server startups.
application_lifespan = app.router.lifespan_context
