"""Retry bank verification and registration delivery; never create charges."""
import json
from pathlib import Path
from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent / '.env')
from app.utils import get_db_connection
from app.routers.payments import halkode_payment_status

def main():
    lock=get_db_connection()
    try:
        with lock.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(724601106) AS acquired")
            if not cur.fetchone()['acquired']:return
            cur.execute("SELECT invoice_id FROM static_payment_orders WHERE payload ? 'competition_registration' AND created_at>NOW()-INTERVAL '7 days' AND ((status='pending' AND payload ? 'payment_submitted_at') OR (status='paid' AND NOT(payload ? 'competition_synced_at'))) ORDER BY updated_at ASC LIMIT 40")
            rows=cur.fetchall()
        results={'checked':0,'paid':0,'pending':0,'failed':0,'errors':0}
        for row in rows:
            try:
                result=halkode_payment_status(row['invoice_id'])
                results['checked']+=1
                state=result.get('status','pending')
                if state in results:results[state]+=1
            except Exception:results['errors']+=1
        print(json.dumps(results),flush=True)
    finally:lock.close()

if __name__=='__main__':main()
