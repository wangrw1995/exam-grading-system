"""登录、权限与媒体文件保护。"""

from __future__ import annotations

from app.auth import create_token, hash_password, read_token, verify_password


def test_password_hash_and_token_roundtrip():
    hashed = hash_password("secret123")
    assert hashed.startswith("pbkdf2_sha256$")
    assert verify_password("secret123", hashed)
    assert not verify_password("wrong", hashed)
    assert not verify_password("secret123", None)

    class Dummy:
        id = 7
        username = "teacher"
        role = "teacher"

    token = create_token(Dummy())
    payload = read_token(token)
    assert payload["uid"] == 7
    assert payload["un"] == "teacher"
    assert payload["role"] == "teacher"

    assert read_token(None) is None
    assert read_token("bad-token") is None
    assert read_token(create_token(Dummy(), ttl=-1)) is None

    tampered = token[:-2] + ("AA" if not token.endswith("AA") else "BB")
    assert read_token(tampered) is None


def test_api_requires_login(make_client):
    client = make_client(None)
    client.cookies.clear()

    assert client.get("/api/health").status_code == 200
    assert client.get("/").status_code == 200
    assert client.get("/api/questions").status_code == 401
    assert client.get("/api/papers").status_code == 401
    assert client.get("/api/auth/me").status_code == 401

    bad = client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
    assert bad.status_code == 401

    ok = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    assert ok.status_code == 200
    assert ok.json()["role"] == "admin"

    assert client.get("/api/questions").status_code == 200
    assert client.get("/api/auth/me").json()["username"] == "admin"

    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/auth/me").status_code == 401


def test_media_files_require_login(make_client, tmp_path):
    client = make_client(None)
    root = tmp_path / "media"
    (root / "submissions").mkdir(parents=True, exist_ok=True)
    (root / "submissions" / "page.png").write_bytes(b"png-bytes")

    assert client.get("/media/submissions/page.png").status_code == 200

    client.cookies.clear()
    assert client.get("/media/submissions/page.png").status_code == 401

    client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    assert client.get("/media/submissions/missing.png").status_code == 404
    # ../ 不能跳出媒体目录
    escape = client.get("/media/%2e%2e%2f%2e%2e%2fapp%2fmain.py")
    assert escape.status_code == 404


def test_admin_manages_users_and_teacher_is_limited(make_client):
    client = make_client(None)

    created = client.post(
        "/api/users",
        json={"username": "teacher1", "password": "teach123", "name": "张老师", "role": "teacher"},
    )
    assert created.status_code == 201, created.text
    teacher_id = created.json()["id"]

    duplicate = client.post(
        "/api/users",
        json={"username": "teacher1", "password": "teach123"},
    )
    assert duplicate.status_code == 409

    bad_role = client.post(
        "/api/users",
        json={"username": "teacher2", "password": "teach123", "role": "root"},
    )
    assert bad_role.status_code == 400

    assert len(client.get("/api/users").json()) == 2

    # 教师登录后可以正常使用教学功能，但不能管理用户
    login = client.post("/api/auth/login", json={"username": "teacher1", "password": "teach123"})
    assert login.status_code == 200
    assert client.get("/api/questions").status_code == 200
    assert client.get("/api/users").status_code == 403

    # 管理员停用该账号后无法再登录
    client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    updated = client.put(f"/api/users/{teacher_id}", json={"is_active": False})
    assert updated.status_code == 200
    assert updated.json()["is_active"] is False

    disabled = client.post("/api/auth/login", json={"username": "teacher1", "password": "teach123"})
    assert disabled.status_code == 403

    # 系统必须至少保留一个启用的管理员
    admin_id = next(
        user["id"] for user in client.get("/api/users").json() if user["username"] == "admin"
    )
    assert client.put(f"/api/users/{admin_id}", json={"role": "teacher"}).status_code == 400
    assert client.put(f"/api/users/{admin_id}", json={"is_active": False}).status_code == 400

    # 重置密码后可以用新密码登录
    reset = client.put(f"/api/users/{teacher_id}", json={"is_active": True, "password": "newpass123"})
    assert reset.status_code == 200
    assert client.post(
        "/api/auth/login",
        json={"username": "teacher1", "password": "newpass123"},
    ).status_code == 200
