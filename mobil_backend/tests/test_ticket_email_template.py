from email.message import EmailMessage

from app.ticket_email import (
    _attach_inline_images,
    _customer_html,
    _display_date,
    _is_adf_event,
    _sales_html,
)


SAFE_TICKET = {
    "name": "Bengisu Uçar",
    "event": "ANKARA DANS FESTİVALİ",
    "date": "26 Kasım 2026",
    "venue": "GREENPARK ANKARA",
    "ticket": "1397",
    "ticket_label": "Day Pass - Pazar",
    "app": "https://api2.dansmagazin.net/app-download",
}


def test_adf_customer_template_has_compact_inline_qr_and_brand_visuals():
    body = _customer_html(SAFE_TICKET, is_adf=True)

    assert 'src="cid:ticket-qr"' in body
    assert 'width="164" height="164"' in body
    assert 'src="cid:dm-logo"' in body
    assert 'src="cid:adf-logo"' in body
    assert 'src="cid:adf-poster"' in body
    assert "Dans Magazin uygulamasında görün" in body


def test_sales_template_has_order_card_and_compact_qr():
    body = _sales_html(
        SAFE_TICKET,
        is_adf=True,
        order_no="DM-TEST",
        ticket_type="Satın alınan bilet",
        order_total="6000",
        recipient="customer@example.com",
    )

    assert "Yeni bilet satışı" in body
    assert "DM-TEST" in body
    assert "6000 TL" in body
    assert 'width="132" height="132"' in body


def test_inline_images_are_related_not_regular_attachments():
    message = EmailMessage()
    message.set_content("plain")
    message.add_alternative(_customer_html(SAFE_TICKET, is_adf=True), subtype="html")

    _attach_inline_images(message, b"not-a-real-png", is_adf=True, ticket_id=1397)

    dispositions = [part.get_content_disposition() for part in message.walk() if part.get_content_maintype() == "image"]
    content_ids = [part.get("Content-ID") for part in message.walk() if part.get_content_maintype() == "image"]
    assert dispositions
    assert set(dispositions) == {"inline"}
    assert "<ticket-qr>" in content_ids
    assert "<dm-logo>" in content_ids
    assert "<adf-logo>" in content_ids
    assert "<adf-poster>" in content_ids


def test_event_detection_and_date_display():
    assert _is_adf_event("ANKARA DANS FESTİVALİ") is True
    assert _is_adf_event("Başka etkinlik") is False
    assert _display_date("2026-11-26") == "26 Kasım 2026"


def test_adf_day_pass_uses_the_selected_day_not_the_festival_start():
    from app.ticket_email import _adf_ticket_attendance_date

    assert _adf_ticket_attendance_date("2026-11-26", "Day Pass - Pazar", "ANKARA DANS FESTİVALİ") == "2026-11-29"
    assert _adf_ticket_attendance_date("2026-11-26", "Day Pass - Cumartesi", "ANKARA DANS FESTİVALİ") == "2026-11-28"
