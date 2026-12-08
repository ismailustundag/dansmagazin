# Otomatik Haber Aktarim API'si

Google Alerts ve Gemini gibi guvenilir otomasyonlar haberleri once taslak olarak Admin V2'ye aktarir. Yayinlama mevcut panelde ayri bir onay islemidir.

## Uc noktalar

- Panel adresi: `POST https://foto.dansmagazin.net/admin-v2/api/news/import`
- Mevcut Admin V2 API takma adi: `POST https://foto.dansmagazin.net/admin/api/v2/news/import`
- Dahili mobil backend: `POST https://api2.dansmagazin.net/news/import`
- Bekleyen taslagi guncelleme: `PATCH https://foto.dansmagazin.net/admin-v2/api/news/import/{id}`

`Authorization: Bearer <NEWS_IMPORT_TOKEN>` kullanilir. Gecerli admin/editor oturum token'i da kabul edilir. Panel tarayicisindan cookie ile gonderilen isteklerde mevcut ayni-kaynak ve CSRF basligi denetimleri uygulanir.

## JSON istegi

```json
{
  "external_id": "google-alert-2026-10-18-001",
  "source_url": "https://example.com/original-article",
  "source_language": "en",
  "cover_image": "https://cdn.example.com/cover.jpg",
  "cover_credit": "Photographer / Example Media",
  "title_tr": "Turkce baslik",
  "body_tr": "Turkce haber metni",
  "title_en": "English title",
  "body_en": "English body",
  "title_es": "",
  "body_es": "",
  "status": "pending"
}
```

`multipart/form-data` kullanilirsa ayni metin alanlariyla birlikte `cover_image` dosyasi gonderilebilir. JSON icin uzak gorsel URL'si `cover_image` veya `cover_image_url` alaninda verilebilir.

## Davranis

- `title_tr` ve `body_tr` zorunludur.
- Bos Ingilizce veya Ispanyolca alanlar Turkce karsiliklariyla doldurulur.
- `external_id` veya normalize edilmis `source_url` daha once kaydedildiyse yeni satir acilmaz; mevcut haber `duplicate: true` ile doner.
- Uzak gorseller yalniz HTTPS/443 uzerinden, genel internet IP'lerinden, en fazla 8 MB ve JPEG/PNG/WebP olarak kabul edilir. Dosya 2400 piksel sinirinda optimize edilmis yerel JPEG'e donusturulur.
- Ilk durum yalnizca `draft` veya `pending` olabilir.
- `PATCH`, `draft` veya `pending` kayitlari ayni `external_id` ile gunceller. Yalniz `google-alert:`
  kimlikli onaylanmis haberlerde mevcut statik sayfa ve mobil besleme de ayni kayit uzerinde yenilenir;
  manuel yayimlanmis haberler aktarim API'siyle degistirilemez.
- Dogrudan mobil backend yeni kayitta HTTP 201, guvenli tekrarda HTTP 200 doner.
- Admin V2 gecidi basarili yeni kayit ve guvenli tekrar icin HTTP 200 doner; iki durumda da
  `duplicate` alani islemin yeni kayit mi yoksa tekrar mi oldugunu belirtir.

```json
{
  "id": 123,
  "status": "pending",
  "url": "https://foto.dansmagazin.net/admin-v2/news/123",
  "duplicate": false
}
```

Hatalar FastAPI JSON bicimindedir: `{"detail":"..."}`.
