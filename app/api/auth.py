"""
认证 API 路由

处理用户注册、登录、获取当前用户信息、修改密码。
"""
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi import Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.user import User
from app.services.auth import (
    create_access_token,
    get_current_user,
    get_client_ip,
    validate_password,
    validate_username,
    rate_limit_allowed,
    rate_limit_record,
)
from app.log_utils import get_audit_logger
from app.config import settings
import logging


audit_logger = logging.getLogger("microcapsule.audit")


router = APIRouter(prefix="/api/auth", tags=["认证"])


# ---- 请求/响应模型 ----

class LoginRequest(BaseModel):
    username: str
    password: str


class RegisterRequest(BaseModel):
    username: str
    password: str
    display_name: str = ""
    role: str = "user"


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: dict
    require_password_change: bool = False


# ---- 路由 ----

@router.post("/register", response_model=TokenResponse)
def register(req: RegisterRequest, request: Request, db: Session = Depends(get_db)):
    """注册新用户（开放注册仅允许 user 角色）"""
    ip = get_client_ip(request)

    # 注册限流（按 IP），防止批量注册
    rate_key = f"register:{ip}"
    if not rate_limit_allowed(rate_key):
        raise HTTPException(status_code=429, detail="注册尝试过于频繁，请稍后再试")

    # 开放注册仅允许普通用户角色，developer/admin 需由管理员创建
    if req.role not in ("user",):
        rate_limit_record(rate_key)
        audit_logger.info(
            f"user={req.username} ip={ip} action=register result=failed "
            f"reason=invalid_role role={req.role}"
        )
        raise HTTPException(
            status_code=400,
            detail="开放注册仅支持普通用户角色，如需开发者权限请联系管理员",
        )

    username_err = validate_username(req.username)
    if username_err:
        rate_limit_record(rate_key)
        audit_logger.info(
            f"user={req.username} ip={ip} action=register result=failed "
            f"reason=invalid_username"
        )
        raise HTTPException(status_code=400, detail=username_err)

    password_err = validate_password(req.password)
    if password_err:
        rate_limit_record(rate_key)
        audit_logger.info(
            f"user={req.username} ip={ip} action=register result=failed "
            f"reason=invalid_password"
        )
        raise HTTPException(status_code=400, detail=password_err)

    existing = db.query(User).filter(User.username == req.username).first()
    if existing:
        rate_limit_record(rate_key)
        audit_logger.info(
            f"user={req.username} ip={ip} action=register result=failed "
            f"reason=username_exists"
        )
        raise HTTPException(status_code=400, detail="用户名已存在")

    user = User(
        username=req.username,
        role="user",
        display_name=req.display_name or req.username,
        password_changed=True,  # 自注册用户已自行设置密码
    )
    user.set_password(req.password)
    db.add(user)
    db.commit()
    db.refresh(user)
    rate_limit_record(rate_key, reset=True)

    audit_logger.info(
        f"user={req.username} ip={ip} action=register result=success "
        f"role={user.role}"
    )

    token = create_access_token(user)
    return TokenResponse(
        access_token=token,
        user=user.to_dict(),
        require_password_change=False,
    )


@router.post("/login", response_model=TokenResponse)
def login(req: LoginRequest, request: Request, db: Session = Depends(get_db)):
    """用户登录"""
    ip = get_client_ip(request)

    # 登录限流（按 IP+用户名），5 次失败锁定 5 分钟
    rate_key = f"login:{ip}:{req.username}"
    if not rate_limit_allowed(rate_key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="登录失败次数过多，请 5 分钟后再试",
        )

    user = db.query(User).filter(User.username == req.username).first()
    if not user or not user.verify_password(req.password):
        rate_limit_record(rate_key)
        audit_logger.info(
            f"user={req.username} ip={ip} action=login result=failed "
            f"reason=wrong_credentials"
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
        )

    rate_limit_record(rate_key, reset=True)
    audit_logger.info(
        f"user={req.username} ip={ip} action=login result=success "
        f"role={user.role}"
    )

    token = create_access_token(user)
    return TokenResponse(
        access_token=token,
        user=user.to_dict(),
        require_password_change=not user.password_changed,
    )


@router.get("/me")
def get_me(user: User = Depends(get_current_user)):
    """获取当前登录用户信息"""
    return {
        "user": user.to_dict(),
        "require_password_change": not user.password_changed,
    }


@router.post("/change-password")
def change_password(
    req: ChangePasswordRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """修改密码"""
    if not user.verify_password(req.old_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="原密码错误",
        )
    password_err = validate_password(req.new_password)
    if password_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=password_err,
        )
    user.set_password(req.new_password)
    user.password_changed = True
    user.password_version = (user.password_version or 1) + 1  # 旧 token 全部失效
    db.commit()
    # 密码修改后生成新 token
    token = create_access_token(user)
    return {
        "message": "密码修改成功",
        "access_token": token,
        "user": user.to_dict(),
    }
