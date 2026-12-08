"""Ticket email delivery kept separate from the event router for safe rollout."""

import html
import logging
import os
import smtplib
import ssl
from datetime import datetime, timedelta
from email.message import EmailMessage
from io import BytesIO
from pathlib import Path

import qrcode

logger = logging.getLogger("mobil_backend.ticket_email")
EMAIL_ASSET_DIR = Path(__file__).with_name("email_assets")


def _is_adf_event(event_name):
    normalized = str(event_name or "").casefold()
    return "ankara dans fest" in normalized


def _display_date(value):
    raw = str(value or "").strip()
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return raw or "Belirtilmedi"
    months = (
        "Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
        "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık",
    )
    return f"{parsed.day} {months[parsed.month - 1]} {parsed.year}"


def _adf_ticket_attendance_date(event_date, ticket_label, event_name=""):
    """Return the selected festival day for Day/Party Pass tickets, when present."""
    if not _is_adf_event(event_name):
        return ""
    normalized = str(ticket_label or "").casefold()
    if "day pass" not in normalized and "daypass" not in normalized and "party pass" not in normalized and "partypass" not in normalized:
        return ""
    weekdays = (
        ("cumartesi", 5),
        ("saturday", 5),
        ("perşembe", 3),
        ("persembe", 3),
        ("thursday", 3),
        ("friday", 4),
        ("sunday", 6),
        ("pazar", 6),
        ("cuma", 4),
    )
    target_weekday = next((weekday for label, weekday in weekdays if label in normalized), None)
    if target_weekday is None:
        return ""
    try:
        start_day = datetime.fromisoformat(str(event_date or "").replace("Z", "+00:00")).date()
    except ValueError:
        return ""
    return (start_day + timedelta(days=(target_weekday - start_day.weekday()) % 7)).isoformat()


def _ticket_type_label(value):
    normalized = str(value or "paid").strip().lower()
    return {
        "paid": "Satın alınan bilet",
        "guest": "Davetli bileti",
        "reward": "Ödül bileti",
        "free": "Ücretsiz bilet",
    }.get(normalized, str(value or "Bilet").strip())


def _asset_bytes(filename):
    path = EMAIL_ASSET_DIR / filename
    try:
        return path.read_bytes()
    except OSError:
        logger.warning("ticket_email_asset_missing path=%s", path)
        return b""


def _email_shell(content, *, is_adf, preheader):
    right_brand = (
        '<img src="cid:adf-logo" width="124" alt="Ankara Dans Festivali" '
        'style="display:block;width:124px;max-width:100%;height:auto;border:0">'
        if is_adf else '<span style="color:#f9b233;font-size:13px;font-weight:700">ETKİNLİK BİLETİ</span>'
    )
    return f"""<!doctype html>
<html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<style>
@media only screen and (max-width:620px){{
  .dm-wrap{{width:100%!important}} .dm-pad{{padding-left:20px!important;padding-right:20px!important}}
  .dm-stack{{display:block!important;width:100%!important}} .dm-poster{{margin:18px auto 0!important}}
  .dm-title{{font-size:27px!important}} .dm-brand-title{{font-size:15px!important}}
}}
</style></head>
<body style="margin:0;padding:0;background:#f3f0ed;font-family:Arial,Helvetica,sans-serif;color:#241b1d">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:transparent">{html.escape(preheader)}</div>
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background:#f3f0ed">
<tr><td align="center" style="padding:24px 12px">
  <table role="presentation" width="640" cellspacing="0" cellpadding="0" border="0" class="dm-wrap" style="width:640px;max-width:640px;background:#ffffff;border-radius:12px;overflow:hidden;box-shadow:0 8px 28px rgba(55,22,26,.10)">
    <tr><td style="background:#2b0b10;padding:15px 24px;border-bottom:4px solid #f28c28">
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0"><tr>
        <td width="72" valign="middle"><img src="cid:dm-logo" width="58" height="58" alt="Dans Magazin" style="display:block;width:58px;height:58px;border:0"></td>
        <td align="center" valign="middle" class="dm-brand-title" style="color:#ffffff;font-size:17px;font-weight:800;line-height:1.25">{'ANKARA DANS FESTİVALİ' if is_adf else 'DANS MAGAZİN'}</td>
        <td width="132" align="right" valign="middle">{right_brand}</td>
      </tr></table>
    </td></tr>
    {content}
    <tr><td align="center" class="dm-pad" style="padding:22px 34px;background:#2b0b10;color:#d8c9cb;font-size:12px;line-height:1.55">
      Bu e-posta bilet işleminiz nedeniyle gönderildi.<br>
      <span style="color:#ffffff;font-weight:700">Dans Magazin</span> &middot; Biletinizi kimseyle paylaşmayın.
    </td></tr>
  </table>
</td></tr></table></body></html>"""


def _customer_html(safe, *, is_adf):
    poster = (
        '<img src="cid:adf-poster" width="136" alt="Ankara Dans Festivali biletleri" '
        'class="dm-poster" style="display:block;width:136px;max-width:100%;height:auto;margin-left:auto;border-radius:8px;border:1px solid #eaded8">'
        if is_adf else ""
    )
    ticket_row = (
        f'<tr><td style="padding:4px 12px 4px 0;color:#a22b3e;font-weight:700">BİLET</td><td>{safe["ticket_label"]}</td></tr>'
        if safe.get("ticket_label") else ""
    )
    content = f"""
    <tr><td class="dm-pad" style="padding:34px 38px 12px">
      <div style="color:#b0182f;font-size:12px;font-weight:800;letter-spacing:1px;text-transform:uppercase">BİLETİNİZ HAZIR</div>
      <h1 class="dm-title" style="margin:7px 0 10px;color:#2b0b10;font-size:32px;line-height:1.15">Dans gecesine hazırsınız</h1>
      <p style="margin:0;color:#66585b;font-size:15px;line-height:1.6">Merhaba <strong style="color:#2b0b10">{safe['name']}</strong>, biletiniz oluşturuldu ve hesabınızla eşleştirildi.</p>
    </td></tr>
    <tr><td class="dm-pad" style="padding:14px 38px 0">
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background:#fff7f1;border:1px solid #f0d9ca;border-radius:10px"><tr>
        <td class="dm-stack" valign="top" style="padding:24px">
          <div style="font-size:20px;font-weight:800;color:#2b0b10;line-height:1.3">{safe['event']}</div>
          <table role="presentation" cellspacing="0" cellpadding="0" border="0" style="margin-top:17px;color:#4f4245;font-size:14px;line-height:1.55">
            {ticket_row}
            <tr><td style="padding:4px 12px 4px 0;color:#a22b3e;font-weight:700">TARIH</td><td>{safe['date']}</td></tr>
            <tr><td style="padding:4px 12px 4px 0;color:#a22b3e;font-weight:700">MEKÂN</td><td>{safe['venue']}</td></tr>
            <tr><td style="padding:4px 12px 4px 0;color:#a22b3e;font-weight:700">BİLET NO</td><td><strong>#{safe['ticket']}</strong></td></tr>
          </table>
        </td>
        <td width="160" align="right" valign="middle" class="dm-stack" style="padding:20px 20px 20px 0">{poster}</td>
      </tr></table>
    </td></tr>
    <tr><td class="dm-pad" style="padding:18px 38px 0">
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background:#b0182f;border-radius:10px"><tr>
        <td style="padding:22px 24px;color:#ffffff">
          <div style="font-size:12px;font-weight:800;letter-spacing:.8px;color:#ffd8b2">BİLETİNİZ HER ZAMAN YANINIZDA</div>
          <div style="font-size:19px;font-weight:800;margin:5px 0 7px">Dans Magazin uygulamasında görün</div>
          <div style="font-size:13px;line-height:1.5;color:#fff3f0">Hesabınıza girerek QR biletinize ve etkinlik bilgilerine ulaşabilirsiniz.</div>
        </td>
        <td width="150" align="center" style="padding:18px 20px 18px 0">
          <a href="{safe['app']}" style="display:inline-block;background:#f7a12d;color:#241216;text-decoration:none;font-size:13px;font-weight:800;padding:12px 16px;border-radius:6px">UYGULAMAYI AÇ</a>
        </td>
      </tr></table>
    </td></tr>
    <tr><td align="center" class="dm-pad" style="padding:27px 38px 32px">
      <div style="font-size:12px;font-weight:800;letter-spacing:.8px;color:#8e777c">GİRİŞ QR BİLETİNİZ</div>
      <img src="cid:ticket-qr" width="164" height="164" alt="Bilet QR kodu" style="display:block;width:164px;height:164px;margin:12px auto 10px;border:10px solid #ffffff;box-shadow:0 0 0 1px #eaded8;border-radius:6px">
      <p style="margin:0;color:#76686b;font-size:12px;line-height:1.5">Giriş sırasında bu kodu görevliye gösterin. Ekran görüntüsünü başkalarıyla paylaşmayın.</p>
    </td></tr>"""
    return _email_shell(content, is_adf=is_adf, preheader=f"{safe['event']} biletiniz ve QR kodunuz hazır.")


def _sales_html(safe, *, is_adf, order_no, ticket_type, order_total, recipient):
    total_row = (
        f'<tr><td style="padding:6px 12px 6px 0;color:#8c7075;font-weight:700">TUTAR</td><td><strong>{html.escape(order_total)} TL</strong></td></tr>'
        if order_total else ""
    )
    ticket_row = (
        f'<tr><td style="padding:6px 12px 6px 0;color:#8c7075;font-weight:700">SEÇENEK</td><td>{safe["ticket_label"]}</td></tr>'
        if safe.get("ticket_label") else ""
    )
    content = f"""
    <tr><td class="dm-pad" style="padding:32px 38px 10px">
      <div style="display:inline-block;background:#eaf8ef;color:#207244;border-radius:999px;padding:7px 11px;font-size:11px;font-weight:800;letter-spacing:.7px">ÖDEME ALINDI</div>
      <h1 class="dm-title" style="margin:12px 0 8px;color:#2b0b10;font-size:30px;line-height:1.15">Yeni bilet satışı</h1>
      <p style="margin:0;color:#66585b;font-size:15px;line-height:1.55"><strong>{safe['event']}</strong> için yeni bir sipariş tamamlandı.</p>
    </td></tr>
    <tr><td class="dm-pad" style="padding:16px 38px 0">
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background:#fff7f1;border:1px solid #f0d9ca;border-radius:10px"><tr>
        <td class="dm-stack" valign="top" style="padding:23px 24px">
          <div style="font-size:12px;font-weight:800;letter-spacing:.7px;color:#b0182f">MÜŞTERİ VE SİPARİŞ</div>
          <div style="margin-top:7px;font-size:20px;font-weight:800;color:#2b0b10">{safe['name']}</div>
          <div style="margin-top:3px;color:#6c5c60;font-size:13px">{html.escape(recipient)}</div>
          <table role="presentation" cellspacing="0" cellpadding="0" border="0" style="margin-top:15px;color:#4f4245;font-size:13px;line-height:1.45">
            <tr><td style="padding:6px 12px 6px 0;color:#8c7075;font-weight:700">SİPARİŞ</td><td>{html.escape(order_no)}</td></tr>
            <tr><td style="padding:6px 12px 6px 0;color:#8c7075;font-weight:700">BİLET</td><td>#{safe['ticket']} &middot; {html.escape(ticket_type)}</td></tr>
            {ticket_row}
            <tr><td style="padding:6px 12px 6px 0;color:#8c7075;font-weight:700">TARIH</td><td>{safe['date']}</td></tr>
            <tr><td style="padding:6px 12px 6px 0;color:#8c7075;font-weight:700">MEKÂN</td><td>{safe['venue']}</td></tr>
            {total_row}
          </table>
        </td>
        <td width="178" align="center" valign="middle" class="dm-stack" style="padding:20px">
          <img src="cid:ticket-qr" width="132" height="132" alt="Bilet QR kodu" style="display:block;width:132px;height:132px;margin:auto;border:8px solid #ffffff;box-shadow:0 0 0 1px #eaded8;border-radius:6px">
          <div style="margin-top:9px;color:#8c7075;font-size:11px;font-weight:700">MÜŞTERİYE GÖNDERİLEN QR</div>
        </td>
      </tr></table>
    </td></tr>
    <tr><td class="dm-pad" style="padding:18px 38px 32px;color:#76686b;font-size:13px;line-height:1.55">
      Müşteriye aynı QR kodunu içeren bilet e-postası gönderildi. Bu bildirim sipariş kontrolü içindir.
    </td></tr>"""
    return _email_shell(content, is_adf=is_adf, preheader=f"{safe['event']} için yeni bilet satışı tamamlandı.")


def _attach_inline_images(message, qr_bytes, *, is_adf, ticket_id):
    html_part = message.get_payload()[-1]
    html_part.add_related(
        qr_bytes, maintype="image", subtype="png", cid="<ticket-qr>",
        filename=f"bilet-{ticket_id}.png", disposition="inline",
    )
    dm_logo = _asset_bytes("dansmagazin-logo.png")
    if dm_logo:
        html_part.add_related(
            dm_logo, maintype="image", subtype="png", cid="<dm-logo>",
            filename="dansmagazin-logo.png", disposition="inline",
        )
    if is_adf:
        adf_logo = _asset_bytes("adf-logo.png")
        poster = _asset_bytes("adf-ticket-poster.jpg")
        if adf_logo:
            html_part.add_related(
                adf_logo, maintype="image", subtype="png", cid="<adf-logo>",
                filename="ankara-dans-festivali-logo.png", disposition="inline",
            )
        if poster:
            html_part.add_related(
                poster, maintype="image", subtype="jpeg", cid="<adf-poster>",
                filename="ankara-dans-festivali-biletleri.jpg", disposition="inline",
            )


def _school_qr_payload(**kwargs):
    from app.routers.profile import _school_qr_payload as build_payload
    return build_payload(**kwargs)


def _send_one(row, *, send_sales_notification=True):
    server = os.getenv("SMTP_SERVER", "").strip()
    username = os.getenv("SMTP_USERNAME", "").strip()
    password = os.getenv("SMTP_PASSWORD", "")
    sender = os.getenv("SMTP_FROM", "").strip() or username
    try:
        port = int(os.getenv("TICKET_SMTP_PORT") or os.getenv("SMTP_PORT", "587"))
    except ValueError:
        port = 587
    recipient = str(row.get("email") or "").strip()
    if not server or not username or not password or not recipient or "@" not in recipient:
        return False, "missing_smtp_or_recipient"
    qr_payload = _school_qr_payload(
        ticket_id=int(row["ticket_id"]), submission_id=int(row["submission_id"]),
        raw_token=str(row["qr_token"] or ""), account_id=int(row["account_id"]),
        event_name=str(row["event_name"] or ""), event_slug=str(row["event_slug"] or ""),
        school_name=str(row.get("school_name") or ""), school_id=int(row.get("school_id") or 0),
    )
    if not qr_payload:
        return False, "empty_qr_payload"
    qr_buffer = BytesIO()
    qrcode.make(qr_payload).save(qr_buffer, format="PNG")
    event_name = str(row.get("event_name") or "DansMagazin etkinliği")
    ticket_id = int(row["ticket_id"])
    app_url = os.getenv("APP_DOWNLOAD_URL", "https://api2.dansmagazin.net/app-download").strip()
    ticket_label = str(row.get("ticket_label") or "").strip()
    attendance_date = str(row.get("attendance_date") or "").strip()
    if not attendance_date:
        attendance_date = _adf_ticket_attendance_date(row.get("event_date"), ticket_label, event_name)
    event_date = _display_date(attendance_date or row.get("event_date"))
    venue = str(row.get("venue") or "Belirtilmedi")
    name = str(row.get("name") or "DansMagazin kullanıcısı")
    is_adf = _is_adf_event(event_name)
    message = EmailMessage()
    message["Subject"] = f"Biletiniz hazır: {event_name}"
    message["From"] = sender
    message["To"] = recipient
    message.set_content(
        f"Merhaba {name},\n\n{event_name} etkinliği için biletiniz hazır.\n"
        f"Bilet no: {ticket_id}\n"
        + (f"Bilet seçeneği: {ticket_label}\n" if ticket_label else "")
        + f"Tarih: {event_date}\nMekan: {venue}\n\n"
        f"QR kodunuz bu e-postadadır. Biletinizi DansMagazin uygulamasında görmek için: {app_url}\n"
    )
    safe = {k: html.escape(str(v or "")) for k, v in {
        "name": name, "event": event_name, "date": event_date, "venue": venue,
        "ticket": ticket_id, "ticket_label": ticket_label, "app": app_url,
    }.items()}
    message.add_alternative(_customer_html(safe, is_adf=is_adf), subtype="html")
    _attach_inline_images(message, qr_buffer.getvalue(), is_adf=is_adf, ticket_id=ticket_id)
    context = ssl.create_default_context()
    client = smtplib.SMTP_SSL(server, port, timeout=20, context=context) if port == 465 else smtplib.SMTP(server, port, timeout=20)
    with client as smtp:
        if port != 465:
            smtp.starttls(context=context)
        smtp.login(username, password)
        smtp.send_message(message)
        if send_sales_notification:
            sales_recipient = os.getenv("SALES_NOTIFICATION_EMAIL", "info@dansmagazin.net").strip()
            if not sales_recipient or "@" not in sales_recipient:
                return True, "customer_sent_sales_recipient_missing"
            order_no = str(row.get("woo_order_id") or "-").strip()
            ticket_type = _ticket_type_label(row.get("ticket_type"))
            order_total = str(row.get("order_total") or "").strip()
            sales_message = EmailMessage()
            sales_message["Subject"] = f"Yeni bilet siparişi: {event_name} - {name}"
            sales_message["From"] = sender
            sales_message["To"] = sales_recipient
            sales_message["Reply-To"] = recipient
            sales_message.set_content(
                f"Yeni bir bilet siparişi oluşturuldu.\n\n"
                f"Müşteri: {name}\nE-posta: {recipient}\nEtkinlik: {event_name}\n"
                f"Tarih: {event_date}\nMekan: {venue}\nSipariş no: {order_no}\n"
                f"Bilet no: {ticket_id}\nBilet türü: {ticket_type}\n"
                + (f"Bilet seçeneği: {ticket_label}\n" if ticket_label else "")
                + (f"Sipariş tutarı: {order_total} TL\n" if order_total else "")
            )
            sales_message.add_alternative(
                _sales_html(
                    safe, is_adf=is_adf, order_no=order_no, ticket_type=ticket_type,
                    order_total=order_total, recipient=recipient,
                ),
                subtype="html",
            )
            _attach_inline_images(
                sales_message, qr_buffer.getvalue(), is_adf=is_adf, ticket_id=ticket_id
            )
            try:
                smtp.send_message(sales_message)
            except Exception as exc:
                logger.exception("sales_notification_email_failed ticket_id=%s order_id=%s", ticket_id, order_no)
                return True, f"customer_sent_sales_failed:{exc}"
    return True, "sent_with_sales_notification" if send_sales_notification else "sent"


def send_ticket_emails_for_notifications(conn, notifications):
    """Best-effort delivery; ticket creation and push notifications must not fail."""
    summary = {"attempted": 0, "sent": 0, "failed": 0, "sales_sent": 0, "sales_failed": 0, "errors": []}
    cur = conn.cursor()
    notified_orders = set()
    for item in notifications or []:
        ticket_id = int(item.get("ticket_id") or 0)
        account_id = int(item.get("account_id") or 0)
        if ticket_id <= 0 or account_id <= 0:
            continue
        summary["attempted"] += 1
        cur.execute(
            """SELECT t.id AS ticket_id, t.account_id, t.submission_id, t.qr_token,
              t.event_slug, t.event_name, t.woo_order_id, t.ticket_type, t.ticket_label, t.attendance_date,
              a.email, a.name, s.event_date, s.venue,
              COALESCE((SELECT spo.amount::text FROM static_payment_orders spo
                        WHERE spo.invoice_id=t.woo_order_id LIMIT 1), '') AS order_total,
              COALESCE(ps.dance_school_id, 0) AS school_id, COALESCE(ds.name, '') AS school_name
              FROM mobile_tickets t JOIN accounts a ON a.id=t.account_id
              LEFT JOIN mobile_event_submissions s ON s.id=t.submission_id
              LEFT JOIN mobile_profile_settings ps ON ps.account_id=t.account_id
              LEFT JOIN mobile_dance_schools ds ON ds.id=ps.dance_school_id
              WHERE t.id=%s AND t.account_id=%s LIMIT 1""",
            (ticket_id, account_id),
        )
        row = cur.fetchone()
        if not row:
            summary["failed"] += 1
            summary["errors"].append(f"ticket_not_found:{ticket_id}")
            continue
        try:
            order_key = str(row.get("woo_order_id") or "").strip()
            ticket_type = str(row.get("ticket_type") or "paid").strip().lower()
            send_sales_notification = bool(
                order_key and ticket_type not in {"guest", "reward", "free"} and order_key not in notified_orders
            )
            sent, reason = _send_one(row, send_sales_notification=send_sales_notification)
            if sent:
                summary["sent"] += 1
                if send_sales_notification:
                    if reason == "sent_with_sales_notification":
                        summary["sales_sent"] += 1
                        notified_orders.add(order_key)
                    else:
                        summary["sales_failed"] += 1
                        summary["errors"].append(f"{ticket_id}:{reason}")
            else:
                summary["failed"] += 1
                summary["errors"].append(f"{ticket_id}:{reason}")
        except Exception as exc:
            summary["failed"] += 1
            summary["errors"].append(f"{ticket_id}:{exc}")
            logger.exception("ticket_email_failed ticket_id=%s", ticket_id)
    summary["errors"] = summary["errors"][:10]
    logger.info("ticket_email_summary %s", summary)
    return summary
