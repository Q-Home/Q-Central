"""Microsoft Entra OIDC login; Microsoft tokens never leave the API."""
import logging
import time
from datetime import datetime, timezone
from uuid import UUID
from urllib.parse import urlsplit,parse_qsl,urlencode

import httpx
from authlib.integrations.base_client.errors import OAuthError
from authlib.integrations.starlette_client import OAuth
from authlib.jose.errors import JoseError
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlmodel import Session

from .config import get_settings
from .db import get_session
from .models import AuditLog, User, UserRole
from .security import SESSION_COOKIE_NAME, create_admin_session

router = APIRouter(tags=["Auth"])
logger = logging.getLogger(__name__)
settings = get_settings()
oauth = OAuth()
issuer = f"https://login.microsoftonline.com/{settings.entra_tenant_id}/v2.0"
if settings.entra_configured:
    oauth.register(
        "entra", client_id=str(settings.entra_client_id),
        client_secret=settings.entra_client_secret,
        server_metadata_url=issuer + "/.well-known/openid-configuration",
        client_kwargs={"scope": "openid profile email", "code_challenge_method": "S256",
                       "token_endpoint_auth_method": "client_secret_post"},
    )


class LoginPolicyError(ValueError):
    """A fixed diagnostic code, never an upstream error description or token."""


def login_failure_reason(exc: Exception) -> str:
    if isinstance(exc, LoginPolicyError):
        return str(exc)
    if isinstance(exc, OAuthError):
        code = exc.error
        if code in {"invalid_client", "invalid_grant", "access_denied", "mismatching_state", "invalid_request", "unauthorized_client"}:
            return code
        return "oauth_failed"
    if isinstance(exc, JoseError):
        return "id_token_validation_failed"
    if isinstance(exc, httpx.HTTPError):
        return "microsoft_request_failed"
    return "invalid_login_response"


def identity_from_claims(claims: dict) -> tuple[str, UserRole]:
    """Accept only assigned administrators from the configured tenant."""
    if claims.get("tid") != str(settings.entra_tenant_id):
        raise LoginPolicyError("incorrect_tenant")
    try:
        oid = str(UUID(claims.get("oid", "")))
    except (ValueError, TypeError, AttributeError):
        raise LoginPolicyError("invalid_object_id") from None
    roles = claims.get("roles", [])
    if not isinstance(roles, list):
        raise LoginPolicyError("invalid_roles_claim")
    admin_groups = set(filter(None, settings.entra_admin_group_ids.split(",")))
    superadmin_groups = set(filter(None, settings.entra_superadmin_group_ids.split(",")))
    group_ids = set()
    group_error = "missing_groups_claim"
    if admin_groups or superadmin_groups:
        if "groups" in claims:
            groups = claims["groups"]
            if not isinstance(groups, list) or not all(isinstance(group, str) for group in groups):
                raise LoginPolicyError("invalid_groups_claim")
            try:
                group_ids = {str(UUID(group)) for group in groups}
            except ValueError:
                raise LoginPolicyError("invalid_groups_claim") from None
            group_error = "unmatched_entra_group"
        elif claims.get("hasgroups") or "groups" in (claims.get("_claim_names") or {}):
            group_error = "groups_overage"
    if "QCentral.SuperAdmin" in roles:
        role = UserRole.superadmin
    elif group_ids & superadmin_groups:
        role = UserRole.superadmin
    elif "QCentral.Admin" in roles or "Portal.Admin" in roles:
        role = UserRole.admin
    elif group_ids & admin_groups:
        role = UserRole.admin
    elif admin_groups or superadmin_groups:
        raise LoginPolicyError(group_error)
    else:
        raise LoginPolicyError("missing_qcentral_role")
    return f"entra:{settings.entra_tenant_id}:{oid}", role


@router.get("/api/auth/config")
@router.get("/auth/config")
def auth_config():
    return {"provider": settings.auth_mode, "configured": settings.auth_mode == "local" or settings.entra_configured}


def safe_return_path(value):
    if not isinstance(value,str) or len(value)>1024 or any(ord(char)<32 for char in value):
        return "/"
    try:
        parsed=urlsplit(value)
    except ValueError:
        return "/"
    if parsed.scheme or parsed.netloc or parsed.path not in ("/assign","/labels","/production") or parsed.fragment:
        return "/"
    return value


@router.get("/api/auth/entra/login")
@router.get("/auth/entra/login")
async def entra_login(request: Request):
    if settings.auth_mode != "entra" or not settings.entra_configured:
        raise HTTPException(status_code=503, detail="Entra authentication is not configured")
    request.session.clear()
    request.session["return_to"]=safe_return_path(request.query_params.get("return_to"))
    try:
        response = await oauth.entra.authorize_redirect(request, settings.entra_redirect_uri)
    except (OAuthError, httpx.HTTPError, ValueError):
        raise HTTPException(status_code=503, detail="Microsoft login is temporarily unavailable")
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/api/auth/entra/callback")
@router.get("/auth/entra/callback")
async def entra_callback(request: Request, session: Session = Depends(get_session)):
    return_to=safe_return_path(request.session.get("return_to"))
    if settings.auth_mode != "entra" or not settings.entra_configured:
        raise HTTPException(status_code=503, detail="Entra authentication is not configured")
    try:
        token = await oauth.entra.authorize_access_token(
            request, claims_options={"iss": {"essential": True, "value": issuer},
                                    "exp": {"essential": True}, "nbf": {"essential": True}},
        )
        claims = token.get("userinfo")
        if not claims:
            raise LoginPolicyError("missing_id_token")
        username, role = identity_from_claims(claims)
        expires_at = min(int(claims["exp"]), int(time.time()) + settings.entra_session_minutes * 60)
        if expires_at <= int(time.time()):
            raise LoginPolicyError("expired_id_token")
    except (OAuthError, JoseError, httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
        reason = login_failure_reason(exc)
        # Upstream descriptions, request URLs and exception reprs can contain credentials.
        logger.warning("Entra login failed: reason=%s error_type=%s", reason, type(exc).__name__)
        request.session.clear()
        session.add(AuditLog(event="entra_login_failed", actor="anonymous", detail=reason))
        session.commit()
        target=urlsplit(return_to)
        query=dict(parse_qsl(target.query));query["auth_error"]="entra"
        response = RedirectResponse(str(settings.external_url).rstrip("/") + target.path + "?"+urlencode(query), status_code=303)
        response.delete_cookie(SESSION_COOKIE_NAME, path="/")
        response.headers["Cache-Control"] = "no-store"
        return response
    request.session.clear()
    user = session.get(User, username)
    if user is None:
        # No local credential can authenticate this identity.
        user = User(username=username, credential_hash="", role=role)
    user.role = role
    user.full_name = claims.get("name")
    user.email = claims.get("email") or claims.get("preferred_username")
    user.is_active = True
    user.last_login_at = datetime.now(timezone.utc)
    user.updated_at = user.last_login_at
    session.add(user)
    session.add(AuditLog(event="entra_login_success", actor=username))
    session.commit()
    response = RedirectResponse(str(settings.external_url).rstrip("/") + return_to, status_code=303)
    response.set_cookie(SESSION_COOKIE_NAME, create_admin_session(username, provider="entra", expires_at=expires_at),
                        httponly=True, secure=True, samesite="strict", max_age=max(1, expires_at - int(time.time())), path="/")
    response.headers["Cache-Control"] = "no-store"
    return response
