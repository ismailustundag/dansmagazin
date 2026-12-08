#!/usr/bin/env python3
"""Validate discovery candidates and import real future events as panel drafts."""

import argparse
import json
import os
import sqlite3
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone


BASE = os.path.dirname(__file__)
DB = os.path.abspath(os.path.join(BASE, os.getenv("DB_PATH", "./dansmagazin_discovery.sqlite3")))
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
ALLOWED_EVENT_KINDS = {"dance_night", "festival", "competition", "promo_lesson"}


def row_value(row, key, default=""):
    try:
        return row[key]
    except (KeyError, IndexError):
        return default


def now():
    return datetime.now(timezone.utc).isoformat()


def ensure_review_columns(db):
    columns = {row[1] for row in db.execute("pragma table_info(media_items)")}
    if "review_note" not in columns:
        db.execute("alter table media_items add column review_note text")
    if "reviewed_at" not in columns:
        db.execute("alter table media_items add column reviewed_at text")
    if "submission_id" not in columns:
        db.execute("alter table media_items add column submission_id integer")
    if "media_url" not in columns:
        db.execute("alter table media_items add column media_url text")
    if "thumbnail_url" not in columns:
        db.execute("alter table media_items add column thumbnail_url text")
    db.commit()


def request_json(url, *, payload=None, headers=None, timeout=90):
    body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    attempts = max(1, int(os.getenv("MODEL_ATTEMPTS", "2")))
    last_error = None
    for attempt in range(1, attempts + 1):
        request = urllib.request.Request(url, data=body, headers=headers or {}, method="POST" if body else "GET")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:1000]
            if exc.code < 500 and exc.code != 429:
                raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
            last_error = RuntimeError(f"HTTP {exc.code}: {detail}")
        except (TimeoutError, urllib.error.URLError) as exc:
            last_error = exc
        if attempt < attempts:
            time.sleep(2 * attempt)
    raise RuntimeError(f"Istek basarisiz: {type(last_error).__name__}") from last_error


def extract_json_text(response):
    candidates = response.get("candidates") or []
    if not candidates:
        raise RuntimeError("Gemini yanıtında aday bulunamadı")
    parts = ((candidates[0].get("content") or {}).get("parts") or [])
    text = "".join(str(part.get("text") or "") for part in parts).strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    parsed = json.loads(text)
    return parsed.get("items") if isinstance(parsed, dict) else parsed


def validate_candidates(rows):
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY eksik")
    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
    today = date.today().isoformat()
    compact = [
        {
            "media_id": row["media_id"],
            "source_account": row["source_account"],
            "permalink": row["permalink"],
            "published_at": row["published_at"],
            "caption": (row["caption"] or "")[:3000],
        }
        for row in rows
    ]
    prompt = f"""
Bugun {today}. Asagidaki Instagram paylasimlarini DansMagazin etkinlik paneli icin incele.
Yalniz paylasim metninde adi, gelecekteki tarihi ve sehri acikca bulunan gercek dans etkinliklerini valid=true yap.
Gecmis etkinlik, ders tanitimi olmayan genel video, kisi tanitimi, urun reklami, tarih/sehir belirsiz paylasim,
tekrar paylasim veya varsayim gerektiren kayit valid=false olmali. Bilgi uydurma.

Her media_id icin tek sonuc dondur. JSON bicimi:
{{"items":[{{"media_id":"...","valid":false,"reason":"..."}}]}}
Gecerli kayitta ayrica event_date (YYYY-MM-DD), start_at, end_at, venue, city,
country_code (ISO-2), event_kind (dance_night|festival|competition|promo_lesson), dance_styles (liste),
organizer_name ve kaynak metnin gercek dili olan source_language (tr|en|es) alanlarini dondur.
start_at/end_at bilinmiyorsa bos birak. Bilgileri uydurmadan ayni etkinlik metnini uc dilde hazirla:
translations nesnesinde tr, en ve es anahtarlari zorunlu olsun. Her dilde event_name, description ve
program_text alanlarini dondur. description ilgili anahtarin dilinde yazilmali; Turkce metni en veya es
alanina koyma. program bilgisi yoksa program_text bos olabilir. Iletisim ve bilet bilgilerini koru.

Ornek ceviri yapisi:
"translations": {{
  "tr": {{"event_name":"...","description":"...","program_text":""}},
  "en": {{"event_name":"...","description":"...","program_text":""}},
  "es": {{"event_name":"...","description":"...","program_text":""}}
}}

PAYLASIMLAR:
{json.dumps(compact, ensure_ascii=False)}
""".strip()
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
    }
    response = request_json(
        GEMINI_URL.format(model=model),
        payload=payload,
        headers={"content-type": "application/json", "x-goog-api-key": api_key},
        timeout=max(30, int(os.getenv("GEMINI_TIMEOUT_SECONDS", "90"))),
    )
    items = extract_json_text(response)
    if not isinstance(items, list):
        raise RuntimeError("Gemini JSON listesi gecersiz")
    return {str(item.get("media_id") or ""): item for item in items if isinstance(item, dict)}


def normalized_payload(row, result):
    event_date = str(result.get("event_date") or "").strip()[:10]
    try:
        parsed_date = date.fromisoformat(event_date)
    except ValueError:
        return None, "Gecersiz etkinlik tarihi"
    if parsed_date < date.today():
        return None, "Etkinlik tarihi gecmiste"
    language = str(result.get("source_language") or "en").strip().lower()
    if language not in {"tr", "en", "es"}:
        language = "en"
    raw_translations = result.get("translations")
    if not isinstance(raw_translations, dict):
        return None, "Ceviri eksik: uc dilli etkinlik metni bulunamadi"
    translations = {}
    for code in ("tr", "en", "es"):
        raw_content = raw_translations.get(code)
        if not isinstance(raw_content, dict):
            return None, f"Ceviri eksik: {code} etkinlik metni bulunamadi"
        translated_name = str(raw_content.get("event_name") or "").strip()
        translated_description = str(raw_content.get("description") or "").strip()
        if len(translated_name) < 3 or len(translated_description) < 20:
            return None, f"Ceviri eksik: {code} etkinlik adi veya aciklamasi yetersiz"
        translations[code] = {
            "event_name": translated_name[:500],
            "description": translated_description[:10000],
            "program_text": str(raw_content.get("program_text") or "").strip()[:10000],
        }
    source_content = translations[language]
    name = source_content["event_name"]
    city = str(result.get("city") or "").strip()
    if len(name) < 3 or not city:
        return None, "Etkinlik adi veya sehir eksik"
    kind = str(result.get("event_kind") or "festival").strip().lower()
    if kind not in ALLOWED_EVENT_KINDS:
        kind = "festival"
    def event_datetime(value):
        normalized = str(value or "").strip()
        if len(normalized) == 5 and normalized[2] == ":":
            return f"{event_date}T{normalized}:00"
        return normalized
    start_at = event_datetime(result.get("start_at"))
    end_at = event_datetime(result.get("end_at"))
    end_was_time_only = len(str(result.get("end_at") or "").strip()) == 5
    if start_at and end_at and end_was_time_only:
        try:
            start_dt = datetime.fromisoformat(start_at)
            end_dt = datetime.fromisoformat(end_at)
            if end_dt <= start_dt:
                end_at = (end_dt + timedelta(days=1)).isoformat(timespec="seconds")
        except ValueError:
            pass
    styles = result.get("dance_styles") or []
    if not isinstance(styles, list):
        styles = [str(styles)] if str(styles).strip() else []
    return {
        "external_id": f"instagram:{row['media_id']}",
        "source_url": row["permalink"],
        "event_name": name,
        "description": source_content["description"],
        "event_date": event_date,
        "start_at": start_at,
        "end_at": end_at,
        "venue": str(result.get("venue") or "").strip(),
        "city": city,
        "country_code": str(result.get("country_code") or "").strip().upper()[:2],
        "city_id": "",
        "event_kind": kind,
        "dance_styles": [str(item).strip() for item in styles if str(item).strip()],
        "organizer_name": str(result.get("organizer_name") or row["source_account"] or "").strip(),
        "program_text": source_content["program_text"],
        "cover_image_url": str(row_value(row, "thumbnail_url") or row_value(row, "media_url") or "").strip(),
        "source_language": language,
        "translations": translations,
        "status": "pending",
    }, ""


def import_draft(payload):
    endpoint = os.getenv("EVENT_IMPORT_URL", "http://127.0.0.1:8100/admin/events/import").strip()
    token = os.getenv("MOBILE_ADMIN_TOKEN", "").strip()
    if not token:
        raise RuntimeError("MOBILE_ADMIN_TOKEN eksik")
    return request_json(
        endpoint,
        payload=payload,
        headers={"content-type": "application/json", "x-admin-token": token},
        timeout=30,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=int(os.getenv("CANDIDATE_IMPORT_LIMIT", "60")))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if os.getenv("IMPORT_CANDIDATES", "false").lower() != "true":
        print("candidate import disabled")
        return

    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    ensure_review_columns(db)
    rows = db.execute(
        """
        select media_id, source_account, permalink, caption, published_at, local_score,
               media_url, thumbnail_url
        from media_items
        where status='local_candidate'
        order by coalesce(published_at, first_seen_at) desc
        limit ?
        """,
        (max(1, min(args.limit, 200)),),
    ).fetchall()
    if not rows:
        print("candidate import: no local candidates")
        db.close()
        return

    imported = filtered = failed = 0
    batch_size = max(1, min(int(os.getenv("MODEL_BATCH_SIZE", "20")), 30))
    for offset in range(0, len(rows), batch_size):
        batch = rows[offset : offset + batch_size]
        results = validate_candidates(batch)
        for row in batch:
            result = results.get(str(row["media_id"]))
            if not result:
                failed += 1
                continue
            if not bool(result.get("valid")):
                filtered += 1
                if not args.dry_run:
                    db.execute(
                        "update media_items set status='ai_filtered',review_note=?,reviewed_at=? where media_id=?",
                        (str(result.get("reason") or "AI filtresi")[:500], now(), row["media_id"]),
                    )
                continue
            payload, error = normalized_payload(row, result)
            if not payload:
                translation_retry = error.startswith("Ceviri eksik:")
                if translation_retry:
                    failed += 1
                else:
                    filtered += 1
                if not args.dry_run and translation_retry:
                    db.execute(
                        "update media_items set review_note=?,reviewed_at=? where media_id=?",
                        (error[:500], now(), row["media_id"]),
                    )
                elif not args.dry_run:
                    db.execute(
                        "update media_items set status='ai_filtered',review_note=?,reviewed_at=? where media_id=?",
                        (error[:500], now(), row["media_id"]),
                    )
                continue
            if args.dry_run:
                print(json.dumps({"candidate": row["media_id"], "payload": payload}, ensure_ascii=False))
                continue
            try:
                response = import_draft(payload)
                submission_id = int(response.get("id") or 0)
                if submission_id <= 0:
                    raise RuntimeError("Panel gecersiz taslak kimligi dondurdu")
                db.execute(
                    "update media_items set status='imported',submission_id=?,review_note=?,reviewed_at=? where media_id=?",
                    (submission_id, "Panelde onay bekliyor", now(), row["media_id"]),
                )
                imported += 1
            except Exception as exc:
                failed += 1
                db.execute(
                    "update media_items set review_note=?,reviewed_at=? where media_id=?",
                    (f"Import hatasi: {type(exc).__name__}"[:500], now(), row["media_id"]),
                )
        db.commit()
    db.close()
    print(f"candidate import complete: reviewed={len(rows)} imported={imported} filtered={filtered} failed={failed} dry_run={args.dry_run}")


if __name__ == "__main__":
    main()
