from fastapi import APIRouter

from app.modules.admin.auth_router import router as auth_router
from app.modules.admin.management_router import router as admin_router
from app.modules.demo.router import router as demo_router
from app.modules.ops.router import metrics_router, router as ops_router


api_v1_router = APIRouter()
api_v1_router.include_router(ops_router, prefix="/ops", tags=["Operations"])
api_v1_router.include_router(metrics_router, prefix="/ops", tags=["Operations"])
api_v1_router.include_router(auth_router, tags=["Admin authentication"])
api_v1_router.include_router(admin_router, tags=["Admin management"])
api_v1_router.include_router(demo_router, tags=["Demo knowledge Q&A"])
