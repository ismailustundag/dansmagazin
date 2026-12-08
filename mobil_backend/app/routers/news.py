import asyncio
import hmac
import ipaddress
import io
import json
import os
import re
import socket
import uuid
from urllib.parse import urljoin, urlsplit, urlunsplit
from app import static_news
from datetime import datetime
from typing import Any, Dict, List, Optional

import httpx
import psycopg2
import psycopg2.extras
from fastapi import APIRouter, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from PIL import Image, UnidentifiedImageError

router = APIRouter(prefix="/news", tags=["Haberler"])
admin_router = APIRouter(prefix="/admin/news", tags=["Admin Haberler"])

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
ADMIN_TOKEN = os.getenv("MOBILE_ADMIN_TOKEN", "").strip()
NEWS_IMPORT_TOKEN = os.getenv("NEWS_IMPORT_TOKEN", "").strip()
ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
UPLOAD_DIR = os.path.join(ROOT_DIR, "media", "news_submission_covers")
ALT_UPLOAD_DIR = "/home/ubuntu/etkinlik_fotograf_projesi/media/news_submission_covers"
PUBLIC_API_BASE = os.getenv("PUBLIC_API_BASE", "https://api2.dansmagazin.net").rstrip("/")
ADMIN_PANEL_BASE = os.getenv("ADMIN_PANEL_BASE", "https://foto.dansmagazin.net").rstrip("/")
WP_BASE_URL = os.getenv("WP_BASE_URL", "https://www.dansmagazin.net").rstrip("/")
WP_JWT_TOKEN_URL = os.getenv("WP_JWT_TOKEN_URL", f"{WP_BASE_URL}/wp-json/jwt-auth/v1/token").strip()
WP_POST_SYNC_USERNAME = (
    os.getenv("WP_POST_SYNC_USERNAME", "").strip()
    or os.getenv("WP_SYNC_ADMIN_USERNAME", "").strip()
)
WP_POST_SYNC_PASSWORD = (
    os.getenv("WP_POST_SYNC_PASSWORD", "").strip()
    or os.getenv("WP_SYNC_ADMIN_PASSWORD", "").strip()
)

NEWS_LANGUAGES = {"tr", "en", "es"}
IMPORT_IMAGE_MAX_BYTES = 8 * 1024 * 1024
IMPORT_IMAGE_MAX_PIXELS = 40_000_000
IMPORT_IMAGE_MAX_EDGE = 2400


def _normalize_news_language(value: Any, fallback: str = "tr") -> str:
    language = str(value or "").strip().lower().split("-", 1)[0]
    return language if language in NEWS_LANGUAGES else fallback


def _normalize_news_translations(
    raw: Any,
    *,
    default_language: str,
    legacy_title: str = "",
    legacy_body_text: str = "",
) -> Dict[str, Dict[str, str]]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else {}
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Haber cevirileri gecersiz")
    translations: Dict[str, Dict[str, str]] = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            language = _normalize_news_language(key, fallback="")
            if not language or not isinstance(value, dict):
                continue
            title = str(value.get("title") or "").strip()
            body_text = str(value.get("body_text") or "").strip()
            if title or body_text:
                translations[language] = {"title": title, "body_text": body_text}
    base = translations.setdefault(default_language, {})
    if legacy_title and not base.get("title"):
        base["title"] = legacy_title.strip()
    if legacy_body_text and not base.get("body_text"):
        base["body_text"] = legacy_body_text.strip()
    title = str(base.get("title") or "").strip()
    body_text = str(base.get("body_text") or "").strip()
    if len(title) < 3:
        raise HTTPException(status_code=400, detail="Ana dilde haber basligi cok kisa")
    if len(body_text) < 10:
        raise HTTPException(status_code=400, detail="Ana dilde haber metni cok kisa")
    base["title"] = title
    base["body_text"] = body_text
    return translations


def _db_conn():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL missing")
    return psycopg2.connect(DATABASE_URL, cursor_factory=psycopg2.extras.RealDictCursor)


def _iso_now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


def init_news_submission_tables():
    conn = _db_conn()
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS mobile_news_submissions (
            id SERIAL PRIMARY KEY,
            submitter_account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            submitter_name TEXT,
            submitter_email TEXT,
            title TEXT NOT NULL,
            body_text TEXT,
            source_link TEXT,
            cover_path TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            admin_note TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            approved_at TEXT,
            wp_post_id BIGINT,
            wp_post_url TEXT
        )
        """
    )
    cur.execute(
        "ALTER TABLE mobile_news_submissions ADD COLUMN IF NOT EXISTS default_language TEXT NOT NULL DEFAULT 'tr'"
    )
    cur.execute(
        "ALTER TABLE mobile_news_submissions ADD COLUMN IF NOT EXISTS translations JSONB NOT NULL DEFAULT '{}'::jsonb"
    )
    cur.execute("ALTER TABLE mobile_news_submissions ADD COLUMN IF NOT EXISTS external_id TEXT")
    cur.execute("ALTER TABLE mobile_news_submissions ADD COLUMN IF NOT EXISTS source_url TEXT")
    cur.execute("ALTER TABLE mobile_news_submissions ADD COLUMN IF NOT EXISTS source_language TEXT NOT NULL DEFAULT 'tr'")
    cur.execute("ALTER TABLE mobile_news_submissions ADD COLUMN IF NOT EXISTS cover_credit TEXT")
    cur.execute("ALTER TABLE mobile_news_submissions ADD COLUMN IF NOT EXISTS cover_source_url TEXT")
    cur.execute(
        """
        UPDATE mobile_news_submissions
        SET translations=jsonb_build_object(
            COALESCE(NULLIF(default_language,''),'tr'),
            jsonb_build_object('title', COALESCE(title,''), 'body_text', COALESCE(body_text,''))
        )
        WHERE translations IS NULL OR translations='{}'::jsonb
        """
    )
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_mobile_news_status_created ON mobile_news_submissions(status, created_at DESC)"
    )
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_mobile_news_submitter_created ON mobile_news_submissions(submitter_account_id, created_at DESC)"
    )
    cur.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_mobile_news_external_id
        ON mobile_news_submissions ((LOWER(BTRIM(external_id))))
        WHERE BTRIM(COALESCE(external_id,'')) <> ''
        """
    )
    cur.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_mobile_news_source_url
        ON mobile_news_submissions ((BTRIM(source_url)))
        WHERE BTRIM(COALESCE(source_url,'')) <> ''
        """
    )
    conn.commit()
    conn.close()
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    os.makedirs(ALT_UPLOAD_DIR, exist_ok=True)


def _require_admin(x_admin_token: Optional[str]):
    if not ADMIN_TOKEN:
        raise HTTPException(status_code=503, detail="Admin token tanımlı değil")
    if not x_admin_token or x_admin_token.strip() != ADMIN_TOKEN:
        raise HTTPException(status_code=401, detail="Yetkisiz")


def _require_bearer(authorization: Optional[str]) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Bearer token gerekli")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(status_code=401, detail="Token boş")
    return token


def _require_editor_account(conn, authorization: Optional[str]) -> Dict[str, Any]:
    token = _require_bearer(authorization)
    cur = conn.cursor()
    cur.execute(
        """
        SELECT
            a.id AS account_id,
            COALESCE(a.name, '') AS name,
            COALESCE(a.email, '') AS email,
            COALESCE(a.role, '') AS role,
            COALESCE(a.can_create_mobile_event,0) AS can_create_mobile_event,
            COALESCE(ps.username,'') AS profile_username
        FROM sessions s
        JOIN accounts a ON a.id=s.account_id
        LEFT JOIN mobile_profile_settings ps ON ps.account_id=a.id
        WHERE s.session_token=%s AND COALESCE(a.is_active,1)=1
        LIMIT 1
        """,
        (token,),
    )
    row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=401, detail="Geçersiz oturum")
    role = (row.get("role") or "").strip().lower()
    can_create_mobile_event = bool(int(row.get("can_create_mobile_event") or 0))
    if role not in {"editor", "super_admin"} and not can_create_mobile_event:
        raise HTTPException(status_code=403, detail="Haber oluşturma yetkisi yok (editor gerekli)")
    display_name = (row.get("profile_username") or "").strip() or (row.get("name") or "").strip()
    if not display_name:
        email = (row.get("email") or "").strip().lower()
        display_name = email.split("@", 1)[0] if "@" in email else "editor"
    return {
        "account_id": int(row["account_id"]),
        "name": display_name,
        "email": (row.get("email") or "").strip().lower(),
        "role": role,
    }


def _require_super_admin_account(conn, authorization: Optional[str]) -> Dict[str, Any]:
    actor = _require_editor_account(conn, authorization)
    if (actor.get("role") or "").strip().lower() != "super_admin":
        raise HTTPException(status_code=403, detail="Sadece super admin onaylayabilir")
    return actor


def _require_news_import_actor(
    conn,
    authorization: Optional[str],
    x_admin_token: Optional[str],
) -> Dict[str, Any]:
    bearer_token = ""
    if authorization and authorization.lower().startswith("bearer "):
        bearer_token = authorization.split(" ", 1)[1].strip()
    admin_token_valid = bool(
        ADMIN_TOKEN and x_admin_token and hmac.compare_digest(x_admin_token.strip(), ADMIN_TOKEN)
    )
    import_token_valid = bool(
        NEWS_IMPORT_TOKEN and bearer_token and hmac.compare_digest(bearer_token, NEWS_IMPORT_TOKEN)
    )
    if admin_token_valid or import_token_valid:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT id AS account_id, COALESCE(name,'') AS name, COALESCE(email,'') AS email,
                   COALESCE(role,'') AS role
            FROM accounts
            WHERE COALESCE(is_active,1)=1 AND LOWER(COALESCE(role,''))='super_admin'
            ORDER BY id ASC
            LIMIT 1
            """
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=503, detail="Aktif super admin hesabi bulunamadi")
        return {
            "account_id": int(row["account_id"]),
            "name": str(row.get("name") or "Otomatik haber aktarimi").strip(),
            "email": str(row.get("email") or "").strip().lower(),
            "role": "super_admin",
        }
    return _require_editor_account(conn, authorization)


def _cover_url(path: str) -> str:
    if not path:
        return ""
    return f"{PUBLIC_API_BASE}/news/submission-cover/{os.path.basename(path)}"


def _cover_exists(path: str) -> bool:
    if not path:
        return False
    bn = os.path.basename(path)
    return os.path.exists(os.path.join(UPLOAD_DIR, bn)) or os.path.exists(os.path.join(ALT_UPLOAD_DIR, bn))


def _delete_cover_file(path: str):
    bn = os.path.basename((path or "").strip())
    if not bn:
        return
    for root in (UPLOAD_DIR, ALT_UPLOAD_DIR):
        p = os.path.join(root, bn)
        if os.path.exists(p):
            try:
                os.remove(p)
            except Exception:
                pass


def _save_cover_bytes(raw: bytes) -> str:
    if not raw:
        raise HTTPException(status_code=400, detail="Gorsel dosyasi bos")
    if len(raw) > IMPORT_IMAGE_MAX_BYTES:
        raise HTTPException(status_code=400, detail="Gorsel cok buyuk (max 8MB)")
    try:
        Image.MAX_IMAGE_PIXELS = IMPORT_IMAGE_MAX_PIXELS
        with Image.open(io.BytesIO(raw)) as probe:
            probe.verify()
        with Image.open(io.BytesIO(raw)) as source:
            source.load()
            image = source.convert("RGB")
            image.thumbnail((IMPORT_IMAGE_MAX_EDGE, IMPORT_IMAGE_MAX_EDGE), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=86, optimize=True, progressive=True)
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(status_code=400, detail="Gecersiz veya guvenli olmayan gorsel") from exc
    filename = f"{uuid.uuid4().hex}.jpg"
    abs_path = os.path.join(ALT_UPLOAD_DIR, filename)
    os.makedirs(ALT_UPLOAD_DIR, exist_ok=True)
    with open(abs_path, "wb") as f:
        f.write(output.getvalue())
    return abs_path


def _save_cover(upload: UploadFile) -> str:
    return _save_cover_bytes(upload.file.read())


def _normalize_import_url(raw: Any, *, https_only: bool = False) -> str:
    value = str(raw or "").strip()
    if not value:
        return ""
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Gecersiz URL") from exc
    allowed_schemes = {"https"} if https_only else {"http", "https"}
    if parts.scheme.lower() not in allowed_schemes or not parts.hostname:
        raise HTTPException(status_code=400, detail="URL http/https olmali")
    if parts.username or parts.password:
        raise HTTPException(status_code=400, detail="URL kimlik bilgisi iceremez")
    host = parts.hostname.encode("idna").decode("ascii").lower()
    port = parts.port
    if https_only and port not in {None, 443}:
        raise HTTPException(status_code=400, detail="Uzak gorsel yalnizca HTTPS/443 kullanabilir")
    netloc = host if port is None or (parts.scheme.lower() == "https" and port == 443) or (parts.scheme.lower() == "http" and port == 80) else f"{host}:{port}"
    return urlunsplit((parts.scheme.lower(), netloc, parts.path or "/", parts.query, ""))


def _assert_public_remote_host(url: str) -> None:
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(host, parts.port or 443, type=socket.SOCK_STREAM)}
    except socket.gaierror as exc:
        raise HTTPException(status_code=400, detail="Uzak gorsel adresi cozumlenemedi") from exc
    if not addresses:
        raise HTTPException(status_code=400, detail="Uzak gorsel adresi cozumlenemedi")
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address.split("%", 1)[0])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Uzak gorsel adresi gecersiz") from exc
        if not ip.is_global:
            raise HTTPException(status_code=400, detail="Yerel veya ozel ag adresinden gorsel alinamaz")


def _download_remote_cover(raw_url: str) -> tuple[bytes, str]:
    current = _normalize_import_url(raw_url, https_only=True)
    for _ in range(4):
        _assert_public_remote_host(current)
        try:
            with httpx.stream(
                "GET",
                current,
                headers={"Accept": "image/jpeg,image/png,image/webp", "User-Agent": "DansMagazinNewsImporter/1.0"},
                timeout=httpx.Timeout(15.0, connect=8.0),
                follow_redirects=False,
            ) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location") or ""
                    if not location:
                        raise HTTPException(status_code=400, detail="Uzak gorsel yonlendirmesi gecersiz")
                    current = _normalize_import_url(urljoin(current, location), https_only=True)
                    continue
                if response.status_code != 200:
                    raise HTTPException(status_code=400, detail=f"Uzak gorsel alinamadi ({response.status_code})")
                content_type = (response.headers.get("content-type") or "").split(";", 1)[0].lower()
                if content_type not in {"image/jpeg", "image/png", "image/webp"}:
                    raise HTTPException(status_code=400, detail="Uzak dosya desteklenen bir gorsel degil")
                declared = int(response.headers.get("content-length") or 0)
                if declared > IMPORT_IMAGE_MAX_BYTES:
                    raise HTTPException(status_code=400, detail="Uzak gorsel cok buyuk (max 8MB)")
                chunks: List[bytes] = []
                total = 0
                for chunk in response.iter_bytes():
                    total += len(chunk)
                    if total > IMPORT_IMAGE_MAX_BYTES:
                        raise HTTPException(status_code=400, detail="Uzak gorsel cok buyuk (max 8MB)")
                    chunks.append(chunk)
                return b"".join(chunks), current
        except HTTPException:
            raise
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=400, detail="Uzak gorsel indirilemedi") from exc
    raise HTTPException(status_code=400, detail="Uzak gorsel cok fazla yonlendirildi")


def _normalize_link(raw: str) -> str:
    v = (raw or "").strip()
    if not v:
        return ""
    if v.startswith("www."):
        v = f"https://{v}"
    if not (v.startswith("http://") or v.startswith("https://")):
        return ""
    return v


def _linkify_plain_text(text: str) -> str:
    src = (text or "").strip()
    if not src:
        return ""
    escaped = (
        src.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )

    def repl(match: re.Match[str]) -> str:
        url = match.group(0)
        return f'<a href="{url}" target="_blank" rel="noopener noreferrer">{url}</a>'

    escaped = re.sub(r"https?://[^\s<]+", repl, escaped)
    return escaped.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br/>")


def _wp_login_token() -> str:
    if not WP_POST_SYNC_USERNAME or not WP_POST_SYNC_PASSWORD:
        raise HTTPException(
            status_code=503,
            detail="WP haber yayınlama ayarı eksik (WP_POST_SYNC_USERNAME/PASSWORD)",
        )
    payload = {
        "username": WP_POST_SYNC_USERNAME,
        "password": WP_POST_SYNC_PASSWORD,
    }
    try:
        resp = httpx.post(
            WP_JWT_TOKEN_URL,
            data=payload,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=20.0,
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"WP token isteği başarısız: {e}")
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=f"WP token alınamadı ({resp.status_code})")
    data = resp.json() if resp.content else {}
    token = (data.get("token") or "").strip() if isinstance(data, dict) else ""
    if not token:
        raise HTTPException(status_code=502, detail="WP token cevabı geçersiz")
    return token


def _resolve_wp_author_id(conn, account_id: int) -> Optional[int]:
    cur = conn.cursor()
    cur.execute(
        """
        SELECT wp_user_id
        FROM identity_map
        WHERE app_account_id=%s AND is_active=TRUE
        LIMIT 1
        """,
        (int(account_id),),
    )
    row = cur.fetchone() or {}
    wp_uid = row.get("wp_user_id")
    try:
        return int(wp_uid) if wp_uid is not None else None
    except Exception:
        return None


def _wp_upload_media(token: str, *, file_path: str, title: str) -> Optional[int]:
    if not file_path:
        return None
    bn = os.path.basename(file_path)
    path = os.path.join(ALT_UPLOAD_DIR, bn)
    if not os.path.exists(path):
        path = os.path.join(UPLOAD_DIR, bn)
    if not os.path.exists(path):
        return None
    with open(path, "rb") as f:
        raw = f.read()
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Disposition": f'attachment; filename="{bn}"',
        "Content-Type": "image/jpeg",
    }
    try:
        resp = httpx.post(
            f"{WP_BASE_URL}/wp-json/wp/v2/media",
            headers=headers,
            content=raw,
            timeout=30.0,
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"WP medya yükleme hatası: {e}")
    if resp.status_code not in {200, 201}:
        raise HTTPException(status_code=502, detail=f"WP medya yüklenemedi ({resp.status_code})")
    data = resp.json() if resp.content else {}
    media_id = int(data.get("id") or 0) if isinstance(data, dict) else 0
    if media_id <= 0:
        return None
    # Başlığı güncelleme best-effort
    try:
        httpx.post(
            f"{WP_BASE_URL}/wp-json/wp/v2/media/{media_id}",
            headers={"Authorization": f"Bearer {token}"},
            json={"title": title[:180]},
            timeout=15.0,
        )
    except Exception:
        pass
    return media_id


def _wp_publish_post(
    conn,
    *,
    title: str,
    body_text: str,
    source_link: str,
    submitter_name: str,
    submitter_account_id: int,
    cover_path: str,
    cover_credit: str = "",
    submission_id: int = 0,
    default_language: str = "tr",
    translations: Optional[Dict[str, Dict[str, str]]] = None,
) -> Dict[str, Any]:
    if static_news.enabled():
        return static_news.publish(submission_id, title=title, body_text=body_text,
            default_language=default_language, translations=translations or {},
            source_link=source_link, submitter_name=submitter_name,
            submitter_account_id=submitter_account_id, cover_path=cover_path,
            cover_credit=cover_credit)
    token = _wp_login_token()
    author_id = _resolve_wp_author_id(conn, submitter_account_id)
    parts: List[str] = []
    if submitter_name:
        parts.append(f"<p><strong>Yazar:</strong> {submitter_name}</p>")
    content_html = _linkify_plain_text(body_text)
    if content_html:
        parts.append(f"<p>{content_html}</p>")
    src = _normalize_link(source_link)
    if src:
        parts.append(
            f'<p><a href="{src}" target="_blank" rel="noopener noreferrer">Kaynak bağlantısı</a></p>'
        )
    final_content = "\n".join(parts).strip() or "<p></p>"
    media_id = _wp_upload_media(token, file_path=cover_path, title=title)

    payload: Dict[str, Any] = {
        "title": title.strip(),
        "content": final_content,
        "status": "publish",
    }
    if author_id:
        payload["author"] = int(author_id)
    if media_id:
        payload["featured_media"] = int(media_id)

    try:
        resp = httpx.post(
            f"{WP_BASE_URL}/wp-json/wp/v2/posts",
            headers={"Authorization": f"Bearer {token}"},
            json=payload,
            timeout=30.0,
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"WP haber yayınlama hatası: {e}")
    if resp.status_code not in {200, 201}:
        raise HTTPException(status_code=502, detail=f"WP haber yayınlanamadı ({resp.status_code})")
    data = resp.json() if resp.content else {}
    post_id = int(data.get("id") or 0) if isinstance(data, dict) else 0
    link = (data.get("link") or "").strip() if isinstance(data, dict) else ""
    if post_id <= 0:
        raise HTTPException(status_code=502, detail="WP haber cevabı geçersiz")
    return {"post_id": post_id, "link": link}


def _wp_existing_post_ids(post_ids: List[int]) -> set[int]:
    ids = sorted({int(x) for x in post_ids if int(x) > 0})
    if not ids:
        return set()
    out: set[int] = set()
    # İstek başarısız olursa yanlışlıkla veri silmemek için "hepsi var" kabul ediyoruz.
    fallback_all = set(ids)
    try:
        with httpx.Client(timeout=15.0) as client:
            for i in range(0, len(ids), 100):
                chunk = ids[i : i + 100]
                resp = client.get(
                    f"{WP_BASE_URL}/wp-json/wp/v2/posts",
                    params={
                        "include": ",".join(str(x) for x in chunk),
                        "per_page": len(chunk),
                        "_fields": "id,status",
                        "status": "publish",
                    },
                )
                if resp.status_code != 200:
                    return fallback_all
                arr = resp.json() if resp.content else []
                if not isinstance(arr, list):
                    return fallback_all
                for row in arr:
                    try:
                        out.add(int((row or {}).get("id") or 0))
                    except Exception:
                        continue
    except Exception:
        return fallback_all
    return out


def _wp_delete_post(post_id: int):
    if static_news.enabled():
        return static_news.delete(post_id)
    pid = int(post_id or 0)
    if pid <= 0:
        return {"ok": True, "already_missing": True}
    token = _wp_login_token()
    try:
        resp = httpx.delete(
            f"{WP_BASE_URL}/wp-json/wp/v2/posts/{pid}",
            headers={"Authorization": f"Bearer {token}"},
            params={"force": "true"},
            timeout=20.0,
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"WP haber silme hatası: {e}")
    if resp.status_code in {200, 404, 410}:
        return {"ok": True, "already_missing": resp.status_code in {404, 410}}
    raise HTTPException(status_code=502, detail=f"WP haber silinemedi ({resp.status_code})")


def _prune_missing_wp_posts(conn) -> int:
    if static_news.enabled():
        return 0
    cur = conn.cursor()
    cur.execute(
        """
        SELECT id, COALESCE(wp_post_id,0) AS wp_post_id, COALESCE(cover_path,'') AS cover_path
        FROM mobile_news_submissions
        WHERE status='approved' AND COALESCE(wp_post_id,0) > 0
        """
    )
    rows = cur.fetchall() or []
    wp_ids = [int(r.get("wp_post_id") or 0) for r in rows if int(r.get("wp_post_id") or 0) > 0]
    existing_wp_ids = _wp_existing_post_ids(wp_ids)
    removed = 0
    for row in rows:
        sid = int(row.get("id") or 0)
        wp_post_id = int(row.get("wp_post_id") or 0)
        if sid <= 0 or wp_post_id <= 0 or wp_post_id in existing_wp_ids:
            continue
        cur.execute("DELETE FROM mobile_news_submissions WHERE id=%s", (sid,))
        _delete_cover_file((row.get("cover_path") or "").strip())
        removed += 1
    if removed > 0:
        conn.commit()
        _invalidate_discover_cache()
    return removed


def _invalidate_discover_cache():
    try:
        from app.routers import discover as discover_router

        discover_router._NEWS_CACHE.clear()
        discover_router._DISCOVER_HOME_CACHE["ts"] = 0.0
        discover_router._DISCOVER_HOME_CACHE["items"] = {}
    except Exception:
        pass


@router.post("/submissions", summary="Yeni haber talebi oluştur")
async def create_news_submission(
    title: str = Form(...),
    body_text: str = Form(...),
    default_language: str = Form("tr"),
    translations_json: str = Form(""),
    source_link: str = Form(""),
    cover_image: Optional[UploadFile] = File(None),
    authorization: Optional[str] = Header(default=None),
):
    default_language_val = _normalize_news_language(default_language)
    translations_val = _normalize_news_translations(
        translations_json,
        default_language=default_language_val,
        legacy_title=title,
        legacy_body_text=body_text,
    )
    base_content = translations_val[default_language_val]
    source_link_val = _normalize_link(source_link)
    cover_path = ""
    if cover_image and getattr(cover_image, "filename", ""):
        cover_path = _save_cover(cover_image)

    conn = _db_conn()
    try:
        actor = _require_editor_account(conn, authorization)
        now = _iso_now()
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO mobile_news_submissions
            (
                submitter_account_id, submitter_name, submitter_email,
                title, body_text, default_language, translations, source_link, cover_path,
                status, admin_note, created_at, updated_at
            )
            VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,'pending','',%s,%s)
            RETURNING id
            """,
            (
                int(actor["account_id"]),
                (actor.get("name") or "").strip(),
                (actor.get("email") or "").strip().lower(),
                base_content["title"],
                base_content["body_text"],
                default_language_val,
                json.dumps(translations_val, ensure_ascii=False),
                source_link_val,
                cover_path,
                now,
                now,
            ),
        )
        row = cur.fetchone() or {}
        conn.commit()
        return {"ok": True, "submission_id": int(row.get("id") or 0)}
    finally:
        conn.close()


def _import_result(row: Dict[str, Any], *, duplicate: bool) -> Dict[str, Any]:
    submission_id = int(row.get("id") or row.get("submission_id") or 0)
    return {
        "id": submission_id,
        "status": str(row.get("status") or "pending").strip().lower(),
        "url": f"{ADMIN_PANEL_BASE}/admin-v2/news/{submission_id}",
        "duplicate": bool(duplicate),
    }


@router.post("/import", summary="Otomatik haber taslagi aktar")
async def import_news_draft(
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_admin_token: Optional[str] = Header(default=None),
):
    content_type = (request.headers.get("content-type") or "").lower()
    upload = None
    if content_type.startswith("application/json"):
        try:
            payload = await request.json()
        except (json.JSONDecodeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="Gecersiz JSON") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="JSON nesnesi gerekli")
    elif content_type.startswith("multipart/form-data") or content_type.startswith("application/x-www-form-urlencoded"):
        form = await request.form()
        payload = {}
        for key, value in form.multi_items():
            if key == "cover_image" and hasattr(value, "read"):
                upload = value
            elif key not in payload:
                payload[key] = str(value)
    else:
        raise HTTPException(status_code=415, detail="application/json veya multipart/form-data gerekli")

    external_id = str(payload.get("external_id") or "").strip()[:255]
    source_url = _normalize_import_url(payload.get("source_url"))
    source_language = str(payload.get("source_language") or "").strip().lower()[:16]
    cover_credit = str(payload.get("cover_credit") or "").strip()[:500]
    title_tr = str(payload.get("title_tr") or "").strip()
    body_tr = str(payload.get("body_tr") or "").strip()
    title_en = str(payload.get("title_en") or "").strip()
    body_en = str(payload.get("body_en") or "").strip()
    title_es = str(payload.get("title_es") or "").strip()
    body_es = str(payload.get("body_es") or "").strip()
    requested_status = str(payload.get("status") or "pending").strip().lower()
    if not external_id:
        raise HTTPException(status_code=400, detail="external_id zorunlu")
    if not source_url:
        raise HTTPException(status_code=400, detail="source_url zorunlu")
    if not re.fullmatch(r"[a-z]{2,3}(?:-[a-z0-9]{2,8})?", source_language):
        raise HTTPException(status_code=400, detail="source_language gecersiz")
    if len(title_tr) < 3:
        raise HTTPException(status_code=400, detail="title_tr zorunlu")
    if len(body_tr) < 10:
        raise HTTPException(status_code=400, detail="body_tr zorunlu")
    if requested_status not in {"draft", "pending"}:
        raise HTTPException(status_code=400, detail="status yalnizca draft veya pending olabilir")

    translations = {
        "tr": {"title": title_tr, "body_text": body_tr},
        "en": {"title": title_en or title_tr, "body_text": body_en or body_tr},
        "es": {"title": title_es or title_tr, "body_text": body_es or body_tr},
    }
    remote_cover_url = str(payload.get("cover_image_url") or "").strip()
    if not remote_cover_url and isinstance(payload.get("cover_image"), str):
        remote_cover_url = str(payload.get("cover_image") or "").strip()
    if upload and remote_cover_url:
        raise HTTPException(status_code=400, detail="Tek bir kapak gorseli kaynagi kullanin")

    conn = _db_conn()
    cover_path = ""
    saved_cover_source_url = ""
    try:
        actor = _require_news_import_actor(conn, authorization, x_admin_token)
        cur = conn.cursor()
        cur.execute(
            """
            SELECT id, status
            FROM mobile_news_submissions
            WHERE LOWER(BTRIM(COALESCE(external_id,'')))=LOWER(BTRIM(%s))
               OR BTRIM(COALESCE(source_url,''))=BTRIM(%s)
            ORDER BY id ASC
            LIMIT 1
            """,
            (external_id, source_url),
        )
        existing = cur.fetchone()
        if existing:
            return JSONResponse(_import_result(dict(existing), duplicate=True), status_code=200)

        if upload:
            upload_bytes = await upload.read()
            await upload.close()
            cover_path = _save_cover_bytes(upload_bytes)
        elif remote_cover_url:
            remote_bytes, saved_cover_source_url = await asyncio.to_thread(_download_remote_cover, remote_cover_url)
            cover_path = _save_cover_bytes(remote_bytes)

        now = _iso_now()
        cur.execute(
            """
            INSERT INTO mobile_news_submissions
            (
                submitter_account_id, submitter_name, submitter_email,
                title, body_text, default_language, translations,
                source_link, source_url, source_language, external_id,
                cover_path, cover_credit, cover_source_url,
                status, admin_note, created_at, updated_at
            )
            VALUES (%s,%s,%s,%s,%s,'tr',%s::jsonb,%s,%s,%s,%s,%s,%s,%s,%s,'',%s,%s)
            RETURNING id, status
            """,
            (
                int(actor["account_id"]),
                str(actor.get("name") or "").strip(),
                str(actor.get("email") or "").strip().lower(),
                title_tr,
                body_tr,
                json.dumps(translations, ensure_ascii=False),
                source_url,
                source_url,
                source_language,
                external_id,
                cover_path,
                cover_credit,
                saved_cover_source_url,
                requested_status,
                now,
                now,
            ),
        )
        row = dict(cur.fetchone() or {})
        conn.commit()
        return JSONResponse(_import_result(row, duplicate=False), status_code=201)
    except psycopg2.IntegrityError:
        conn.rollback()
        cur = conn.cursor()
        cur.execute(
            """
            SELECT id, status
            FROM mobile_news_submissions
            WHERE LOWER(BTRIM(COALESCE(external_id,'')))=LOWER(BTRIM(%s))
               OR BTRIM(COALESCE(source_url,''))=BTRIM(%s)
            ORDER BY id ASC
            LIMIT 1
            """,
            (external_id, source_url),
        )
        existing = cur.fetchone()
        if existing:
            if cover_path:
                _delete_cover_file(cover_path)
            return JSONResponse(_import_result(dict(existing), duplicate=True), status_code=200)
        raise HTTPException(status_code=409, detail="Haber aktarimi cakisti")
    except HTTPException:
        conn.rollback()
        if cover_path:
            _delete_cover_file(cover_path)
        raise
    except Exception as exc:
        conn.rollback()
        if cover_path:
            _delete_cover_file(cover_path)
        raise HTTPException(status_code=500, detail="Haber aktarilamadi") from exc
    finally:
        conn.close()


@router.patch("/import/{submission_id}", summary="Otomatik haber taslagini guncelle")
@router.put("/import/{submission_id}", summary="Otomatik haber taslagini guncelle")
async def update_imported_news_draft(
    submission_id: int,
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_admin_token: Optional[str] = Header(default=None),
):
    content_type = (request.headers.get("content-type") or "").lower()
    if not content_type.startswith("application/json"):
        raise HTTPException(status_code=415, detail="Guncelleme icin application/json gerekli")
    try:
        payload = await request.json()
    except (json.JSONDecodeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Gecersiz JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="JSON nesnesi gerekli")

    external_id = str(payload.get("external_id") or "").strip()[:255]
    source_url = _normalize_import_url(payload.get("source_url"))
    source_language = str(payload.get("source_language") or "").strip().lower()[:16]
    cover_credit = str(payload.get("cover_credit") or "").strip()[:500]
    title_tr = str(payload.get("title_tr") or "").strip()
    body_tr = str(payload.get("body_tr") or "").strip()
    title_en = str(payload.get("title_en") or "").strip()
    body_en = str(payload.get("body_en") or "").strip()
    title_es = str(payload.get("title_es") or "").strip()
    body_es = str(payload.get("body_es") or "").strip()
    requested_status = str(payload.get("status") or "pending").strip().lower()
    if not external_id:
        raise HTTPException(status_code=400, detail="external_id zorunlu")
    if not source_url:
        raise HTTPException(status_code=400, detail="source_url zorunlu")
    if not re.fullmatch(r"[a-z]{2,3}(?:-[a-z0-9]{2,8})?", source_language):
        raise HTTPException(status_code=400, detail="source_language gecersiz")
    if len(title_tr) < 3:
        raise HTTPException(status_code=400, detail="title_tr zorunlu")
    if len(body_tr) < 10:
        raise HTTPException(status_code=400, detail="body_tr zorunlu")
    if requested_status not in {"draft", "pending"}:
        raise HTTPException(status_code=400, detail="status yalnizca draft veya pending olabilir")

    translations = {
        "tr": {"title": title_tr, "body_text": body_tr},
        "en": {"title": title_en or title_tr, "body_text": body_en or body_tr},
        "es": {"title": title_es or title_tr, "body_text": body_es or body_tr},
    }
    remote_cover_url = str(payload.get("cover_image_url") or "").strip()
    if not remote_cover_url and isinstance(payload.get("cover_image"), str):
        remote_cover_url = str(payload.get("cover_image") or "").strip()

    conn = _db_conn()
    new_cover_path = ""
    saved_cover_source_url = ""
    old_cover_path = ""
    try:
        _require_news_import_actor(conn, authorization, x_admin_token)
        cur = conn.cursor()
        cur.execute(
            """
            SELECT id, status, COALESCE(external_id,'') AS external_id,
                   COALESCE(cover_path,'') AS cover_path,
                   COALESCE(cover_source_url,'') AS cover_source_url,
                   COALESCE(wp_post_id,0) AS wp_post_id,
                   COALESCE(submitter_name,'') AS submitter_name
            FROM mobile_news_submissions
            WHERE id=%s
            FOR UPDATE
            """,
            (int(submission_id),),
        )
        existing = cur.fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Haber taslagi bulunamadi")
        existing_status = str(existing.get("status") or "").strip().lower()
        if existing_status not in {"draft", "pending", "approved"}:
            raise HTTPException(status_code=409, detail="Bu durumdaki haber aktarim API'si ile guncellenemez")
        existing_external_id = str(existing.get("external_id") or "").strip()
        if existing_external_id and existing_external_id.lower() != external_id.lower():
            raise HTTPException(status_code=409, detail="external_id bu haber kaydiyla eslesmiyor")
        if existing_status == "approved" and not existing_external_id.lower().startswith("google-alert:"):
            raise HTTPException(status_code=409, detail="Manuel yayimlanmis haber aktarim API'si ile guncellenemez")
        if existing_status == "approved" and not static_news.enabled():
            raise HTTPException(status_code=503, detail="Yayindaki haber guncelleme adaptoru kullanilabilir degil")

        old_cover_path = str(existing.get("cover_path") or "").strip()
        cover_path = old_cover_path
        cover_source_url = str(existing.get("cover_source_url") or "").strip()
        if remote_cover_url:
            remote_bytes, saved_cover_source_url = await asyncio.to_thread(_download_remote_cover, remote_cover_url)
            new_cover_path = _save_cover_bytes(remote_bytes)
            cover_path = new_cover_path
            cover_source_url = saved_cover_source_url

        now = _iso_now()
        next_status = "approved" if existing_status == "approved" else requested_status
        cur.execute(
            """
            UPDATE mobile_news_submissions
            SET title=%s, body_text=%s, default_language='tr', translations=%s::jsonb,
                source_link=%s, source_url=%s, source_language=%s, external_id=%s,
                cover_path=%s, cover_credit=%s, cover_source_url=%s,
                status=%s, updated_at=%s
            WHERE id=%s
            RETURNING id, status
            """,
            (
                title_tr,
                body_tr,
                json.dumps(translations, ensure_ascii=False),
                source_url,
                source_url,
                source_language,
                external_id,
                cover_path,
                cover_credit,
                cover_source_url,
                next_status,
                now,
                int(submission_id),
            ),
        )
        row = dict(cur.fetchone() or {})
        if existing_status == "approved":
            static_news.publish(
                submission_id,
                post_id=int(existing.get("wp_post_id") or 0),
                title=title_tr,
                body_text=body_tr,
                default_language="tr",
                translations=translations,
                source_link=source_url,
                submitter_name=str(existing.get("submitter_name") or "").strip(),
                cover_path=cover_path,
                cover_credit=cover_credit,
            )
        conn.commit()
        _invalidate_discover_cache()
        if new_cover_path and old_cover_path and old_cover_path != new_cover_path:
            _delete_cover_file(old_cover_path)
        result = _import_result(row, duplicate=False)
        result["updated"] = True
        return result
    except psycopg2.IntegrityError as exc:
        conn.rollback()
        if new_cover_path:
            _delete_cover_file(new_cover_path)
        raise HTTPException(status_code=409, detail="external_id veya source_url baska haberde kullaniliyor") from exc
    except HTTPException:
        conn.rollback()
        if new_cover_path:
            _delete_cover_file(new_cover_path)
        raise
    except Exception as exc:
        conn.rollback()
        if new_cover_path:
            _delete_cover_file(new_cover_path)
        raise HTTPException(status_code=500, detail="Haber taslagi guncellenemedi") from exc
    finally:
        conn.close()


@router.get("/manage/items", summary="Editör/Super admin: haber talepleri")
def list_manage_news_items(
    authorization: Optional[str] = Header(default=None),
):
    conn = _db_conn()
    try:
        actor = _require_editor_account(conn, authorization)
        _prune_missing_wp_posts(conn)
        role = (actor.get("role") or "").strip().lower()
        account_id = int(actor["account_id"])
        cur = conn.cursor()
        if role == "super_admin":
            cur.execute(
                """
                SELECT *
                FROM mobile_news_submissions
                ORDER BY created_at DESC
                LIMIT 300
                """
            )
        else:
            cur.execute(
                """
                SELECT *
                FROM mobile_news_submissions
                WHERE submitter_account_id=%s
                ORDER BY created_at DESC
                LIMIT 300
                """,
                (account_id,),
            )
        rows = cur.fetchall() or []
        items: List[Dict[str, Any]] = []
        for r in rows:
            cp = (r.get("cover_path") or "").strip()
            cover = cp if (cp.startswith("http://") or cp.startswith("https://")) else (
                _cover_url(cp) if cp and _cover_exists(cp) else ""
            )
            items.append(
                {
                    "submission_id": int(r["id"]),
                    "submitter_account_id": int(r.get("submitter_account_id") or 0),
                    "submitter_name": (r.get("submitter_name") or "").strip(),
                    "submitter_email": (r.get("submitter_email") or "").strip(),
                    "title": (r.get("title") or "").strip(),
                    "body_text": (r.get("body_text") or "").strip(),
                    "default_language": _normalize_news_language(r.get("default_language")),
                    "translations": r.get("translations") if isinstance(r.get("translations"), dict) else {},
                    "source_link": (r.get("source_link") or "").strip(),
                    "external_id": (r.get("external_id") or "").strip(),
                    "source_url": (r.get("source_url") or r.get("source_link") or "").strip(),
                    "source_language": (r.get("source_language") or "tr").strip(),
                    "cover_url": cover,
                    "cover_credit": (r.get("cover_credit") or "").strip(),
                    "cover_source_url": (r.get("cover_source_url") or "").strip(),
                    "status": (r.get("status") or "").strip(),
                    "admin_note": (r.get("admin_note") or "").strip(),
                    "created_at": (r.get("created_at") or "").strip(),
                    "updated_at": (r.get("updated_at") or "").strip(),
                    "approved_at": (r.get("approved_at") or "").strip(),
                    "wp_post_id": int(r.get("wp_post_id") or 0),
                    "wp_post_url": (r.get("wp_post_url") or "").strip(),
                }
            )
        return {"is_super_admin": role == "super_admin", "items": items}
    finally:
        conn.close()


@router.post("/manage/items/{submission_id}/update", summary="Editör: haber güncelle")
async def update_manage_news_item(
    submission_id: int,
    title: Optional[str] = Form(default=None),
    body_text: Optional[str] = Form(default=None),
    default_language: Optional[str] = Form(default=None),
    translations_json: Optional[str] = Form(default=None),
    source_link: Optional[str] = Form(default=None),
    cover_image: Optional[UploadFile] = File(None),
    authorization: Optional[str] = Header(default=None),
):
    conn = _db_conn()
    try:
        actor = _require_editor_account(conn, authorization)
        role = (actor.get("role") or "").strip().lower()
        account_id = int(actor["account_id"])
        cur = conn.cursor()
        cur.execute(
            """
            SELECT id, submitter_account_id, status, title, body_text,
                   COALESCE(default_language,'tr') AS default_language, translations
            FROM mobile_news_submissions
            WHERE id=%s
            LIMIT 1
            """,
            (int(submission_id),),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Haber bulunamadı")
        owner_id = int(row.get("submitter_account_id") or 0)
        if role != "super_admin" and owner_id != account_id:
            raise HTTPException(status_code=403, detail="Bu haberi düzenleme yetkiniz yok")

        fields_sql: List[str] = []
        vals: List[Any] = []
        if translations_json is not None or default_language is not None:
            next_default_language = _normalize_news_language(default_language or row.get("default_language"))
            next_translations = _normalize_news_translations(
                translations_json if translations_json is not None else row.get("translations"),
                default_language=next_default_language,
                legacy_title=title if title is not None else str(row.get("title") or ""),
                legacy_body_text=body_text if body_text is not None else str(row.get("body_text") or ""),
            )
            base_content = next_translations[next_default_language]
            fields_sql.extend(["title=%s", "body_text=%s", "default_language=%s", "translations=%s::jsonb"])
            vals.extend([
                base_content["title"],
                base_content["body_text"],
                next_default_language,
                json.dumps(next_translations, ensure_ascii=False),
            ])
        else:
            if title is not None:
                if len(title.strip()) < 3:
                    raise HTTPException(status_code=400, detail="Haber başlığı çok kısa")
                fields_sql.append("title=%s")
                vals.append(title.strip())
            if body_text is not None:
                if len(body_text.strip()) < 10:
                    raise HTTPException(status_code=400, detail="Haber metni çok kısa")
                fields_sql.append("body_text=%s")
                vals.append(body_text.strip())
        if source_link is not None:
            fields_sql.append("source_link=%s")
            vals.append(_normalize_link(source_link))
        if cover_image and getattr(cover_image, "filename", ""):
            fields_sql.append("cover_path=%s")
            vals.append(_save_cover(cover_image))
        if not fields_sql:
            return {"ok": True, "submission_id": int(submission_id)}
        fields_sql.append("updated_at=%s")
        vals.append(_iso_now())
        vals.append(int(submission_id))
        cur.execute(
            f"UPDATE mobile_news_submissions SET {', '.join(fields_sql)} WHERE id=%s",
            tuple(vals),
        )
        if static_news.enabled() and row.get("status") == "approved":
            cur.execute("SELECT * FROM mobile_news_submissions WHERE id=%s", (int(submission_id),))
            saved = cur.fetchone()
            static_news.publish(submission_id, post_id=saved.get("wp_post_id"),
                title=saved["title"], body_text=saved["body_text"],
                default_language=saved.get("default_language") or "tr",
                translations=saved.get("translations") or {},
                source_link=saved.get("source_link") or "",
                submitter_name=saved.get("submitter_name") or "",
                cover_path=saved.get("cover_path") or "",
                cover_credit=saved.get("cover_credit") or "")
        conn.commit()
        _invalidate_discover_cache()
        return {"ok": True, "submission_id": int(submission_id)}
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=500, detail=f"Güncelleme hatası: {e}")
    finally:
        conn.close()


@router.post("/manage/items/{submission_id}/approve", summary="Super admin: haberi onayla ve WP'de yayınla")
def approve_manage_news_item(
    submission_id: int,
    admin_note: str = Form(""),
    authorization: Optional[str] = Header(default=None),
):
    conn = _db_conn()
    try:
        _require_super_admin_account(conn, authorization)
        cur = conn.cursor()
        cur.execute(
            """
            SELECT *
            FROM mobile_news_submissions
            WHERE id=%s
            FOR UPDATE
            LIMIT 1
            """,
            (int(submission_id),),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Haber bulunamadı")
        if (row.get("status") or "").strip().lower() == "approved" and int(row.get("wp_post_id") or 0) > 0:
            return {
                "ok": True,
                "submission_id": int(submission_id),
                "wp_post_id": int(row.get("wp_post_id") or 0),
                "wp_post_url": (row.get("wp_post_url") or "").strip(),
            }

        pub = _wp_publish_post(
            conn,
            submission_id=submission_id,
            title=(row.get("title") or "").strip(),
            body_text=(row.get("body_text") or "").strip(),
            default_language=_normalize_news_language(row.get("default_language")),
            translations=row.get("translations") if isinstance(row.get("translations"), dict) else {},
            source_link=(row.get("source_link") or "").strip(),
            submitter_name=(row.get("submitter_name") or "").strip(),
            submitter_account_id=int(row.get("submitter_account_id") or 0),
            cover_path=(row.get("cover_path") or "").strip(),
            cover_credit=(row.get("cover_credit") or "").strip(),
        )
        now = _iso_now()
        cur.execute(
            """
            UPDATE mobile_news_submissions
            SET status='approved',
                approved_at=%s,
                admin_note=%s,
                updated_at=%s,
                wp_post_id=%s,
                wp_post_url=%s
            WHERE id=%s
            """,
            (
                now,
                (admin_note or "").strip()[:500],
                now,
                int(pub.get("post_id") or 0),
                (pub.get("link") or "").strip(),
                int(submission_id),
            ),
        )
        conn.commit()
        _invalidate_discover_cache()
        return {
            "ok": True,
            "submission_id": int(submission_id),
            "wp_post_id": int(pub.get("post_id") or 0),
            "wp_post_url": (pub.get("link") or "").strip(),
        }
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=500, detail=f"Onaylama hatası: {e}")
    finally:
        conn.close()


@router.post("/manage/items/{submission_id}/reject", summary="Super admin: haberi reddet")
def reject_manage_news_item(
    submission_id: int,
    admin_note: str = Form(""),
    authorization: Optional[str] = Header(default=None),
):
    conn = _db_conn()
    try:
        _require_super_admin_account(conn, authorization)
        cur = conn.cursor()
        cur.execute(
            """
            UPDATE mobile_news_submissions
            SET status='rejected',
                admin_note=%s,
                updated_at=%s
            WHERE id=%s
            """,
            (
                (admin_note or "").strip()[:500],
                _iso_now(),
                int(submission_id),
            ),
        )
        conn.commit()
        return {"ok": True, "submission_id": int(submission_id)}
    except HTTPException:
        conn.rollback()
        raise
    finally:
        conn.close()


@router.post("/manage/items/{submission_id}/delete", summary="Editör/Super admin: haberi sil")
def delete_manage_news_item(
    submission_id: int,
    authorization: Optional[str] = Header(default=None),
):
    conn = _db_conn()
    try:
        actor = _require_editor_account(conn, authorization)
        role = (actor.get("role") or "").strip().lower()
        account_id = int(actor["account_id"])
        cur = conn.cursor()
        cur.execute(
            """
            SELECT id, submitter_account_id, COALESCE(wp_post_id,0) AS wp_post_id, COALESCE(cover_path,'') AS cover_path
            FROM mobile_news_submissions
            WHERE id=%s
            LIMIT 1
            """,
            (int(submission_id),),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Haber bulunamadı")
        owner_id = int(row.get("submitter_account_id") or 0)
        if role != "super_admin" and owner_id != account_id:
            raise HTTPException(status_code=403, detail="Bu haberi silme yetkiniz yok")

        wp_post_id = int(row.get("wp_post_id") or 0)
        if wp_post_id > 0:
            _wp_delete_post(wp_post_id)
        cur.execute("DELETE FROM mobile_news_submissions WHERE id=%s", (int(submission_id),))
        conn.commit()
        _invalidate_discover_cache()
        _delete_cover_file((row.get("cover_path") or "").strip())
        return {"ok": True, "submission_id": int(submission_id), "wp_deleted": wp_post_id > 0}
    except HTTPException:
        conn.rollback()
        raise
    finally:
        conn.close()


@admin_router.get("/submissions", summary="Panel admin: haber talepleri")
def admin_list_news_submissions(
    status: str = "pending",
    x_admin_token: Optional[str] = Header(default=None),
):
    _require_admin(x_admin_token)
    status_val = (status or "pending").strip().lower()
    if status_val not in {"pending", "approved", "rejected", "all"}:
        status_val = "pending"
    conn = _db_conn()
    try:
        _prune_missing_wp_posts(conn)
        cur = conn.cursor()
        if status_val == "all":
            cur.execute(
                """
                SELECT *
                FROM mobile_news_submissions
                ORDER BY created_at DESC
                LIMIT 300
                """
            )
        else:
            cur.execute(
                """
                SELECT *
                FROM mobile_news_submissions
                WHERE status=%s
                ORDER BY created_at DESC
                LIMIT 300
                """,
                (status_val,),
            )
        rows = cur.fetchall() or []
        out: List[Dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            cp = (item.get("cover_path") or "").strip()
            item["cover_url"] = cp if cp.startswith("http") else (_cover_url(cp) if cp and _cover_exists(cp) else "")
            out.append(item)
        return {"items": out}
    finally:
        conn.close()


@admin_router.post("/submissions/{submission_id}/approve", summary="Panel admin: haberi onayla")
def admin_approve_news_submission(
    submission_id: int,
    admin_note: str = Form(""),
    x_admin_token: Optional[str] = Header(default=None),
):
    _require_admin(x_admin_token)
    conn = _db_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT *
            FROM mobile_news_submissions
            WHERE id=%s
            FOR UPDATE
            LIMIT 1
            """,
            (int(submission_id),),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Haber bulunamadı")
        if (row.get("status") or "").strip().lower() == "approved" and int(row.get("wp_post_id") or 0) > 0:
            conn.commit()
            return {
                "ok": True,
                "submission_id": int(submission_id),
                "wp_post_id": int(row.get("wp_post_id") or 0),
                "wp_post_url": (row.get("wp_post_url") or "").strip(),
            }
        pub = _wp_publish_post(
            conn,
            submission_id=submission_id,
            title=(row.get("title") or "").strip(),
            body_text=(row.get("body_text") or "").strip(),
            default_language=_normalize_news_language(row.get("default_language")),
            translations=row.get("translations") if isinstance(row.get("translations"), dict) else {},
            source_link=(row.get("source_link") or "").strip(),
            submitter_name=(row.get("submitter_name") or "").strip(),
            submitter_account_id=int(row.get("submitter_account_id") or 0),
            cover_path=(row.get("cover_path") or "").strip(),
            cover_credit=(row.get("cover_credit") or "").strip(),
        )
        now = _iso_now()
        cur.execute(
            """
            UPDATE mobile_news_submissions
            SET status='approved',
                approved_at=%s,
                admin_note=%s,
                updated_at=%s,
                wp_post_id=%s,
                wp_post_url=%s
            WHERE id=%s
            """,
            (
                now,
                (admin_note or "").strip()[:500],
                now,
                int(pub.get("post_id") or 0),
                (pub.get("link") or "").strip(),
                int(submission_id),
            ),
        )
        conn.commit()
        _invalidate_discover_cache()
        return {"ok": True, "submission_id": int(submission_id), "wp_post_url": (pub.get("link") or "").strip()}
    finally:
        conn.close()


@admin_router.post("/submissions/{submission_id}/reject", summary="Panel admin: haberi reddet")
def admin_reject_news_submission(
    submission_id: int,
    admin_note: str = Form(""),
    x_admin_token: Optional[str] = Header(default=None),
):
    _require_admin(x_admin_token)
    conn = _db_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            UPDATE mobile_news_submissions
            SET status='rejected',
                admin_note=%s,
                updated_at=%s
            WHERE id=%s
            """,
            (
                (admin_note or "").strip()[:500],
                _iso_now(),
                int(submission_id),
            ),
        )
        conn.commit()
        return {"ok": True, "submission_id": int(submission_id)}
    finally:
        conn.close()


@admin_router.post("/submissions/{submission_id}/delete", summary="Panel admin: haberi sil")
def admin_delete_news_submission(
    submission_id: int,
    x_admin_token: Optional[str] = Header(default=None),
):
    _require_admin(x_admin_token)
    conn = _db_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT id, COALESCE(wp_post_id,0) AS wp_post_id, COALESCE(cover_path,'') AS cover_path
            FROM mobile_news_submissions
            WHERE id=%s
            LIMIT 1
            """,
            (int(submission_id),),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Haber bulunamadı")

        wp_post_id = int(row.get("wp_post_id") or 0)
        if wp_post_id > 0:
            _wp_delete_post(wp_post_id)
        cur.execute("DELETE FROM mobile_news_submissions WHERE id=%s", (int(submission_id),))
        conn.commit()
        _invalidate_discover_cache()
        _delete_cover_file((row.get("cover_path") or "").strip())
        return {"ok": True, "submission_id": int(submission_id), "wp_deleted": wp_post_id > 0}
    except HTTPException:
        conn.rollback()
        raise
    finally:
        conn.close()


@router.get("/submission-cover/{filename}", include_in_schema=False)
def get_news_submission_cover(filename: str):
    safe = os.path.basename(filename)
    p1 = os.path.join(UPLOAD_DIR, safe)
    p2 = os.path.join(ALT_UPLOAD_DIR, safe)
    if os.path.exists(p2):
        return FileResponse(p2)
    if os.path.exists(p1):
        return FileResponse(p1)
    raise HTTPException(status_code=404, detail="cover not found")
