"""Email/password authentication for individual business accounts."""

from collections import deque
from pathlib import Path
from threading import Lock, Semaphore
from time import monotonic

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, EmailStr, SecretStr

router = APIRouter()
pages = Path(__file__).parent
hasher = PasswordHasher(memory_cost=32768, time_cost=3, parallelism=1)
# Unknown accounts take the same password verification path.
dummy_hash = hasher.hash("unregistered")
hash_slots = Semaphore(2)


class Credentials(BaseModel):
    email: EmailStr
    password: SecretStr


class Registration(Credentials):
    company: str


def account(request: Request):
    if not hasattr(request.state, "account"):
        request.state.account = request.app.state.accounts.lookup(request.session.get("token"))
    return request.state.account


def owner(request: Request) -> str:
    user = account(request)
    if not user:
        raise HTTPException(401, "Please sign in to continue.")
    return user["uid"]


def same_origin(request: Request):
    origin = request.headers.get("origin")
    if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
        raise HTTPException(403, "Please use the sign-in page on this site.")


class AuthLimit:
    """Bound password work per client in the single-worker deployment."""

    def __init__(self):
        self.lock = Lock()
        self.attempts = deque()

    def check(self, host):
        with self.lock:
            now = monotonic()
            while self.attempts and self.attempts[0][0] <= now - 60:
                self.attempts.popleft()
            if len(self.attempts) >= 300 or sum(h == host for _, h in self.attempts) >= 12:
                raise HTTPException(429, "Too many attempts. Wait a minute and try again.")
            self.attempts.append((now, host))


def auth_guard(request: Request):
    same_origin(request)
    request.app.state.auth_limit.check(request.client.host if request.client else "unknown")


def sign_in(request, uid):
    accounts = request.app.state.accounts
    accounts.revoke(request.session.get("token"))
    request.session.clear()
    request.session["token"] = accounts.start_session(uid)
    return {"ok": True}


@router.post("/auth/signup", status_code=201, dependencies=[Depends(auth_guard)])
def signup(request: Request, data: Registration):
    company = data.company.strip()
    password = data.password.get_secret_value()
    if not 1 <= len(company) <= 100:
        raise HTTPException(422, "Enter a company name of up to 100 characters.")
    if not 8 <= len(password) <= 128 or not password.strip():
        raise HTTPException(422, "Use a password with 8 to 128 characters.")
    with hash_slots:
        encoded = hasher.hash(password)
    uid = request.app.state.accounts.register(data.email.casefold(), company, encoded)
    if not uid:
        raise HTTPException(409, "Couldn’t create this account. Try signing in instead.")
    return sign_in(request, uid)


@router.post("/auth/login", dependencies=[Depends(auth_guard)])
def login(request: Request, data: Credentials):
    user = request.app.state.accounts.credentials(data.email.casefold())
    password = data.password.get_secret_value()
    error = HTTPException(401, "Incorrect email or password.")
    if len(password) > 128:
        raise error
    with hash_slots:
        try:
            hasher.verify(user["password_hash"] if user else dummy_hash, password)
        except VerifyMismatchError:
            raise error from None
    if not user:
        raise error
    return sign_in(request, user["uid"])


@router.post("/auth/logout", dependencies=[Depends(same_origin)])
def logout(request: Request):
    request.app.state.accounts.revoke(request.session.get("token"))
    request.session.clear()
    # Browser forms navigate to login. JSON clients keep the original API response.
    if "text/html" in request.headers.get("accept", ""):
        return RedirectResponse("/login", status_code=303, headers={"Cache-Control": "no-store"})
    return {"ok": True}


@router.get("/auth/me")
def profile(request: Request):
    owner(request)
    user = account(request)
    return {"company": user["company"], "email": user["email"]}


@router.get("/")
@router.get("/login")
@router.get("/signup")
@router.get("/history")
def home(request: Request):
    workspace = request.url.path in {"/", "/history"}
    if account(request):
        if not workspace:
            return RedirectResponse("/")
        return FileResponse(pages / "index.html", headers={"Cache-Control": "no-store"})
    if workspace:
        return RedirectResponse("/login")
    return FileResponse(pages / "auth.html", headers={"Cache-Control": "no-store"})
