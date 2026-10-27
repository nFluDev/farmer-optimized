# 🌾 Farmer Reborn (Optimized & Self-Hosted Client)

Bu proje, **Farmer Reborn** (Goodgame Farmer WebGL Remake) oyununun yerel bilgisayarınızda veya kendi sunucunuzda (Dokploy, Docker, VPS) **sıfır kasma**, **kilitli 60 FPS**, **reklamsız/takipsiz** ve gelişmiş **QoL (Otomasyon & Hesaplayıcı)** özellikleri ile çalışabilmesi için özel olarak yapılandırılmış istemcisidir.

---

## 🚀 Dokploy Kurulumu

Projeyi **Dokploy** panelinde çalıştırmak için:

1. **GitHub Bağlantısı:**
   - Dokploy panelinizden **Create Application** (veya **Compose**) seçin.
   - GitHub sağlayıcınızı seçip `farmer-optimized` reposunu bağlayın.
2. **Build Type:**
   - **Dockerfile** veya **Docker Compose** seçebilirsiniz (ikisi de repoda hazırdır).
3. **Environment (Ortam Değişkenleri):**
   Dokploy'daki **Environment** sekmesine şunları ekleyin:
   ```env
   PORT=5555
   DOMAIN=farmer.gamehost.dev
   ```
4. **Domain / Port Ayarı:**
   - Dokploy'da domain olarak `farmer.gamehost.dev` ekleyin.
   - Container portunu `5555` olarak ayarlayın.
   - HTTPS / SSL (Let's Encrypt) sertifikasını açın.
5. **Deploy:**
   - "Deploy" butonuna basın. Birkaç saniye içinde `https://farmer.gamehost.dev/` adresinde canlıya geçecektir!

---

## 💻 Yerel (Local) Çalıştırma

### Terminalden:
```bash
./start.sh
```
veya Docker ile:
```bash
docker compose up -d
```

---

## 🛠️ Dahili Özellikler & QoL Sistemleri

* ⚡ **Kilitli 60 FPS Optimizasyonu:** Chrome ve Safari'deki GPU readback darboğazları temizlendi, DPR 1.0x ölçekleme ile kasma sıfırlandı.
* 🖱️ **Akıllı Sürükle-İşle (Grid Drag Assist):** Fare sol tıkını basılı tutup tarlaların üzerinde gezdirerek toplu çapa, gübre, sulama ve hasat yapma.
* 🛑 **Tek Tıkla Acil Durdurma:** Ekrana eklenen `🛑 Durdur` butonu veya klavyeden `ESC` tuşu ile karakteri ve kuyruğu anında durdurma.
* 📊 **81 Ekin Karlılık & Seviye Hesaplayıcı:** Oyundaki tüm resmi ekinlerin net saatlik altın ve XP getirilerini seviyenize göre otomatik filtreleyen rehber.
* 👥 **Çoklu Hesap Yöneticisi:** Oturum çerezlerini kalıcı tutar, hesaplar arası hızlı geçiş ve varsayılan hesap belirleme desteği sunar.
* 📝 **Taşınabilir Not Defteri:** Çiftlik notlarınızı oyunun üstünde tutabileceğiniz sürüklenip boyutlandırılabilir not alanı.

---

## 👥 Çok Oyunculu, Çoklu Cihaz ve Güvenlik

* **Pazarda birbirinizi görün:** Her hesabın kendi kimliği vardır. Pazarda, ziyaret ettiğiniz çiftlikte ve sohbette diğer oyuncular canlı görünür.
* **Sohbet:** Çiftlik, pazar ve genel sohbet (genel sohbet 3. seviyeden itibaren), özel mesaj (fısıltı), engelleme.
* **Arkadaşlık:** İstek gönderme, kabul, ret, silme. Arkadaşınızın çiftliğini ziyaret edebilirsiniz.
* **İşçi çağırma:** Pazarda gördüğünüz bir oyuncuyu çiftliğinize toprak sürmek veya hasat için çağırabilirsiniz. Çalışan yarı kazancı alır, siz tam hasadı ve %10 bonusu alırsınız.
* **Ahır hayvanları, makineler (traktör, biçerdöver, ekim ve gübre makinesi), köy, hediye, düzen güçlendiriciler ve başlangıç görevleri** çalışır. `offline_data/features.json` ile kapatılabilir.
* **Pasif enerji ve yakıt** oyundayken 30 saniyede bir birim yenilenir (günlük sınırla).
* **Aynı hesapla birden çok cihaz:** Bir cihazda yaptığınız her şey diğerinde anında görünür.
* **Hesap güvenliği:** Parolalar PBKDF2 ile saklanır, oturumlar imzalıdır, yanlış deneme sınırlaması vardır. Sokete yalnızca geçerli oturum belirteciyle girilir.
* **Çark oranları:** `offline_data/wheel_odds.json` dosyasından değiştirilir (ödül miktarları oyunun kendi tablosundan gelir). Sayfadaki "Çark oranları" penceresi bu dosyayı canlı gösterir.
* **Ortam değişkenleri:** `SERVER_SECRET` (oturum imzası için sabit anahtar, isteğe bağlı), `DATABASE_URL`, `REDIS_URL`.

## 🧪 Test

```bash
python3 tests/test_e2e.py
```

Gerçek sunucuyu ve sahte istemcileri (iki oyuncu, iki cihaz) çalıştırır; hiçbir veritabanına veya `offline_data/` klasörüne yazmaz.
