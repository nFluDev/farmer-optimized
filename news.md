# news.md — Durum değerlendirmesi, riskler ve öneriler

> Tarih: 2026-10-27 · Baz alınan commit: `a9342ce` (main) · Bu dosya **sadece bulgu ve öneri içerir, hiçbir kod değiştirilmedi.**
>
> Okuyucu: sunucuyu işleten kişi (siz). Her bulgunun yanında ne kadar emin olduğum yazıyor:
>
> | Etiket | Anlamı |
> | --- | --- |
> | ✅ Doğrulandı | Çalıştırıp sonucu gördüm (izole bir kopyada, canlı sisteme dokunmadan) |
> | 📖 Kod okuma | Kodu okuyarak çıkardım, çalıştırmadım |
> | ❓ Varsayım | Ortama (Dokploy/Traefik/istemci) bağlı, burada doğrulayamadım; kontrol listesi 7. bölümde |

## 0. Özet — önce bunlar

| # | Konu | Önem | Efor | Etiket |
| --- | --- | --- | --- | --- |
| 1 | Dosya yolu gezintisi (path traversal): `server.py`, imza anahtarı ve hesap dosyaları okunabiliyor | **Yüksek** (ortama göre kritik) | küçük | ✅ |
| 2 | Giriş sınırlaması `X-Forwarded-For` başlığıyla atlatılabiliyor; kayıt herkese açık | **Yüksek** | küçük | ✅ |
| 3 | **Farmer Pass sezonu 2026-11-12 11:47 UTC'de bitiyor** (≈16 gün sonra); sezon sonu koda sabit gömülü | **Yüksek (zamana bağlı)** | küçük | 📖 + ❓ istemci |
| 4 | Bilinmeyen her dosya isteği, resmî oyunun sunucusuna (farmerreborn.de) istek başlatıyor | Orta-Yüksek | küçük | 📖 |
| 5 | Çarkın beklenen getirisi, bilet maliyetinin ≥ ~3 katı: sınırsız altın musluğu | Orta (tasarım kararı) | küçük | 📖 (hesap) |
| 6 | Veritabanı kesilirse oyun donabilir (kayıt, dünya kilidi altında yapılıyor) | Orta | orta | 📖 |
| 7 | Çalışma anında değişen dosyalar git'te takipte (`users.json`, `village_state.json`…) | Orta | küçük | ✅ |
| 8 | Görev (quest) şablonları uydurma; resmî 6 şablonla uyuşmuyor | Orta | orta-büyük | ✅ (karşılaştırma) |
| 9 | Yedek, sağlık kontrolü, izleme, CI yok; PostgreSQL/Redis yolu otomatik testte hiç çalışmıyor | Orta | orta | 📖 |
| 10 | Test `J10` zamana bağlı kararsız (Python 3.12 koşusunda bir kez düştü) | Düşük | küçük | ✅ |

Önerdiğim sıra: **1 → 2 → 3 → 4**, sonra yedek (9), sonra 5 ve 7, en sonda 8 ve performans işleri. İsterseniz 1–4'ü birlikte uygularım; bu görevde kod yazmam istenmediği için dokunmadım.

---

## 1. Güvenlik

### 1.1 Dosya yolu gezintisi — ✅ Doğrulandı

**Nerede:** [server.py:395-413](server.py#L395-L413) (`send_head`). İstek yolu `os.path.join(GAME_DIR, rel_sub)` ile birleştiriliyor; sonucun `GAME_DIR` içinde kalıp kalmadığına hiç bakılmıyor.

**Kanıt (izole kopyada, yerel port, proxy yok):**
- Ham `../` içeren bir istek `server.py` kaynağını döndürdü (HTTP 200, 25 321 bayt).
- Aynı yöntemle `offline_data/server_secret.key` okundu (HTTP 200, 75 bayt; içinde HS256 imza anahtarı var — içeriği bilerek buraya yazmıyorum).
- Aynı kapıdan okunabilecek diğer dosyalar: `offline_data/users.json` (hesaplar ve parola özetleri), `offline_data/world_*.json` (sohbet/fısıltı geçmişi, arkadaş bağlantıları, **yenileme token özetleri**), `db_manager.py` (içinde gömülü varsayılan PostgreSQL/Redis bağlantı bilgileri).

**Etki:** İmza anahtarı ele geçerse herkes istediği kullanıcı için geçerli `idToken` üretebilir (hesap devralma). Gömülü DB bilgileri, DB dışarıdan erişilebiliyorsa doğrudan risk.

**Hafifletici koşul ❓:** Traefik arkasında yol, sunucuya ulaşmadan normalize ediliyor olabilir (Traefik'in yol temizleme davranışı sürüme/yapılandırmaya bağlı). Bunu kendi alan adınızda ham istek gönderen bir araçla denemek gerekir (7. bölüm). Açık çıkmasa bile uygulama içinde kapatmak birkaç satırlık iş; proxy'ye güvenmeyin. Not: sunucu yüzde-kodlu `%2e%2e`'yi çözmüyor (`unquote` yok), yani risk düz `../` ile sınırlı.

**Öneri:**
1. `os.path.realpath(local_path)` alıp `os.path.commonpath([GAME_DIR, gerçek_yol]) == GAME_DIR` değilse 404 dön.
2. `.` ile başlayan dosyaları ve dizin listelemeyi hiç sunma.
3. Veri/sır dosyalarını `game/` ağacından ve uygulama dizininden ayır (ör. `/data` volume) — savunma derinliği.
4. **Düzeltmeden sonra anahtarı döndürün:** Dokploy'da `SERVER_SECRET` ortam değişkenini yeni rastgele bir değerle ayarlayın (ortam değişkeni dosyadaki anahtara baskındır; CLAUDE.md'ye bakın). Tüm oturumlar düşer, herkes yeniden giriş yapar — kabul edilebilir.
5. Alan adınız herkese açıksa parolaları da yenileyin (özetler PBKDF2; zayıf parola özetten kırılabilir). Bugün parola değiştirme özelliği yok → 1.5.

### 1.2 Giriş sınırlaması atlatılabiliyor, kayıt açık — ✅ Doğrulandı

**Nerede:** [server.py:96-98](server.py#L96-L98) `_client_ip()` istemcinin gönderdiği `X-Forwarded-For` başlığının ilk girdisine güveniyor. Sınır anahtarı `login:{ip}:{kullanıcı}` ([server.py:177](server.py#L177)); limit 5 dakikada 8 hata ([farmer/auth.py:92-109](farmer/auth.py#L92-L109)).

**Kanıt:** Her denemede başlığı değiştiren 24 hatalı giriş hep `401` döndü; başlıksız aynı istemci 8 denemeden sonra `429` aldı.

**Etki:** Parola tahmini serbest. Ayrıca her sahte IP `_failures` sözlüğüne bir kayıt ekler; kayıt yalnızca aynı anahtar tekrar denenince silindiğinden saldırı altında bellek sınırsız şişer (küçük ama sınırsız).

**Kayıt herkese açık:** [server.py:140-152](server.py#L140-L152) yalnızca IP başına limit uyguluyor (o da aynı şekilde atlatılabilir). Alan adını bulan herkes hesap açıp pazarda/sohbette görünebilir. Oyuncular yalnızca siz ve annenizse bu gereksiz bir yüzey.

**Öneri:**
- `X-Forwarded-For`'a yalnızca isteğin geldiği adres güvenilen proxy ise (ör. `TRUSTED_PROXY` ortam değişkeni) güven; çoklu girdide **sağdan** (proxy'nin eklediği) girdiyi al.
- Kullanıcı adı bazlı ayrı sayaç ekle; kilitlemek yerine artan bekleme kullan (yoksa biri annenizin hesabını kilitleyebilir).
- Kayıt için `REGISTRATION_OPEN=0` anahtarı veya davet kodu (`INVITE_CODE`); iki hesap açıldıktan sonra kapatın.
- ❓ Traefik güvenilmeyen kaynaktan gelen `X-Forwarded-For`'u ezebilir; canlıda atlatma çalışmıyor olabilir. Yine de uygulama içi düzeltme ucuz.

### 1.3 WebSocket çerçevesi için boyut sınırı yok — 📖 Kod okuma

[farmer/wire.py:33-62](farmer/wire.py#L33-L62) `read_ws_frame` uzunluğu doğrudan istemciden alıyor (en çok 2⁶⁴) ve o kadar bayt okumaya çalışıyor; maske çözme döngüsü bayt bayt Python'da. Bağlanmak için geçerli token gerekiyor, ama kayıt açık olduğundan bu bir engel sayılmaz. `server.py`'de soket zaman aşımı (`settimeout`) da görmedim.
**Öneri:** 1 MiB üst sınır (aşılırsa bağlantıyı kapat), boşta kalma zaman aşımı, kullanıcı başına bağlantı sayısı sınırı, maskeyi `int.from_bytes` XOR'u ile çöz. `ThreadingHTTPServer` her bağlantıya bir iş parçacığı açıyor; yavaş istemciler iş parçacığı tüketir → soketlere zaman aşımı koyun.

### 1.4 Oyunun sunucusuna istek yönlendirme — 📖 Kod okuma

[server.py:332-372](server.py#L332-L372) `fetch_remote_file`: yerelde olmayan her yol için resmî sunucuya (`farmerreborn.de`) en çok **iki** istek (30 sn zaman aşımıyla) atıyor ve iş parçacığını bekletiyor. `..` içeren yolları reddediyor (iyi: yazma tarafında gezinti yok), ama kimliksiz herkes rastgele `/game/xyz` isteyerek:
- sunucunuzu resmî oyuna istek göndermek için kullanabilir (oyuna zarar vermek istemediğinizi söylemiştiniz),
- iş parçacığı havuzunu bekleterek sunucuyu yavaşlatabilir.

Ek risk: yerel kopyada eksik bir Addressables paketi varsa istemci çalışırken resmî sunucudan indirilir; resmî oyun güncellendiyse **eski + yeni sürüm karışır** (yerel build sürümü `20261020102358` sabit, CLAUDE.md'ye bakın).
**Öneri:** Üretimde varsayılanı kapat (`ALLOW_REMOTE_FETCH=0`); yalnızca beklenen uzantı/ön ek listesine izin ver; olumsuz sonucu önbelleğe al; tüm varlıkları yerelde tamamla ve haftalık bir betikle resmî sürümü sabit sürümle karşılaştırıp haber ver.

### 1.5 Hesap yönetimi eksikleri — 📖 Kod okuma

- **Parola değiştirme / sıfırlama / hesap silme yok.** Unutulursa tek çare DB'yi elle düzenlemek. **Öneri:** komut satırı aracı `tools/admin.py`: `reset-password KULLANICI`, `list`, `delete`, `revoke-tokens`. Web'e açmaya gerek yok.
- **Oturum kapatma/iptal yok:** yenileme token'ları 90 gün geçerli ve yalnızca süreyle düşüyor; admin aracındaki `revoke-tokens` yeterli.
- **İstemci parolayı düz metin saklıyor:** [game/index.html](game/index.html) içinde `localStorage['farmer_accounts_v2']` kaydında `password` alanı var (hesap yöneticisi). Ortak bilgisayar / tarayıcı eklentisi / XSS durumunda sızar. **Öneri:** parola yerine sunucunun zaten desteklediği yenileme token'ını sakla.

### 1.6 Sırlar ve depo — ✅ / 📖

- [db_manager.py](db_manager.py) içindeki varsayılan DB/Redis bağlantı bilgileri **koda gömülü ve git geçmişinde**. Depo özel (private) olduğu için şimdilik sorun değil; yine de ortam değişkenine taşıyın, koda varsayılan bırakmayın ve bu parolaları Dokploy'da döndürün (1.1 ile birlikte iyi bir zaman).
- Depo 142 MB'lık resmî oyun dosyası (Unity yapısı, Addressables) içeriyor; `.git` ≈115 MB. **Depoyu özel tutun** (yeniden dağıtım hem lisans hem "oyuna zarar vermeyelim" açısından sakıncalı). Büyük ikili dosyalar için ileride Git LFS düşünülebilir.
- [Dockerfile](Dockerfile) kök kullanıcı (root) ile çalışıyor ve `HEALTHCHECK` yok. `USER` ekleyin, `/healthz` ile sağlık kontrolü tanımlayın.

---

## 2. Zamana bağlı: Farmer Pass sezonu bitiyor — 📖 Kod okuma, ❓ istemci

- `global_config` satırındaki `battlePassEnd` alanı [farmer/rows.py:255-262](farmer/rows.py#L255-L262) içinde **sabit baytlar** olarak gömülü ve çözülünce **2026-11-12 11:47:22 UTC** (bugünden ≈16 gün sonra) çıkıyor.
- Resmî modülde `claim_battle_pass_reward`, bu tarihten sonra `"Battle pass season has ended"` ile reddeder (`requireSeasonRunning`, [offline_data/server_module.js:32358](offline_data/server_module.js#L32358)); yöneticiler `admin_set_battle_pass_end` ile tarihi uzatır. Bizim `claim_battle_pass_reward` bu kontrolü yapmıyor, yani sunucu tarafı ödül vermeye devam eder. Ancak **istemci arayüzü** bu alanı geri sayım / "sezon bitti" için kullanıyorsa pass ekranı kilitlenebilir ya da karışabilir. Bunu tarayıcıda doğrulamadım.
- Resmî varsayılan sezon uzunluğu 365 gündür (`DEFAULT_SEASON_LENGTH_MICROS`).

**Öneri:** Tarihi koda gömmek yerine yapılandırmaya al (ör. `offline_data/season.json`): `battlePassEnd` yapılandırmadan okunsun; varsayılan "şimdi + 365 gün"; tarih geçmişteyse sunucu açılışında otomatik ileri alınsın. Sezon sıfırlama (pass XP/alınan ödülleri temizleme) ayrı bir karar: şu an yok.

---

## 3. Oyun ekonomisi ve kurallar

### 3.1 Çark: kendi kendini finanse eden altın musluğu — 📖 (yapılandırmadan hesap)

`wheel_odds.json` ve şablon tablolarına göre (altın çark, toplam ağırlık 160):
- Altın (slot 7, +50 altın): 40/160 = **%25**; altın bilet (slot 2, +1 bilet): 40/160 = **%25**.
- Spin başına beklenen altın: 0,25 × 50 = **12,5 altın**; ayrıca 0,25 bilet geri geliyor.
- Bilet fiyatı: tek 7 altın, 100'lük paket 500 altın = **5 altın/bilet** ([farmer/reducers.py:25](farmer/reducers.py#L25)).
- Kazanılan biletler tekrar çevrilirse bir bilet ≥ 12,5 / (1 − 0,25) ≈ **16,7 altın** değerinde. Maliyet 5 altın → en az **~3,3× getiri**. 500 altın → 100 bilet → ortalama ≥ ~1 667 altınlık değer, sonuç bir sonraki paketi alır. Toplam/günlük sınır yok (yalnızca çağrı başına 100 spin).
- Para çarkı: %50 altın bilet verdiği için (slot 7, 100/200) para → altın dönüşümü de var (para bileti 3 000+ para).

"Zarara girmeyelim" isteğiniz karşılanıyor; fakat altın (premium para) pratikte **sınırsız** — Farmer Pass seviyeleri, genişleme gibi altına bağlı her şeyin anlamı kalmaz. Bilinçliyse sorun yok. Değilse kısmak kolay: yalnızca ağırlıkları değiştirmek yeter (hedef: spin başına beklenen değer ≈ bilet maliyeti) veya günlük spin sınırı koymak. **Karar sizde.**

### 3.2 Görev (quest) şablonları uydurma — ✅ Doğrulandı (karşılaştırma)

Resmî sunucudan alınmış şablondaki `quest_template` tablosunun 6 satırı çözüldü. [farmer/data.py:696](farmer/data.py#L696) `generate_random_quest` ise kendi uydurma tablosunu kullanıyor.

| Şablon | Gerçek (resmî) | Bizde |
| --- | --- | --- |
| 1 | hayvan hasadı, 1 gün, ödül **XP**, nadirlik 1, çarpan 80 | `harvest_seed` (ekin hasadı), ödül para/XP |
| 2 | hayvan hasadı, 5 gün, ödül **altın**, nadirlik 4, çarpan 150 | hayvan hasadı, altın |
| 3 | **farklı** hayvan hasadı (distinct, ürün listesi), 2 gün, ödül **yıldız tozu**, nadirlik 2, çarpan 200 | yok |
| 4 | **farklı** hayvan hasadı, 1 gün, ödül **para**, nadirlik 1, çarpan 100, konum 1 | yok |
| 5 | ağaç hasadı, 3 gün, ödül **XP**, nadirlik 3, çarpan 150 | ağaç hasadı, para |
| 6 | ağaç hasadı, 1 gün, ödül **yıldız tozu**, nadirlik 1, çarpan 80, konum 1 | ağaç hasadı, **spin bileti** (1-2) |

Sonuçlar:
- Bu 6 şablonda **ekin hasadı görevi** ve **bilet ödülü** yok; bizde ikisi de var → ekonomiyi bozuyor ve olası görev metni uyuşmazlığına yol açıyor. İstemci görev başlığını/metnini şablon numarasından üretiyorsa, "hayvan hasadı" yazan şablon 1'in altında ekin sayıyoruz (tarayıcıda doğrulanmadı).
- `expires_at` hiçbir yerde ayarlanmıyor (hep 0): resmî şablonlardaki **süre sınırı** (1-5 gün) uygulanmıyor.
- `progressMultiplier` (80-200) ve `location` alanlarının hedef/ödül formülüne etkisi, resmî `generateQuest` mantığı okunmadan taklit edilemez.

**Öneri:** Resmî modüldeki görev üretim ve ilerleme reducer'larını (şablon seçimi, hedef/ödül formülü, süre, `distinct` ilerleme) olduğu gibi taşıyın; `quest_template` tablosu zaten şablondan geliyor. Efor: orta-büyük, testle birlikte.

### 3.3 Diğer kural notları

- **Günlük ödül UTC'de sıfırlanıyor** (Türkiye saatiyle 03:00). Resmî davranışa sadık; istemci "bugün" karşılaştırmasını kendi yaptığından saat dilimini değiştirmek, ilk raporladığınız "ödül tekrar tekrar geliyor" hatasını geri getirebilir. Dokunmamak daha güvenli.
- **Makine kuyrukları anında çalışıyor** (kuyruğa alınan parti hemen uygulanıyor, 500 ms/karo beklenmiyor). Özel oyun için kabul edilebilir.
- **Yerleştirme çakışması ve sınır denetimi sunucuda yok** (resmî hitbox kuralları taşınmadı; istemci engelliyor). Değiştirilmiş bir istemci her yere koyabilir. Güvendiğiniz iki oyuncu için düşük öncelik.
- **Arı kovanı (BEEHIVE, 4158) için `decoration_config` kaydı yok.** Test, kovanı satın alamadığı için karoyu elle ekledi. Oyuncunun kovanı nereden alacağını tarayıcıda doğrulamadım; `layoutBoosts` "arı kovanı" kuralı oyunda denenmemiş olabilir.
- **Köy projesi:** 9 000 sandık gerekiyor ([farmer/village.py:23](farmer/village.py#L23)); tam bakımlı bir hasat döngüsü karo başına 10 sandık veriyor (`crates_per_tile`), yani **en az ~900 tam döngü**. İki kişiyle uzun sürebilir; NPC çiftçiler yardım ediyor ama hız/maliyet ayarlanabilir. `village_state.json` içinde geliştirme çalışmasından kalan `stored_crates: 33` var (5.2).
- **Resmî oyunda kapalı gelen özellikler** (`gifts`, `villageFarm`, `earlyGame`, `layoutBoosts`) açıldı. Resmî istemcide bunların arayüzü yarım kalmış olabilir; sorun görürseniz [offline_data/features.json](offline_data/features.json) içinden `disabled` yapmak yeterli.
- **Bilinçli olarak yok:** iş ilanı panosu, anketler, duyurular, yönetici/sohbet komutları, ödemeler.

---

## 4. Dayanıklılık ve ölçekleme

### 4.1 Veritabanı kesintisinde donma riski — 📖 Kod okuma

Her reducer `world.lock` (RLock) altında çalışıyor ve kayıt da aynı kilit altında yapılıyor ([farmer/reducers.py:63-81](farmer/reducers.py#L63-L81) → `world.persist` → `db_manager.db_save_farm`). `db_manager` her çağrıda `SELECT 1` ile bağlantıyı yokluyor, kopuksa yeniden bağlanıyor (`connect_timeout=4`, [db_manager.py:59-86](db_manager.py#L59-L86)). PostgreSQL yanıt vermeyi bırakırsa (kapalı/ağ kopuk) her kayıt en az birkaç saniye bekler ve **kilit tutulduğu için iki oyuncu da donar**.
**Öneri:**
1. Kilit altında yalnızca anlık görüntü al; yazmayı arka plan iş parçacığındaki kuyruktan yap (oyuncu başına en güncel sürüm).
2. DB sağlıksızsa devre kesici: 30 sn deneme yapma, yerel JSON'a yaz, bağlantı gelince eşitle.
3. `SELECT 1` yoklamasını her çağrıda değil, hata alınca yeniden bağlanarak yap.

### 4.2 Performans ölçeği — ✅ Ölçüldü (test donanımı, sentetik karolar)

| Karo sayısı | Tek reducer (medyan) | Kayıt JSON boyutu | JSON dump | deepcopy (geri alma anlık görüntüsü) |
| --- | --- | --- | --- | --- |
| 18 (başlangıç çiftliği) | 2,8 ms | 7 KB | 0,3 ms | 1,3 ms |
| 1 018 | 41,5 ms | 335 KB | 18,8 ms | 15,6 ms |
| 3 018 | 113,5 ms | 989 KB | 54,6 ms | 48,3 ms |

Yorum: iki oyuncu ve makul bir çiftlik için sorun yok. Çiftlik binlerce karoya büyürse her eylem ~0,1 sn sürer ve bu süre boyunca dünya kilidi tutulur (diğer oyuncu da bekler). Maliyet kaynağı: her reducer için tüm kaydın `deepcopy`'si, tüm kaydın JSON'a dökümü ve tüm aboneliklerin yeniden değerlendirilmesi.
**Öneri (gerekirse):** yalnızca dokunulan karoların anlık görüntüsü; kaydı her eylemde değil 2-5 sn'de bir (ve çıkışta) yazmak; karo listesi için kimlik → karo sözlüğü.

### 4.3 PostgreSQL/Redis yolu test edilmedi — 📖 / ✅

Testler yalnızca bellek içi depolama kullanıyor; yerelde sunucuyu başlatınca da `PostgreSQL/Redis ulaşılamadı → yerel dosya` düşüş yolu görüldü. Gerçek PG + Redis ile kayıt/okuma turu, `world_state` belgeleri ve yeniden başlatma otomatik testte **hiç çalışmıyor**. Redis'te farm önbelleği 3 600 sn TTL ile yazılıyor ve okuma yolunda öne geçiyor: DB'yi elle düzenlerseniz Redis eski veriyi 1 saat daha sunabilir.
**Öneri:** `docker compose` ile PG+Redis kaldıran bir entegrasyon testi (kayıt/okuma, yeniden başlatma, DB kesintisi); elle düzenleme sonrası ilgili Redis anahtarını silme talimatı.

### 4.4 Tek örnek (single instance) sınırı — 📖 / ❓

Dünya durumu bellekte ve süreç başına tek. Dokploy'da **tam olarak 1 replika** olmalı. Dağıtım sırasında yeni kapsayıcı eskisi durmadan ayağa kalkarsa iki süreç aynı DB'ye yazar ve son yazan kazanır (ilerleme kaybı). "Önce durdur, sonra başlat" stratejisini seçin; ayrıca SIGTERM'de bekleyen kayıtları boşaltma eklenebilir.

### 4.5 Sıfırlama göçü (`prod_release_clean_v7`) — 📖 Kod okuma

[db_manager.py:170-190](db_manager.py#L170-L190): ilk açılışta `users` ve `player_saves` **TRUNCATE** edilir, Redis boşaltılır; hemen ardından `migrate_json_to_postgres(conn)` çalışır ve yerel JSON aynalarını (`offline_data/users.json` vb.) içeri alır. Sıfırlama istenirse, yerel JSON aynaları duruyorsa **eski hesaplar geri dönebilir**. Adın `v8`'e çıkarılması üretim verisini siler (CLAUDE.md'de uyarı var).
**Öneri:** Sıfırlamayı otomatik göç yerine açık bir komuta çevirin (`tools/admin.py reset --yes`), sıfırlarken JSON aynalarını da temizleyin, `init_db()`'yi import anında değil açık bir başlangıç adımında çalıştırın.
**Güncelleme (2026-10-28):** Bu yaşandı: deploy'da tablolar silindi, JSON aynaları kayıtları geri getirdi ama hesapları getirmedi (kullanıcılar yok, çiftlikler duruyor; aynı isimle kayıt olunca çiftlik geri geldi). Otomatik silme koddan kaldırıldı, JSON aynası içe aktarma artık hiçbir satırın üzerine yazmıyor, hesap kaydı mevcut bir hesabın üzerine yazamıyor, bellekte olmayan hesap depodan aranıyor. Sıfırlama artık yalnızca elle yapılır (CLAUDE.md).

---

## 5. Depo ve operasyon

### 5.1 Yedekleme, izleme, CI — 📖 Kod okuma

- **Yedek yok.** Annenizle ilerlemeniz tek bir PG kopyasında. Dokploy'un PostgreSQL için zamanlanmış yedeğini açın (günlük, uzak depolamaya) ve bir kez geri yüklemeyi deneyin. Ek olarak tüm kayıtları JSON'a döken `tools/admin.py export`.
- **Sağlık ucu yok:** kilit almayan bir `/healthz` (HTTP 200 + sürüm) ekleyin; Dokploy veya Uptime Kuma ile izleyin.
- **CI yok:** `.github/` yok. Testler ~3,5 dakika sürüyor; GitHub Actions'ta `python tests/test_e2e.py` her push'ta çalışabilir.
- **Günlükler:** erişim günlüğü IP içeriyor; Docker günlük döndürmeyi (`max-size`) ayarlayın.

### 5.2 Çalışma anında değişen dosyalar git'te — ✅ Doğrulandı

Takipteki ama sunucunun yeniden yazdığı dosyalar: `offline_data/users.json`, `accounts.json`, `village_state.json`, `village_npc.json`, `village_project.json`. Örneğin `village_state.json` commit'te `stored_crates: 33, active_players: 4` gibi **geliştirme çalışmasından kalan değerler** içeriyor; yeni kurulumda köy 33 sandıkla başlar. `users.json` şu an boş (`{}`), ama gerçek hesaplar yazılırsa git'e girme riski var. Ayrıca `docker-compose.yml` `./offline_data` dizinini bağlıyor; Dokploy'da bu yol her dağıtımda yeniden klonlanan deponun içine denk geliyorsa **JSON aynaları her dağıtımda sıfırlanabilir** ❓ (PG kullanılıyorsa asıl veri güvende).
**Öneri:** bu dosyaları `git rm --cached` + `.gitignore`; sunucunun eksik dosyayla açıldığını önce deneyin; kalıcı veriyi ayrı bir named volume'a (ör. `/data`) taşıyın.

### 5.3 Bağımlılıklar ve Python sürümü — ✅

- [requirements.txt](requirements.txt) `>=` kullanıyor (sabitlenmemiş). Derleme sırasında yeni bir ana sürüm çıkarsa üretim sessizce değişir. `==` ile sabitleyin; Dockerfile'daki `python:3.11-slim` etiketini de ince sürüme (veya digest'e) sabitleyin.
- **Test sonuçları:** yerelde Python **3.9.6**: 201/201 geçti. Python **3.12.13** (ayrı venv): ilk koşuda `J10` düştü (5.4); testin yalnızca scratch kopyasında bir satırı ayarlanmış sürümü **201/201 geçti** (depodaki dosya değişmedi). Üretim imajı **3.11** — yerelde 3.11 yok, doğrudan denemedim; 3.9 ve 3.12'de geçtiği için 3.11'de de geçmesi çok olası, ama `docker build` veya CI ile doğrulayın.

### 5.4 Test `J10` kararsız — ✅ (neden: kod okuma)

[tests/test_e2e.py:641-647](tests/test_e2e.py#L641-L647): "boşta karoya çiftçi NPC atanır" kontrolü, NPC'nin o anda yürüme/çalışma halinde olmamasına bağlı. NPC dolaşması duvar saatine göre (`pseudo_random(now_ms, …)`) tetiklendiği için bazen NPC meşgul oluyor ve atama bir sonraki tick'e kalıyor → `V.npcs['0']` için `KeyError`. Bu **üretim hatası değil** (bekleme beklenen davranış). Düzeltme: testte kontrolden önce NPC'leri boşa çekmek (`activity=0, tile_id=65535`); scratch kopyada bu yapılınca tüm test geçti.
**Güncelleme (2026-10-28):** aynı test Python 3.9'da da düştü (yani sürüm farkı değil, zamanlama kararsızlığı) ve düzeltme depoya uygulandı; tam paket 216/216 geçiyor.

### 5.5 Küçük notlar

- Yeni bir kural eklenince CLAUDE.md'deki "uygulanmayanlar" listesi ve testler birlikte güncellensin.
- İstemci sürümü (`20261020102358`) `game/Build/*`, Addressables kataloğu, `index.html` ve `clean_corrupted_cache` içinde sabit; resmî oyun güncellenirse hepsi birlikte değişmeli (protokol uyuşmazlığı çıkabilir). 1.4'teki haftalık sürüm kontrolü bunu erken yakalar.

---

## 6. Yol haritası

**Bu hafta (güvenlik + zaman sınırı)** — toplamda yaklaşık yarım gün:
1. Yol gezintisini kapat → `SERVER_SECRET`'i döndür → gerekirse parolaları yenile. *(1.1)*
2. `X-Forwarded-For` güveni + kayıt anahtarı/davet kodu. *(1.2)*
3. `battlePassEnd`'i yapılandırmaya al, 12 Kasım'dan önce ileri tarihe çek. *(2)*
4. `fetch_remote_file`'ı varsayılan kapat / izin listesi. *(1.4)*

**Sonra (dayanıklılık)**
5. Dokploy'da PG yedeği + bir geri yükleme denemesi. *(5.1)*
6. Kaydı kilit dışına al + DB devre kesici + `/healthz`. *(4.1, 5.1)*
7. Çalışma anında değişen dosyaları takipten çıkar; verileri ayrı volume'a taşı. *(5.2)*
8. `tools/admin.py` (parola sıfırlama, token iptali, dışa aktarma, açık sıfırlama). *(1.5, 4.5)*
9. `requirements`/Docker sürüm sabitleme, root olmayan kullanıcı, CI. *(5.3, 1.6)*

**İsteğe bağlı (oyun)**
10. Çark dengesi: bilinçli bırak ya da getiriyi kıs. *(3.1)*
11. Gerçek görev sistemini taşı. *(3.2)*
12. Köy hızı, sezon sıfırlama, arı kovanı kaynağı gibi küçük konular. *(3, 2)*
13. Performans: yalnızca çok büyük çiftliklerde. *(4.2)*

## 7. Sizden gerekenler

1. **Çark** böyle mi kalsın, yoksa getiri bilet maliyetine yakın mı olsun?
2. **Kayıt** kapatılsın mı (davet koduyla mı yoksa tamamen mi)?
3. **Farmer Pass:** sezonu 365 gün uzatayım mı, sezon sıfırlama da ister misiniz?
4. Canlı sistemde sizin yapmanız gereken iki kontrol:
   - `curl --path-as-is "https://ALANADINIZ/game/../server.py"` → 404 mü, kaynak kod mu dönüyor?
   - Dokploy'da servisin **replika sayısı 1** mi, dağıtım "önce durdur" mu, `./offline_data` kalıcı bir volume'a mı bağlı?

## Ek: Ne yapıldı, nasıl doğrulandı

- Yol gezintisi ve `X-Forwarded-For` atlatması: depo geçici bir dizine kopyalanıp yerel bir portta çalıştırıldı (canlı sisteme ve gerçek DB'ye dokunulmadı), sunucu sonra kapatıldı. Erişim günlüğünde WebSocket token'ı **bulunmadı** (0 eşleşme) — bu bir sorun değil.
- Performans: `tests/e2e_harness.py` ile 18 / 1 018 / 3 018 karo üzerinde reducer, JSON dump ve `deepcopy` ölçümü.
- Görev şablonları: `quest_template` tablosunun 6 satırı BSATN olarak çözüldü; `RewardType` sırası resmî modüldeki enum ile eşlendi.
- Sezon sonu: `global_config` satırındaki `battlePassEnd` baytları (`u64`, mikro saniye) çözüldü → 2026-11-12 11:47:22 UTC.
- Testler: Python 3.9.6 ve 3.12.13 (ayrı venv). Depodaki kod ve testler değişmedi; bu dosya dışında çalışma ağacı temiz.
