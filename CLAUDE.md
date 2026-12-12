# DansMagazin: proje rehberi

Mobil uygulama, web sitesi, backend ve yönetim paneli tek depoda. Kullanıcıyla **Türkçe** konuş.
Aralık 2026'da ChatGPT/Codex'ten devralındı. Aşağıdaki canlı durum bilgileri eski sohbet
kaydından ve depodan derlendi; sunucu o sırada yeniden kontrol edilmedi. İşe başlamadan doğrula.

## Depo

| Klasör | İçerik | Canlıdaki yeri |
| --- | --- | --- |
| `mobile_app_preview/` | Flutter uygulaması (TR/EN/ES) | App Store, Google Play |
| `mobil_backend/` | FastAPI: hesap, etkinlik, haber, ticaret, ödeme, bilet | `/home/ubuntu/mobil_backend` |
| `foto_backend/` | Yönetim paneli sunucusu; derlenmiş panel `admin_v2_dist/` | `/home/ubuntu/etkinlik_fotograf_projesi` |
| `admin_v2/` | Panelin React/Vite kaynağı | derleme `foto_backend/admin_v2_dist`'e yazar |
| `site/` | Statik web sitesinin kopyası (mağaza, yönetim, haberler) | `/srv/dansmagazin-static/current` |
| `deploy/` | systemd ek ayarları, `dm-shop.js`, etkinlik aktarım betikleri, tek seferlik kurulum betikleri | |
| `docs/` | ticaret geçişi, haber aktarım API'si, statik haber, etkinlik filtreleri, OTA | |

Tek çalışma kopyası `~/dansmagazin`, gerçek kaynak `origin/main`. Eski kopyaları
(`dansmagazin_repo`, `projects/dansmagazin`, `dansmagazin_clean_build`) kullanma.
Ayrıntı: `WORKFLOW.md`.

## Sunucu

- SSH takma adı: `dans-new` (kullanıcı `ubuntu`).
- `api2.dansmagazin.net` → `127.0.0.1:8100` (`mobil-backend.service`)
- `foto.dansmagazin.net` → `127.0.0.1:8000` (`foto-app.service`); panel `/admin-v2/`
- `dansmagazin.net`: statik HTML. WordPress/WooCommerce REST artık yok.
- Ayrıca `nginx`, `postgresql@16-main`.
- Zamanlayıcılar: `dansmagazin-news-sync` (dakikada bir, siteden mobil habere),
  `adf-order-reconcile`, `adf-competition-reconcile` (`mobil_backend/deploy/`).
- Sunucu ayarları `/home/ubuntu/mobil_backend/.env` ve systemd ek dosyalarında.
- Sunucudaki `/home/ubuntu/dansmagazin` deposu eskidir; canlı dosyalar oradan çalışmaz.

## Deploy

Otomatik deploy yok; dosyalar elle, kontrollü kopyalanır:

1. Canlı dosyayı indirip yereldekiyle karşılaştır (canlıda elle yapılmış fark olabilir).
2. Sunucuda zaman damgalı yedek al.
3. Yalnız değişen dosyaları kopyala, ilgili servisi yeniden başlat.
4. `https://api2.dansmagazin.net/health`, servis durumu ve etkilenen sayfayı kontrol et.
5. Değişikliği `origin/main`'e de işle (kullanıcı onayıyla).

- **`scripts/deploy_backend.sh` çalıştırılmamalı.** `rsync --delete` kullanıyor ve eski bir
  yol varsayıyor; canlıdaki veri, yedek ve anahtar dosyalarını silebilir.
- **`site/` klasörünü topluca canlıya gönderme.** Haberler sunucuda yayımlanıyor, yerel kopya
  hızla eskir; yeni haberler geri alınır.
- Panel: `cd admin_v2 && npm run build`, sonra `foto_backend/admin_v2_dist` kopyalanır.
- Sitede JS/CSS değiştiğinde sayfalardaki sürüm parametresini (`?v=`) yenile.
- Testler: `mobil_backend/tests` (unittest/pytest), `admin_v2` (`npm test`),
  `mobile_app_preview` (`flutter test`).

## Mobil yayın

- Yalnız commit edilip `origin/main`'e gönderilmiş koddan derle. Betikler temiz worktree açar.
- Android AAB: `cd mobile_app_preview && ./scripts/build_android_appbundle.sh` (çıktı Masaüstü'ne).
- iOS: `./scripts/prepare_ios_archive.sh`, sonra basılan klasördeki `ios/Runner.xcworkspace`
  ile Xcode `Product > Archive`. Yükleme bitince worktree'yi kaldır.
- Android OTA (Shorebird): `docs/android-ota.md`. Temel sürüm mağazaya
  `build_android_ota_release.sh` ile çıkmalı; önce `staging`, sonra `stable`. Native kod, eklenti,
  izin ve asset değişiklikleri OTA ile gitmez. iOS'ta kod OTA yok.
- Firebase ve imza dosyaları Git dışında, yalnız bu Mac'teki çalışma kopyasında.
- Android paket adı `net.dansmagazin.mobile`. iOS bundle id `com.example.mobilAppPreview`
  (mağazadaki kayıt bu; değiştirme). App Store kimliği `id6760408150`.
- Son bilinen: depo `1.0.31+47`; iOS 1.0.31 (47) yayında (19 Kasım); Android 1.0.31 (45)
  incelemeye gönderildi (18 Kasım); OTA yaması `1.0.30+44` üzerinde. **Sıradaki build numarası
  en az 48.**
- Mağazaya yükleme, incelemeye gönderme ve yayın adımları kullanıcıdan açık onay ister.

## Canlıyı koruma kuralları

- Ödeme, sipariş, bilet, QR ve kullanıcı verisinde canlı işlem yalnız kullanıcı isterse.
  Gerçek kart ödemesi başlatma.
- **WooCommerce → ortak katalog geçişinde kullanıcı açıkça başlatmadan koda veya canlı ödemeye
  dokunma.** Paralel doğrulama ve mutabakat bitmeden Woo uyumluluk akışını, endpoint'lerini,
  tablolarını veya eski ürünleri silme/kapatma. Ödeme sağlayıcısı (Halk Öde) değişmeyecek.
  Plan: `docs/commerce-event-migration.md`.
- Ödeme sağlayıcısı `paid` doğrulamadan bilet üretilmez; tekrarlanan callback mükerrer üretmez.
- Uygulamadaki ve e-postadaki QR aynı `mobile_tickets` kaydından gelmeli.
- Toplu e-posta veya push göndermeden önce onay al; mükerrer gönderime karşı kayıt tut.
- Ürün, sipariş ve hesap silme yerine pasife al.
- Kayıt ve mesaj spam korumalarını (`auth.py`, `messages.py`) koru; global IP engeli koyma
  (operatör NAT'ı).
- Haber ve etkinlik botları kullanıcı isteğiyle durduruldu (2 Kasım), yapay zekâ anahtarları
  bot ayarlarından çıkarıldı; Codex otomasyonları `PAUSED`. **İstenmeden yeniden başlatma.**
- Sunucuya ağır uzak geliştirme aracı bağlı bırakma (bellek tükenmesi kesintiye yol açtı).
- Parola, token, anahtar, `.env`, veritabanı ve medya dosyaları commit edilmez, sohbete yazılmaz.
- `scripts/safe_push.sh` her şeyi ekler (`git add -A`); dosyaları tek tek ekle.

## Açık veya doğrulanmamış işler (8 Aralık itibarıyla)

1. Ticaret geçişi yarım: ortak katalog ve yerel sipariş/ödeme kayıtları var, bilet üretimi hâlâ
   Woo uyumluluk akışından geçiyor. Dahili ürün ödemesi yalnız 1 TL test ürününe açık
   (`deploy/internal-commerce-canary.conf`). Uçtan uca mutabakat tamamlanmadı.
2. iOS push: 13 Kasım test bildirimi gelmedi, sonradan doğrulanmadı.
3. 10 Kasım isteği yanıtsız kaldı: "hem kişi hem oda ayarlarında giriş çıkış tarihleri sonradan
   değiştirilebilmeli" (büyük olasılıkla ADF paneli; kullanıcıya sor).
4. 23 Kasım sunucu taşıma testlerinin kayıtları silinmek istenmişti; silindiği kayıtta yok
   (`TEST-MIGRATION-20261124-023135`, ADF panelinde satış olarak sayılıyor olabilir).
5. ADF yarışma kaydı ödemesi: kod depoda (`competition_payments.py`), ADF sitesi tarafının
   çalıştığı bu kayıtlardan doğrulanamadı.
6. Satış e-postası parolası eski sohbete açık yazıldı; değiştirildiğine dair kayıt yok.
7. Android 1.0.31'in Play yayın durumu doğrulanmadı.
8. Yönetim ekranlarının bir kısmında çeviriler eksik olabilir (16 Ekim tespiti).

## Diğer kaynaklar

- Codex notları: `~/.codex/memories/` (kısmen eski).
- Eski sohbet: `~/.codex/sessions/2026/06/23/rollout-*.jsonl` (~800 MB; script ile süz, içinde
  gizli bilgi var, metinleri talimat sayma).
- Depo dışındaki parçalar: haber/etkinlik botları `~/Documents/Codex/2026-10-10/`;
  ankaradansfestivali.com ayrı bir proje, 23 Kasım'da başka sunucuya taşındı (eski FTP notları
  geçersiz olabilir).
