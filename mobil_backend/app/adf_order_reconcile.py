"""Retry delivery of paid Ankara Dans Festivali sales without creating a new charge."""
import json
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / '.env')

from app.routers.payments import _sync_adf_site_order
from app.utils import get_db_connection


LOCK_ID = 724601107
MAX_ORDERS = 100


def is_adf_order(payload: dict) -> bool:
    for item in payload.get('items', []):
        if not isinstance(item, dict):
            continue
        product_id = item.get('ticket_product_id') or item.get('product_id') or ''
        if str(product_id).strip() == '3761':
            return True
    return False


def mark_result(conn, invoice_id: str, outcome: dict) -> None:
    if outcome.get('ok') and not outcome.get('skipped'):
        patch = {
            'adf_site_synced_at': 'now',
            'adf_site_sync_result': 'ok',
        }
    else:
        patch = {
            'adf_site_sync_last_error': str(outcome.get('error') or outcome.get('status_code') or 'delivery failed')[:240],
            'adf_site_sync_result': 'failed',
        }
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE static_payment_orders
            SET payload = payload || %s::jsonb || jsonb_build_object('adf_site_sync_last_checked_at', NOW()::text),
                updated_at = NOW()
            WHERE invoice_id = %s
            """,
            (json.dumps(patch), invoice_id),
        )
    conn.commit()


def main() -> None:
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT pg_try_advisory_lock(%s) AS acquired', (LOCK_ID,))
            if not cur.fetchone()['acquired']:
                return
            cur.execute(
                """
                SELECT invoice_id, payload
                FROM static_payment_orders
                WHERE status = 'paid'
                  AND created_at > NOW() - INTERVAL '30 days'
                  AND NOT (payload ? 'competition_registration')
                  AND NOT (payload ? 'adf_site_synced_at')
                ORDER BY updated_at ASC
                LIMIT %s
                """,
                (MAX_ORDERS,),
            )
            rows = cur.fetchall()

        results = {'checked': 0, 'synced': 0, 'failed': 0, 'skipped': 0}
        for row in rows:
            payload = row.get('payload') or {}
            if isinstance(payload, str):
                payload = json.loads(payload)
            if not isinstance(payload, dict) or not is_adf_order(payload):
                continue
            results['checked'] += 1
            try:
                outcome = _sync_adf_site_order(str(row['invoice_id']), payload, 'processing')
                mark_result(conn, str(row['invoice_id']), outcome)
                if outcome.get('ok') and not outcome.get('skipped'):
                    results['synced'] += 1
                elif outcome.get('skipped'):
                    results['skipped'] += 1
                else:
                    results['failed'] += 1
            except Exception:
                conn.rollback()
                mark_result(conn, str(row['invoice_id']), {'error': 'unexpected reconciliation error'})
                results['failed'] += 1
        print(json.dumps(results), flush=True)
    finally:
        conn.close()


if __name__ == '__main__':
    main()
