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

Pano üç sekmeden oluşur: **Bugün** (kararlar, parseller, 7 günlük plan), **Sezon** (nem, sulama, taban suyu ve tuzluluk grafikleri) ve **Stratejiler** (30 sezonluk deney özeti). Telefonda da çalışır.

## Testler

```bash
python -m pytest
```

58 test yaklaşık 20 saniyede geçer. FAO-56 çözümlü örneklerini, su ve tuz kütle korunumunu, EnKF ve MPC davranışını, uçtan uca simülasyonu ve API'yi sınar. GitHub Actions bu testleri her yüklemede Python 3.10 ve 3.14 ile çalıştırır.

## Deneyler

```bash
python scripts/run_experiments.py              # 343 simülasyon, 2 çekirdekte yaklaşık 7,5 dakika
python scripts/run_experiments.py --quick      # kısa deneme
python scripts/run_experiments.py --only E1    # yalnızca strateji karşılaştırması
```

`--processes` çekirdek sayısını belirler. Sonuçlar `results/` klasörüne yazılır:

| Dosya | İçerik |
|---|---|
| `e1_runs.csv`, `e1_summary.json` | E1: 5 strateji × 30 sezon, güven aralıkları, eşleştirilmiş farklar |
| `e2_twin.json` | E2: EnKF'li ve asimilasyonsuz Damla |
| `e3_sensitivity.csv`, `.json` | E3: pompa kapasitesi, su teslimi, iklim, tahmin hatası |
| `e4_multiyear.json` | E4: altı ardışık yıl, iyi ve zayıf drenajlı arazi |
| `demo/*.json` | Çevrimdışı demoda oynatılan sezonlar |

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
tests/         58 otomatik test
results/       simülasyon ve karşılaştırma deney çıktıları
```

## Sonuçlar

30 eşleştirilmiş sezon, 15 ha, 3 parsel, 1.500 m³/gün pompa:

| Strateji | Sulama, mm | Kütlü verim, kg/da | Derine sızma, mm |
|---|---:|---:|---:|
| Geleneksel karık | 1.980 | 555 | 934 |
| Takvimli damla | 1.031 | 596 | 9 |
| Sensör eşikli damla | 873 | 556 | 0 |
| **Damla (EnKF + MPC)** | **1.006** | **599** | **3** |
| Kâhin (tam bilgi) | 989 | 600 | 0 |

Sonuçlar, gerçek parametreleri sistemden gizlenmiş sanal bir tarlada elde edildi. Sahada kullanmadan önce bir deneme sezonuyla doğrulanmalıdır.
