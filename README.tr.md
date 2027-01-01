# Damla

[![Testler](https://github.com/YSerhatTemel/Damla/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/YSerhatTemel/Damla/actions/workflows/tests.yml)

[English](README.md) · Türkçe

Harran Ovası'nda pamuk için günlük sulama kararı veren karar destek sistemi. Her sabah nem sondalarını okur, dijital ikizi (Ensemble Kalman Filtresi) günceller, pompa kapasitesi altında 7 günlük sulama planını model öngörülü kontrolle (MILP) çözer ve yalnızca bugünün kararını uygular.

## Kurulum

Python 3.10 veya üstü gerekir.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt    # numpy, scipy, flask, pytest
```

Paket olarak da kurulabilir: `pip install -e .` komutu `damla` komutunu ekler (`damla --warmup 75`). Deney sayılarını birebir yeniden üretmek için `pip install -r requirements-lock.txt` ile test edilmiş sürümleri kurun (bkz. [Deneyler](#deneyler)).

## Panoyu çalıştırma

```bash
python -m damla.api --warmup 75
```

Tarayıcıda http://127.0.0.1:8000 adresini açın. `--warmup 75`, sunucu açılmadan önce sezonun ilk 75 gününü simüle eder; pano böylece sezonun ortasından başlar.

| Seçenek | Varsayılan | Açıklama |
|---|---|---|
| `--strategy` | `damla` | `geleneksel`, `takvim`, `esik`, `damla` ya da `kahin` |
| `--seed` | `3` | Hava yılı ve sanal tarla örneği |
| `--warmup` | `0` | Sunucu açılmadan önce simüle edilecek gün |
| `--host`, `--port` | `127.0.0.1`, `8000` | Dinlenecek adres |
| `--results` | `results/` | **Stratejiler** sekmesinin okuduğu deney klasörü; `DAMLA_RESULTS_DIR` ortam değişkeniyle de verilebilir |

Pano üç sekmeden oluşur: **Bugün** (kararlar, parseller, 7 günlük plan), **Sezon** (nem, sulama, taban suyu ve tuzluluk grafikleri) ve **Stratejiler** (30 sezonluk deney özeti ve iyi ayarlanmış kurallarla karşılaştırma). Telefonda da çalışır.

Panodaki sayılar, sistemin gerçek bir tarlada da bilebileceği değerlerdir: kararlar, ölçümler ve dijital ikizin tahminleri. Sanal tarlanın gizli değerleri yalnızca "Gerçek (simülasyon)" adlı eğrilerde görünür. Sezon özetindeki verim, sızma ve stres günleri de tahmindir; deney tablolarındaki gerçek değerlerden farklı çıkabilir.

## Testler

```bash
python -m pytest
```

93 test bir iki dakikada geçer. FAO-56 çözümlü örneklerini, su ve tuz kütle korunumunu, EnKF ve MPC davranışını, uçtan uca simülasyonu, API'yi, deney istatistiklerini ve kayıtlı E1 ve E5 sonuçlarının yeniden üretildiğini sınar. GitHub Actions bu testleri her yüklemede Linux'ta Python 3.10 ve 3.14 ile, Windows'ta ise `requirements-lock.txt` sürümleriyle çalıştırır.

## Deneyler

```bash
python scripts/run_experiments.py              # 2.143 simülasyon; pille çalışan dizüstünde yaklaşık 35 dakika
python scripts/run_experiments.py --quick      # kısa deneme, results/quick/ klasörüne yazar
python scripts/run_experiments.py --only E1    # yalnızca strateji karşılaştırması
```

`--processes` aynı anda koşan simülasyon sayısını belirler; varsayılanı mantıksal işlemci sayısının yarısıdır. Sonuçlar bu sayıya ve bilgisayarın hızına bağlı değildir. `results/` klasörüne, `--out` verilirse o klasöre yazılırlar:

| Dosya | İçerik |
|---|---|
| `e1_runs.csv`, `e1_summary.json` | E1: 5 strateji × 30 sezon, güven aralıkları, eşleştirilmiş farklar |
| `e2_twin.json` | E2: EnKF'li ve asimilasyonsuz Damla |
| `e3_sensitivity.csv`, `.json` | E3: pompa kapasitesi, su teslimi, iklim, tahmin hatası |
| `e4_multiyear.json` | E4: altı ardışık yıl, iyi ve zayıf drenajlı arazi |
| `e5_rival_runs.csv`, `e5_rival.json` | E5: iyi ayarlanmış kurallar; takvim 10 çarpanla, eşik kuralı 10 eşikle, ham sondayla ve dijital ikizle. Damla sezonlarını E1 ve E3'ten alır |
| `demo/*.json` | Çevrimdışı demoda oynatılan sezonlar |
| `provenance.json` | Her deneyin üretildiği ortam: git commit, Python, NumPy ve SciPy sürümleri |

Kayıtlı sonuçlar `requirements-lock.txt` ortamında üretildi; sayıları birebir yeniden üretmek için deneyleri aynı ortamda çalıştırın. MPC, SciPy içindeki HiGHS çözücüsüyle bir MILP çözer ve SciPy sürümleri eşdeğer ama farklı planlar seçebilir. Bu yüzden Damla ve Kâhin sonuçları sürümden sürüme değişir. Başka bir SciPy sürümüyle üretilmiş önceki kayıtlara göre E1'de tek sezonda sulama en çok %5,6, verim en çok %0,5 fark etti; 30 sezonluk ortalamaları ise %0,1 içinde kaldı. E5'in verim farkları en çok 1,7 kg/da oynadı. Kural tabanlı stratejiler her sürümde birebir aynıdır.

MPC'yi yaklaşık iki kat hızlandıran bir ayar vardır: `ScenarioConfig(mpc_weights={"feasibility_jump": False})`. Çözümlerin yaklaşık %0,3'ünde farklı ama eşdeğer bir plan seçtiği için varsayılan değildir; deneyler de bu ayar olmadan koşar.

Kuralların ayarı senaryoda da değiştirilebilir. Aşağıdaki varsayılanlar, E1'deki kurallardır:

```python
ScenarioConfig(strategy="takvim", calendar_factor=1.0)       # tablodaki su ihtiyacının kaç katı
ScenarioConfig(strategy="esik", threshold_trigger=1.0,       # stres sınırının hangi oranında sulansın
               threshold_source="sonda")                     # "sonda": ham okuma, "ikiz": dijital ikizin tahmini
```

## Sunucusuz demo

```bash
python scripts/build_demo.py
```

`dist/damla-pano-demo.html` dosyası kayıtlı sezonları oynatır ve internet bağlantısı olmadan açılır. `dist/artifact/` aynı sayfanın veriyi ayrı dosyadan okuyan sürümüdür.

## Gerçek sensör bağlama

Bir LoRaWAN ağ geçidi ya da MQTT köprüsü okumaları parsel başına gönderir (derinlik m, hacimsel nem m³/m³). Okumalar bir sonraki sabahın analizinde sanal sondaların yerini alır.

```bash
curl -X POST http://127.0.0.1:8000/api/ingest/A \
  -H 'Content-Type: application/json' \
  -d '{"readings": [{"depth": 0.2, "value": 0.31}, {"depth": 0.4, "value": 0.33}, {"depth": 0.6, "value": 0.34}]}'
```

Diğer uç noktalar `damla/api/app.py` dosyasının başında listelenir: `/api/state`, `/api/history`, `/api/recommendation`, `/api/stream` (Server-Sent Events), `/api/export.csv` ve simülasyon denetimi.

## Klasör yapısı

```text
damla/
  agro/        FAO-56 ET0, pamuk ve toprak parametreleri, su-tuz-taban suyu bütçesi
  sim/         hava üreteci, tahmin servisi, sensör hata modelleri
  twin/        Ensemble Kalman Filtresi, tuz izleyici
  control/     geleneksel, takvimli ve eşikli kurallar; MILP tabanlı MPC
  api/         Flask REST + SSE sunucusu
  web/         pano (HTML, CSS, JavaScript; harici kütüphane yok)
  climate.py   MGM Şanlıurfa normalleri ve kalibrasyon
  engine.py    günlük döngü, senaryolar, sezon özeti
scripts/       deneyler ve demo üretimi
tests/         93 otomatik test
.github/       her gönderimde testleri çalıştıran GitHub Actions tanımı
results/       simülasyon ve karşılaştırma deney çıktıları
```

## Sonuçlar

30 eşleştirilmiş sezon, 15 ha, 3 parsel, 1.500 m³/gün pompa:

| Strateji | Sulama, mm | Kütlü verim, kg/da | Derine sızma, mm |
|---|---:|---:|---:|
| Geleneksel karık | 1.980 | 555 | 934 |
| Takvimli damla | 1.031 | 596 | 9 |
| Sensör eşikli damla | 873 | 556 | 0 |
| **Damla (EnKF + MPC)** | **1.005** | **600** | **2** |
| Kâhin (tam bilgi) | 989 | 600 | 0 |

Dijital ikizin katkısını E2 ölçer. Tahminini sensör okumalarıyla düzeltmeyen Damla'ya göre EnKF'li Damla, 30 sezonda ortalama 16 mm daha az su kullandı [2; 30] ve 2,5 kg/da daha çok verim aldı [1,1; 3,9]. Köşeli parantezler %95 güven aralığıdır.

### İyi ayarlanmış kurallara karşı

Yukarıdaki tabloda takvim ve eşik kuralları tek bir ayarla koştu. Özellikle eşik kuralı zayıf bir rakiptir: bitki strese girmeden sulamaya başlamaz. E5 bu yüzden her kuralı on ayarla dener ve her sezonda Damla'nın verimini, kuralın **aynı suyla** alacağı verimle karşılaştırır. Değerler Damla'nın verim farkıdır (kg/da):

| Koşul | Sezon | Takvime göre | Ham sondalı eşiğe göre | İkizli eşiğe göre |
|---|---:|---:|---:|---:|
| Temel: su her gün, pompa 1.500 m³/gün | 30 | +5,9 [4,6; 7,2] | +4,4 [3,3; 5,4] | +0,9 [0,4; 1,5] |
| Su haftada 5 gün | 10 | +4,6 [1,7; 7,6] | +19,2 [16,5; 21,9] | +14,3 [11,8; 16,8] |
| Pompa 1.000 m³/gün | 10 | −1,4 [−4,6; 1,8] | +15,1 [11,6; 18,5] | +11,3 [8,8; 13,8] |
| Akçakale: daha sıcak ve kurak | 10 | +1,3 [−1,3; 4,0] | +12,7 [9,9; 15,5] | +6,5 [4,4; 8,7] |

Su haftada beş gün geldiğinde Damla eşik kurallarını açık farkla geçti. Takvim kuralına göre üstünlüğü ise sınırda: aralık sıfırı içermiyor, ama 12 karşılaştırma birlikte değerlendirilince p = 0,06 (Holm düzeltmesi). Pompa darboğaz olduğunda ve Akçakale ikliminde ise iyi ayarlanmış takvim kuralıyla arasında fark gösterilemedi: aralık sıfırı içerir. Temel koşulda, Damla'nın dijital ikizini kullanan eşik kuralı da ona çok yaklaşır.

Kuralların zayıf yanı ayardır. Damla kadar su kullanmaları için gereken çarpan koşula göre ×0,98 ile ×1,66, gereken eşik %36 ile %67 arasında değişti ve bu karşılaştırma için sonuçlara bakılarak seçildi; sahada önceden bilinmez. Damla dört koşulda da aynı ayarlarla çalıştı.

Sonuçlar, gerçek parametreleri sistemden gizlenmiş sanal bir tarlada elde edildi. Sahada kullanmadan önce bir deneme sezonuyla doğrulanmalıdır.
