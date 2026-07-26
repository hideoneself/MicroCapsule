"""
认证 API 路由

处理用户注册、登录、获取当前用户信息、修改密码。
"""
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.user import User
from app.services.auth import (
    create_access_token,
    get_current_user,
)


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
def register(req: RegisterRequest, db: Session = Depends(get_db)):
    """注册新用户（开放注册仅允许 user 角色）"""
    # 开放注册仅允许普通用户角色，developer/admin 需由管理员创建
    if req.role not in ("user",):
        raise HTTPException(
            status_code=400,
            detail="开放注册仅支持普通用户角色，如需开发者权限请联系管理员",
        )

    if len(req.password) < 6:
        raise HTTPException(status_code=400, detail="密码长度至少 6 位")

    existing = db.query(User).filter(User.username == req.username).first()
    if existing:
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

    token = create_access_token(user)
    return TokenResponse(
        access_token=token,
        user=user.to_dict(),
        require_password_change=False,
    )


@router.post("/login", response_model=TokenResponse)
def login(req: LoginRequest, db: Session = Depends(get_db)):
    """用户登录"""
    user = db.query(User).filter(User.username == req.username).first()
    if not user or not user.verify_password(req.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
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
    if len(req.new_password) < 6:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="新密码长度至少 6 位",
        )
    user.set_password(req.new_password)
    user.password_changed = True
    db.commit()
    # 密码修改后生成新 token
    token = create_access_token(user)
    return {
        "message": "密码修改成功",
        "access_token": token,
        "user": user.to_dict(),
    }
