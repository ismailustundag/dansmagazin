"""Registration-bound guest checkout; no account or browser-supplied prices."""
import hashlib
import hmac
import json
import os
import re
import time
import uuid
import httpx

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field
from app.utils import get_db_connection

router = APIRouter(prefix="/competition", tags=["Competition payment"])
SOURCE = "adf-competition-registration-2026"

def sync_verified_registration(invoice_id: str, payload: dict) -> dict:
    """Deliver a bank-verified payment to ADF, independently of the browser."""
    reference=payload.get('competition_registration')
    if not reference:
        return {'ok':True,'skipped':True}
    if payload.get('competition_synced_at'):
        return {'ok':True,'already_delivered':True}
    secret=os.getenv('ADF_COMPETITION_PAYMENT_SECRET','')
    if not secret:
        return {'ok':False}
    event={'reference':reference,'invoice':invoice_id,'token':payload.get('competition_token',''),'status':'paid','amount':'1000.00','currency':'TRY','expires':int(time.time())+300}
    raw=json.dumps(event,separators=(',',':')).encode()
    signature=hmac.new(secret.encode(),raw,hashlib.sha256).hexdigest()
    try:
        response=httpx.post('https://ankaradansfestivali.com/yarisma/payment-notify.php',content=raw,headers={'Content-Type':'application/json','X-Registration-Signature':signature},timeout=45)
        data=response.json()
        if response.status_code!=200 or not data.get('ok'):
            return {'ok':False}
        conn=get_db_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("UPDATE static_payment_orders SET payload=payload || jsonb_build_object('competition_synced_at',NOW()::text) WHERE invoice_id=%s",(invoice_id,))
            conn.commit()
        finally:conn.close()
        return {'ok':True}
    except Exception:
        return {'ok':False}

class RegistrationPayment(BaseModel):
    reference: str = Field(pattern=r"^ADF-[A-F0-9]{10}$")
    email: str = Field(min_length=3, max_length=254)
    name: str = Field(min_length=2, max_length=80)
    surname: str = Field(min_length=2, max_length=80)
    expires: int
    token: str = Field(pattern=r"^[a-f0-9]{64}$")

@router.post("/start")
def start_registration_payment(body: RegistrationPayment, x_registration_signature: str = Header(default="")):
    from app.routers.payments import _ensure_table, _is_configured
    secret = os.getenv("ADF_COMPETITION_PAYMENT_SECRET", "")
    message = f"{body.reference}|{body.email}|{body.name}|{body.surname}|{body.expires}|{body.token}"
    expected = hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()
    if not secret or not hmac.compare_digest(expected, x_registration_signature) or not time.time() < body.expires < time.time() + 600:
        raise HTTPException(403, "Registration payment authorization expired")
    if not _is_configured():
        raise HTTPException(503, "Payment provider unavailable")
    _ensure_table()
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            # Serialize retries for one registration, including concurrent requests.
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (body.reference,))
            cur.execute("SELECT invoice_id, status FROM static_payment_orders WHERE payload->>'competition_registration'=%s AND status IN ('pending','paid') ORDER BY id DESC LIMIT 1", (body.reference,))
            existing = cur.fetchone()
            if existing:
                conn.commit()
                return {"invoice_id": existing["invoice_id"], "status": existing["status"]}
            cur.execute("SELECT p.id, v.id AS variation_id, v.price, v.name FROM commerce_products p JOIN commerce_variations v ON v.product_id=p.id WHERE p.source_type='competition' AND p.source_product_id=%s AND p.is_active=TRUE AND v.is_active=TRUE LIMIT 1", (SOURCE,))
            product = cur.fetchone()
            if not product or float(product['price']) != 1000:
                raise HTTPException(503, "Competition product unavailable")
            invoice = f"DM-{uuid.uuid4().hex}"
            payload = {"amount": 1000, "currency": "TRY", "email": body.email, "name": body.name, "surname": body.surname,
                       "competition_registration": body.reference, "competition_token": body.token,
                       "items": [{"name": product['name'], "price": 1000, "quantity": 1, "product_id": SOURCE,
                                  "catalog_variation_id": product['variation_id'], "variation_id": product['variation_id'],
                                  "registration_reference": body.reference}]}
            cur.execute("INSERT INTO static_payment_orders(invoice_id,amount,currency,customer_email,payload) VALUES(%s,1000,'TRY',%s,%s::jsonb)", (invoice,body.email,json.dumps(payload)))
        conn.commit()
        return {"invoice_id": invoice, "status": "pending"}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

@router.get("/status")
def registration_payment_status(invoice_id: str, reference: str, token: str):
    from app.routers.payments import halkode_payment_status
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT payload, status FROM static_payment_orders WHERE invoice_id=%s", (invoice_id,))
            row = cur.fetchone()
        payload = row['payload'] if row else {}
        if not isinstance(payload, dict) or payload.get('competition_registration') != reference or not hmac.compare_digest(str(payload.get('competition_token','')),token):
            raise HTTPException(404, "Payment not found")
    finally:
        conn.close()
    # The return handler already checked these states against the provider.
    # A subsequent provider outage must not hide a verified payment.
    if row['status']=='failed':
        return {'ok': True, 'invoice_id': invoice_id, 'status': row['status']}
    if row['status']=='paid' and payload.get('provider_verification',{}).get('state')=='paid':
        sync_verified_registration(invoice_id,payload)
        return {'ok':True,'invoice_id':invoice_id,'status':'paid'}
    try:
        return halkode_payment_status(invoice_id)
    except HTTPException as error:
        if error.status_code not in {502, 503, 504}:
            raise
        return {'ok': True, 'invoice_id': invoice_id, 'status': 'pending', 'verification_pending': True}
