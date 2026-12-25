from fastapi import FastAPI
from fastapi.responses import JSONResponse
from contextlib import asynccontextmanager
from core.settings import settings
from core.middleware import setup_middleware
from core.redis import check_redis_connection
from apps.auth.routes import router as auth_router
from apps.auth.service import auth_service
from apps.documents.routes import router as documents_router
from apps.chat.routes import router as chat_router
from apps.chat.llm import validate_api_config
from apps.chat.service import chat_service
from apps.documents.service import document_service
from apps.flashcards.routes import router as flashcards_router
from apps.flashcards.service import flashcard_service
from apps.quizzes.routes import router as quizzes_router
from apps.quizzes.service import quiz_service
from apps.progress.routes import router as progress_router
from apps.progress.service import progress_service
from apps.usage import service as usage_service
from apps.invites import service as invite_service
from apps.usage.routes import router as usage_router
from apps.admin.routes import router as admin_router
from apps.plans.routes import router as plans_router
from apps.plans import service as plan_service
from apps.notebook.routes import router as notebook_router
from apps.notebook import service as notebook_service
from apps.notebook.favorites_routes import router as favorites_router
from apps.notebook import favorites as favorites_service
from apps.notebook.ai_routes import router as notebook_ai_router
from apps.notebook import threads as notebook_threads
from apps.calendar.routes import router as calendar_router
from apps.calendar import service as calendar_service
from apps.mail.routes import router as mail_router
from apps.mail import assistant as mail_assistant
from apps.mail import findings as mail_findings
from apps.classroom.routes import router as classroom_router
from apps.classroom import service as classroom_service
from apps.tasks.routes import router as tasks_router
from apps.tasks import service as task_service
from apps.integrations.routes import router as integrations_router
from apps.integrations import service as integration_service
from apps.obsidian.routes import router as obsidian_router
from apps.obsidian import service as obsidian_service
from apps.workspaces.routes import router as workspaces_router
from apps.workspaces import service as workspace_service
import logging

logging.basicConfig(
    level=logging.INFO if settings.debug else logging.WARNING,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting application...")
    if not settings.jwt_secret_key:
        raise RuntimeError("JWT_SECRET_KEY is not set. Add it to your .env file.")
    validate_api_config()

    try:
        auth_service.ensure_indexes()
        chat_service.ensure_indexes()
        flashcard_service.ensure_indexes()
        quiz_service.ensure_indexes()
        progress_service.ensure_indexes()
        usage_service.ensure_indexes()
        invite_service.ensure_indexes()
        plan_service.ensure_indexes()
        notebook_service.ensure_indexes()
        favorites_service.ensure_indexes()
        notebook_threads.ensure_indexes()
        calendar_service.ensure_indexes()
        integration_service.ensure_indexes()
        classroom_service.ensure_indexes()
        task_service.ensure_indexes()
        mail_findings.ensure_indexes()
        mail_assistant.ensure_indexes()
        obsidian_service.ensure_indexes()
        workspace_service.ensure_indexes()
    except Exception as e:
        logger.error(f"Failed to create database indexes: {e}")

    try:
        document_service.ensure_vector_indexes()
    except Exception as e:
        logger.error(f"Failed to create vector search indexes: {e}")
    
    # Check Redis connection
    if not check_redis_connection():
        logger.warning("Redis connection failed - document upload features may not work")
    else:
        logger.info("Redis connection established")
    
    logger.info("Application started")
    yield
    logger.info("Shutting down application...")


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="RAG Dashboard API with JWT Authentication",
    lifespan=lifespan,
)

setup_middleware(app)

app.include_router(auth_router)
app.include_router(documents_router)
app.include_router(chat_router)
app.include_router(flashcards_router)
app.include_router(quizzes_router)
app.include_router(progress_router)
app.include_router(usage_router)
app.include_router(admin_router)
app.include_router(plans_router)
app.include_router(notebook_router)
app.include_router(favorites_router)
app.include_router(notebook_ai_router)
app.include_router(calendar_router)
app.include_router(integrations_router)
app.include_router(classroom_router)
app.include_router(tasks_router)
app.include_router(mail_router)
app.include_router(obsidian_router)
app.include_router(workspaces_router)


@app.get("/")
async def root():
    return {
        "name": settings.app_name,
        "version": settings.app_version,
        "status": "running",
    }


@app.get("/health")
async def health_check():
    return {"status": "healthy"}


@app.exception_handler(Exception)
async def global_exception_handler(request, exc):
    logger.error(f"Unhandled exception: {str(exc)}")
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error"},
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "manage:app",
        host=settings.host,
        port=settings.port,
        reload=settings.debug,
    )