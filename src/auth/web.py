from __future__ import annotations

import hmac
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from auth.bootstrap import AuthSettings, build_auth_application
from auth.domain import AuthError, AuthSession, Role
from auth.service import AuthService, csrf_token

COOKIE_NAME = "mfc_session"


class LoginInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(max_length=128)
    password: str = Field(max_length=1024)
    remember_me: StrictBool = False


class ProfileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    first_name: str | None = Field(default=None, max_length=128)
    last_name: str | None = Field(default=None, max_length=128)

    @field_validator("first_name", "last_name", mode="before")
    @classmethod
    def trim_name(cls, value: object) -> object:
        return value.strip() or None if isinstance(value, str) else value


class CreateUserInput(ProfileInput):
    username: str = Field(max_length=128)
    role: Role = "user"


class ChangePasswordInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    new_password: str = Field(max_length=1024)
    confirm_password: str = Field(max_length=1024)
    current_password: str | None = Field(default=None, max_length=1024)


def request_token(request: Request) -> str:
    authorization = request.headers.get("authorization", "")
    if authorization:
        scheme, _, value = authorization.partition(" ")
        return value if scheme.casefold() == "bearer" else ""
    return request.cookies.get(COOKIE_NAME, "")


def error_response(error: AuthError) -> JSONResponse:
    payload = {"detail": error.detail}
    if error.code:
        payload["code"] = error.code
    return JSONResponse(
        payload, status_code=error.status_code, headers={"Cache-Control": "no-store"}
    )


def install_auth_router(
    app: FastAPI,
    service: Callable[[], AuthService],
    *,
    secure_cookies: bool = True,
    public_origin: str | None = None,
) -> None:
    router = APIRouter(prefix="/api/auth")

    @app.exception_handler(AuthError)
    async def auth_error(request: Request, error: AuthError) -> JSONResponse:
        return error_response(error)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
        return error_response(AuthError(422, "Проверьте заполнение полей", "invalid_request"))

    def check_origin(request: Request) -> None:
        origin = request.headers.get("origin")
        if origin and origin != (public_origin or str(request.base_url).rstrip("/")):
            raise AuthError(403, "Недопустимый источник запроса", "csrf_failed")

    def mutation_token(request: Request) -> str:
        check_origin(request)
        token = request_token(request)
        if not token:
            raise AuthError(401, "Требуется вход в систему", "not_authenticated")
        if not request.headers.get("authorization"):
            supplied = request.headers.get("x-csrf-token", "")
            if not token.isascii() or not hmac.compare_digest(
                supplied.encode(), csrf_token(token).encode()
            ):
                raise AuthError(403, "Обновите страницу и повторите действие", "csrf_failed")
        return token

    def reply(grant: AuthSession) -> JSONResponse:
        response = JSONResponse(grant.payload, headers={"Cache-Control": "no-store"})
        response.set_cookie(
            COOKIE_NAME,
            grant.token,
            max_age=grant.cookie_max_age,
            httponly=True,
            secure=secure_cookies,
            samesite="lax",
            path="/",
        )
        return response

    @router.post("/login")
    def login(body: LoginInput, request: Request) -> JSONResponse:
        check_origin(request)
        return reply(service().login(body.username, body.password, remember_me=body.remember_me))

    @router.get("/me")
    @router.get("/session")
    def session(request: Request) -> JSONResponse:
        return JSONResponse(
            service().session(request_token(request)).payload, headers={"Cache-Control": "no-store"}
        )

    @router.post("/logout", status_code=204)
    def logout(request: Request) -> Response:
        service().logout(mutation_token(request))
        response = Response(status_code=204, headers={"Cache-Control": "no-store"})
        response.delete_cookie(
            COOKIE_NAME, path="/", secure=secure_cookies, httponly=True, samesite="lax"
        )
        return response

    @router.post("/change-password")
    def change_password(body: ChangePasswordInput, request: Request) -> JSONResponse:
        return reply(
            service().change_password(
                mutation_token(request),
                body.new_password,
                body.confirm_password,
                body.current_password,
            )
        )

    @router.get("/users")
    def users(request: Request) -> JSONResponse:
        return JSONResponse(
            service().list_users(request_token(request)), headers={"Cache-Control": "no-store"}
        )

    @router.post("/users", status_code=201)
    def create_user(body: CreateUserInput, request: Request) -> JSONResponse:
        credentials = service().create_user(
            mutation_token(request),
            body.username,
            first_name=body.first_name,
            last_name=body.last_name,
            role=body.role,
        )
        return JSONResponse(
            {"user": credentials.user, "temporary_password": credentials.temporary_password},
            status_code=201,
            headers={"Cache-Control": "no-store"},
        )

    @router.patch("/profile")
    def update_profile(body: ProfileInput, request: Request) -> JSONResponse:
        return JSONResponse(
            service().update_profile(mutation_token(request), body.model_dump(exclude_unset=True)),
            headers={"Cache-Control": "no-store"},
        )

    @router.patch("/users/{user_id}")
    def update_user(user_id: str, body: ProfileInput, request: Request) -> JSONResponse:
        return JSONResponse(
            service().update_user(
                mutation_token(request), user_id, body.model_dump(exclude_unset=True)
            ),
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/users/{user_id}/reset-password")
    def reset_password(user_id: str, request: Request) -> JSONResponse:
        credentials = service().reset_password(mutation_token(request), user_id)
        return JSONResponse(
            {"user": credentials.user, "temporary_password": credentials.temporary_password},
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/users/{user_id}/block")
    def block(user_id: str, request: Request) -> JSONResponse:
        return JSONResponse(
            service().block_user(mutation_token(request), user_id, blocked=True),
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/users/{user_id}/unblock")
    def unblock(user_id: str, request: Request) -> JSONResponse:
        return JSONResponse(
            service().block_user(mutation_token(request), user_id, blocked=False),
            headers={"Cache-Control": "no-store"},
        )

    @router.delete("/users/{user_id}", status_code=204)
    def delete(user_id: str, request: Request) -> Response:
        service().delete_user(mutation_token(request), user_id)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @router.get("/verify")
    def verify(request: Request) -> JSONResponse:
        return JSONResponse(
            service().session(request_token(request), full_access=True).payload,
            headers={"Cache-Control": "no-store"},
        )

    app.include_router(router)


def create_app(
    *, service: AuthService | None = None, settings: AuthSettings | None = None
) -> FastAPI:
    settings = settings or AuthSettings.from_env()
    current = service

    def get_service() -> AuthService:
        nonlocal current
        if current is None:
            current = build_auth_application(settings).service
        return current

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        get_service()
        yield

    app = FastAPI(title="MFC Authentication", lifespan=lifespan, docs_url=None, redoc_url=None)
    install_auth_router(
        app,
        get_service,
        secure_cookies=settings.cookie_secure,
        public_origin=settings.public_origin,
    )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
