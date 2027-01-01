# Damla

[![Testler](https://github.com/YSerhatTemel/Damla/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/YSerhatTemel/Damla/actions/workflows/tests.yml)

[English](README.md) · Türkçe

Harran Ovası'nda pamuk için günlük sulama kararı veren karar destek sistemi. Her sabah nem sondalarını okur, dijital ikizi (Ensemble Kalman Filtresi) günceller, pompa kapasitesi altında 7 günlük sulama planını model öngörülü kontrolle (MILP) çözer ve yalnızca bugünün kararını uygular. Bir bitirme projesi prototipidir: tarla, hava ve sensörler simülasyondur; gerçek bir tarlada henüz denenmemiştir.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/dashboard-dark.png">
  <img src="docs/dashboard-light.png" alt="Panonun Bugün sekmesi: günün kararı (Parsel B'ye 22 mm su verin), üç parselin toprak suyu ve 7 günlük sulama planı">
</picture>

**[Demoyu tarayıcıda açın](https://yserhattemel.github.io/Damla/dist/damla-pano-demo.html)**: kayıtlı sezonları oynatır, kurulum gerekmez.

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
| `--token` | yok; `--host` ile üretilir | Simülasyonu değiştirmek için gereken anahtar; `DAMLA_TOKEN` ortam değişkeniyle de verilebilir |
| `--results` | `results/` | **Stratejiler** sekmesinin okuduğu deney klasörü; `DAMLA_RESULTS_DIR` ortam değişkeniyle de verilebilir |

`--host 0.0.0.0` panoyu ağınızdaki başka cihazlara, örneğin telefonunuza açar. Sunucu bu durumda sonunda anahtar olan bir adres yazar: `/#anahtar=...`; adresteki `0.0.0.0` yerine bilgisayarın ağ adresini yazın. Anahtarsız açılan sayfalar yalnızca izleyebilir. Bağlantı şifreli değildir; bunu yalnızca güvendiğiniz bir ağda kullanın.

Pano üç sekmeden oluşur: **Bugün** (kararlar, parseller, 7 günlük plan), **Sezon** (nem, sulama, taban suyu ve tuzluluk grafikleri) ve **Stratejiler** (30 sezonluk deney özeti, iyi ayarlanmış kurallarla karşılaştırma ve modelden sapan tarlalar). Telefonda da çalışır.

Panodaki sayılar, sistemin gerçek bir tarlada da bilebileceği değerlerdir: kararlar, ölçümler ve dijital ikizin tahminleri. Sanal tarlanın gizli değerleri yalnızca "Gerçek (simülasyon)" adlı eğrilerde görünür. Sezon özetindeki verim, sızma ve stres günleri de tahmindir; deney tablolarındaki gerçek değerlerden farklı çıkabilir.

## Testler

```bash
python -m pytest
node --test tests/dashboard.test.js    # pano; Node.js 18 veya üstü ister, paket gerekmez
```

138 Python testi bir iki dakikada geçer. FAO-56 çözümlü örneklerini, su ve tuz kütle korunumunu, EnKF ve MPC davranışını, uçtan uca simülasyonu, API'yi, deney istatistiklerini ve kayıtlı E1, E5 ve E6 sonuçlarının yeniden üretildiğini sınar. 7 pano testi kayıtlı bütün sezonları tarayıcı olmadan çizer ve düğmeleri sahte bir sunucuyla dener. GitHub Actions testlerin hepsini her yüklemede Linux'ta Python 3.10 ve 3.14 ile, Windows'ta ise `requirements-lock.txt` sürümleriyle çalıştırır. Ayrıca paketi kurup panosunu açar.

## Deneyler

```bash
python scripts/run_experiments.py              # 4.063 simülasyon; pille çalışan dizüstünde yaklaşık 40 dakika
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
| `e6_mismatch_runs.csv`, `e6_mismatch.json` | E6: E5'teki karşılaştırma ve asimilasyonsuz Damla, modelden sapan sanal tarlalarda |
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

## Gerçek sonda okuması gönderme

Bir LoRaWAN ağ geçidi ya da MQTT köprüsü her parselin okumalarını gönderebilir (derinlik m, hacimsel nem m³/m³). Okumalar bir sonraki sabahın analizinde kullanılır.

```bash
curl -X POST http://127.0.0.1:8000/api/ingest/A \
  -H 'Content-Type: application/json' \
  -d '{"readings": [{"depth": 0.2, "value": 0.31}, {"depth": 0.4, "value": 0.33}, {"depth": 0.6, "value": 0.34}]}'
```

İlk okumadan sonra o parselin sanal sondaları, sezon baştan başlatılana kadar kapanır. Okuma gelmeyen günde dijital ikiz yalnızca modeline dayanır ve pano bunu söyler. Anahtarlı bir sunucu ayrıca `-H 'Authorization: Bearer <anahtar>'` ister.

Bu, sondaları ve ağ geçidini denemeye yeter, gerçek bir tarlayı sulamaya yetmez. Bunun için üç eksik var:

- ölçülmüş hava, taban suyu ve toprak tuzluluğu ile gerçek hava tahmini; bunların hepsi simülasyondur,
- gerçekte verilen suyun kaydı; Damla kararının uygulandığını varsayar,
- kalıcı kayıt; sezon bellekte tutulur ve sunucu kapanınca silinir.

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
tests/         138 Python testi ve 7 pano testi
docs/          ekran görüntüleri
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

### Tarla modelden farklı davranırsa

Yukarıdaki deneylerde sanal tarla, dijital ikizle aynı denklemleri izler. Yalnızca toprak sınırları, bitki katsayısı ve sensör hataları farklıdır ve bunlar sistemden gizlenir. Gerçek bir tarla davranışıyla da farklı olur. E6'da tarla bu yüzden modelden beş yönden sapar ve bunu ne Damla ne de kurallar bilir. Sapmaların büyüklüğü ilk koşudan önce yapılmış varsayımlardır; Harran'da ölçülmedi. Karşılaştırma yukarıdakiyle aynıdır ve 10 sezonu kapsar:

| Sanal tarla | Damla'nın verimi, kg/da | Takvime göre | Ham sondalı eşiğe göre | İkizli eşiğe göre |
|---|---:|---:|---:|---:|
| Kökler 1,2 m yerine 0,9 m derine iner | 599 | +7,8 [4,0; 11,5] | +6,6 [4,5; 8,7] | +0,9 [−0,1; 1,9] |
| Stres, kullanılabilir suyun %65'i yerine %50'si tükenince başlar | 588 | +7,4 [4,2; 10,5] | +10,5 [7,1; 13,8] | +2,8 [0,3; 5,3] |
| Bitki takvimden 10 gün önde gelişir | 599 | +12,2 [9,5; 15,0] | +7,3 [4,5; 10,1] | +4,7 [3,0; 6,4] |
| Sulamanın %15'i çatlaklardan köklerin altına kaçar | 597 | +4,1 [1,3; 6,9] | +11,0 [8,9; 13,1] | +4,0 [2,2; 5,8] |
| Sondaların bulunduğu üst toprak alttakinden nemlidir | 592 | +4,6 [2,1; 7,1] | +7,9 [6,0; 9,7] | −0,5 [−3,3; 2,4] |
| Beşi birden | 563 | +7,3 [4,5; 10,0] | +11,1 [7,6; 14,5] | +6,4 [3,6; 9,2] |

Damla her durumda takvimin ve ham sondalı eşiğin önünde kaldı. Dijital ikizini okuyan eşik kuralına göre farkı üç durumda belirgindir: erken gelişme, çatlaklar ve beşi birden. Öteki üçünde, 18 karşılaştırma birlikte değerlendirilince bir fark gösterilemedi.

Kuralların önünde kalması, sapmaların zararsız olduğu anlamına gelmez:

- Beşi birleşince Damla 1.120 mm suyla 563 kg/da aldı. Model doğruyken aynı on sezonda 990 mm suyla 600 kg/da almıştı. Damla az suladı: çarpanı ×2,5 olan takvim 1.456 mm suyla 588 kg/da aldı.
- Sondalar en çok, tarla modelin beklediğinden fazla su tükettiğinde işe yaradı. Tahminini düzeltmeyen Damla'ya göre erken gelişmede 17 kg/da, çatlaklarda 22 kg/da, beşi birleşince 35 kg/da kazandırdı.
- Sondalar yanıltabilir de. Üst toprak daha nemli olduğunda ve stres erken başladığında, düzeltme yapan Damla yapmayana göre yaklaşık 50 mm daha az suladı ve yaklaşık 6 kg/da daha az verim aldı. Bu iki kayıp sınırdadır: güven aralıkları sıfıra kadar uzanır.

Bu sayfadaki bütün sonuçlar sanal bir tarladan gelir. Sahada kullanmadan önce bir deneme sezonuyla doğrulanmalıdır.

## Kaynaklar

- Akın, S. ve Şimşek, M. (2021). Harran Ovası'nda çiftçi koşullarında sulamadan dönen sularda kalite-kantitenin izlenmesi ve su uygulama randımanın saptanması. *Ege Üniversitesi Ziraat Fakültesi Dergisi*, 58(3), 365–376. https://doi.org/10.20289/zfdergi.668163 (geleneksel karık sulama ve çiftçi verimi)
- Allen, R. G., Pereira, L. S., Raes, D. ve Smith, M. (1998). *Crop evapotranspiration: Guidelines for computing crop water requirements*. FAO Irrigation and Drainage Paper 56. https://www.fao.org/4/x0490e/x0490e00.htm (referans evapotranspirasyon, bitki ve toprak parametreleri, su stresi, tuzluluğun etkisi, verim)
- Evensen, G. (2003). The Ensemble Kalman Filter: Theoretical formulation and practical implementation. *Ocean Dynamics*, 53, 343–367. https://doi.org/10.1007/s10236-003-0036-9 (dijital ikiz)
- Huangfu, Q. ve Hall, J. A. J. (2018). Parallelizing the dual revised simplex method. *Mathematical Programming Computation*, 10(1), 119–142. https://doi.org/10.1007/s12532-017-0130-5 (sulama planını çözen HiGHS)
- Kum, G. (2022). Yarıkurak sahalarda referans evapotranspirasyonun (ETo) alansal dağılımı ve zamansal değişimi: Şanlıurfa örneği. *Türk Coğrafya Dergisi*, 80, 87–96. https://doi.org/10.17211/tcd.1116059 (nem ve rüzgâr kalibrasyonu)
- Richardson, C. W. (1981). Stochastic simulation of daily precipitation, temperature, and solar radiation. *Water Resources Research*, 17(1), 182–190. https://doi.org/10.1029/WR017i001p00182 (hava üreteci)
- Meteoroloji Genel Müdürlüğü (MGM). Şanlıurfa iklim normalleri, 1929–2025. https://www.mgm.gov.tr/Veridegerlendirme/Il-Ve-Ilceler-Istatistik.Aspx?m=SANLIURFA (sıcaklık, güneşlenme, yağış)

## Lisans

[MIT](LICENSE)
