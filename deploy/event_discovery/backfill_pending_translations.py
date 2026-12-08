#!/usr/bin/env python3
"""Generate and apply tr/en/es translations for pending Instagram events."""

import argparse
import json
import os
import sys
import urllib.request

import psycopg2
from psycopg2.extras import RealDictCursor


LANGUAGES = ("tr", "en", "es")


def load_env(path):
    with open(path, encoding="utf-8") as stream:
        for raw_line in stream:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1]
            os.environ.setdefault(key.strip(), value)


def pending_events(conn):
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """
            SELECT s.id, s.event_name, s.description, s.program_text,
                   s.default_language, s.city, s.venue, s.organizer_name
            FROM mobile_event_submissions s
            WHERE s.status='pending' AND COALESCE(s.source_type,'')='instagram'
              AND (
                SELECT COUNT(DISTINCT t.language_code)
                FROM mobile_event_translations t
                WHERE t.submission_id=s.id
                  AND BTRIM(COALESCE(t.event_name,''))<>''
                  AND BTRIM(COALESCE(t.description,''))<>''
              ) < 3
            ORDER BY s.id
            """
        )
        return [dict(row) for row in cur.fetchall()]


def generate(events):
    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY eksik")
    prompt = f"""
Asagidaki dans etkinligi kayitlarini Turkce, Ingilizce ve Ispanyolca olarak hazirla.
Yalniz verilen bilgileri cevir; yeni tarih, mekan, program veya iletisim bilgisi uydurma.
Ozel adlari ve marka adlarini koru. Her aciklama ilgili dilde dogal ve anlasilir olmali.
Her id icin tr, en ve es zorunludur. Her dilde event_name, description ve program_text dondur.
Kaynak program_text bos ise ceviride de bos kalabilir.

JSON bicimi:
{{"items":[{{"id":123,"translations":{{"tr":{{"event_name":"...","description":"...","program_text":""}},"en":{{"event_name":"...","description":"...","program_text":""}},"es":{{"event_name":"...","description":"...","program_text":""}}}}}}]}}

KAYITLAR:
{json.dumps(events, ensure_ascii=False, default=str)}
""".strip()
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
    }
    request = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"content-type": "application/json", "x-goog-api-key": api_key},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=180) as response:
        raw = json.loads(response.read().decode("utf-8"))
    parts = (((raw.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
    text = "".join(str(part.get("text") or "") for part in parts).strip()
    result = json.loads(text)
    items = result.get("items") if isinstance(result, dict) else None
    if not isinstance(items, list):
        raise RuntimeError("Gemini yaniti gecersiz")
    return items


def validate(items, expected_ids):
    validated = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        event_id = int(item.get("id") or 0)
        if event_id not in expected_ids:
            continue
        translations = item.get("translations")
        if not isinstance(translations, dict):
            continue
        normalized = {}
        for language in LANGUAGES:
            content = translations.get(language)
            if not isinstance(content, dict):
                raise RuntimeError(f"#{event_id} {language} cevirisi eksik")
            event_name = str(content.get("event_name") or "").strip()
            description = str(content.get("description") or "").strip()
            program_text = str(content.get("program_text") or "").strip()
            if len(event_name) < 3 or len(description) < 20:
                raise RuntimeError(f"#{event_id} {language} metni eksik")
            normalized[language] = {
                "event_name": event_name[:500],
                "description": description[:10000],
                "program_text": program_text[:10000],
            }
        validated[event_id] = normalized
    missing = sorted(expected_ids - set(validated))
    if missing:
        raise RuntimeError(f"Eksik etkinlikler: {missing}")
    return validated


def apply_translations(conn, events, translations_by_id):
    defaults = {int(row["id"]): str(row.get("default_language") or "tr") for row in events}
    with conn.cursor() as cur:
        for event_id, translations in translations_by_id.items():
            default_language = defaults[event_id]
            if default_language not in LANGUAGES:
                default_language = "tr"
            base = translations[default_language]
            cur.execute(
                """
                UPDATE mobile_event_submissions
                SET event_name=%s, description=%s, program_text=%s
                WHERE id=%s AND status='pending'
                """,
                (base["event_name"], base["description"], base["program_text"], event_id),
            )
            if cur.rowcount != 1:
                raise RuntimeError(f"#{event_id} artik beklemede degil")
            for language, content in translations.items():
                cur.execute(
                    """
                    INSERT INTO mobile_event_translations
                        (submission_id, language_code, event_name, description, program_text, updated_at)
                    VALUES (%s,%s,%s,%s,%s,NOW())
                    ON CONFLICT (submission_id, language_code) DO UPDATE SET
                        event_name=EXCLUDED.event_name,
                        description=EXCLUDED.description,
                        program_text=EXCLUDED.program_text,
                        updated_at=NOW()
                    """,
                    (event_id, language, content["event_name"], content["description"], content["program_text"]),
                )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--generate", metavar="PATH")
    parser.add_argument("--apply", metavar="PATH")
    args = parser.parse_args()
    if bool(args.generate) == bool(args.apply):
        raise SystemExit("--generate veya --apply seceneklerinden biri kullanilmali")

    load_env("/home/ubuntu/mobil_backend/.env")
    load_env("/home/ubuntu/dansmagazin-event-worker/.env")
    conn = psycopg2.connect(os.environ["DATABASE_URL"])
    try:
        events = pending_events(conn)
        expected_ids = {int(row["id"]) for row in events}
        if args.generate:
            translations = validate(generate(events), expected_ids)
            output = {"events": events, "translations": translations}
            with open(args.generate, "w", encoding="utf-8") as stream:
                json.dump(output, stream, ensure_ascii=False, indent=2, default=str)
                stream.write("\n")
            print(json.dumps({"generated": len(translations), "ids": sorted(translations)}, ensure_ascii=False))
            return

        with open(args.apply, encoding="utf-8") as stream:
            proposal = json.load(stream)
        proposal_events = proposal.get("events") or []
        proposal_ids = {int(row["id"]) for row in proposal_events}
        if proposal_ids != expected_ids:
            raise RuntimeError("Bekleyen etkinlik listesi degisti; uygulama durduruldu")
        translations = validate(
            [{"id": event_id, "translations": value} for event_id, value in (proposal.get("translations") or {}).items()],
            expected_ids,
        )
        apply_translations(conn, events, translations)
        conn.commit()
        print(json.dumps({"updated": len(translations), "ids": sorted(translations)}, ensure_ascii=False))
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()
