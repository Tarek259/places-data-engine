# RUN-ON-MAC — Places Data Engine v1 على MacBook Air M4

## 0. ما هذه الحزمة

حزمة المصدر الكاملة لمحرك بيانات الأماكن: محرك جمع أماكن محلي (local-first) على قاعدة SQLite واحدة، مع واجهة ويب ثنائية اللغة (عربي RTL / English) تعمل على loopback فقط، وواجهة سطر أوامر (CLI)، وGo worker لجسر Gosom.

```
Places_Data_Engine_Mac_2026-12-25/
├── RUN-ON-MAC.md      ← هذا الملف، اقرأه أولاً
├── GOSOM-NOTICE.md    ← ترخيص Gosom والتثبيت (MIT)
├── STATE.md           ← حالة البناء وحدوده
├── FINAL-HANDOFF.md   ← ما أُنجز، وما هو BLOCKED، وما يقرأه من يكمل
├── Places Data Engine.command  ← انقر مرتين على هذا لتشغيل التطبيق (القسم 0.1)
├── src/               ← شجرة المصدر الكاملة، uv.lock، الاختبارات، MANIFEST
└── workers/gosom/     ← Go worker: main.go، go.mod، go.sum
```

لا تحتوي على قواعد بيانات تجريبية، ولا أرشيفات الأدلة، ولا بيانات القياس. الأرقام كلها في FINAL-HANDOFF.md وفي حزم المراحل السابقة.

تبعيات التشغيل في `pyproject.toml` هي ما يستورده المحرك فعليًا: مكتبة Python القياسية و`httpx`. أدوات المتصفح والتجارب في extras اختيارية، وتفصيلها في الخطوة 3.

ملاحظة عن `STATE.md` و`FINAL-HANDOFF.md`: هما سجل البناء كما جرى في بيئة التطوير، وما فيهما من مسارات مثل `/workspace/places-build` أو `/tmp/phase1/venv` مسارات تاريخية لذلك الجهاز، لا مسارات تحتاجها أنت. لا شيء في الكود أو في الإعدادات يعتمد عليها.

## 0.1 البدء السريع: ما تنقر عليه بالترتيب

المسار الأول الآن هو macOS. الملف التنفيذي يفتح Terminal ليعرض ما يجري، ثم يفتح نافذة التطبيق.

1. **فك الضغط**: انقر مرتين على ملف `.zip`. ينتج مجلد `Places_Data_Engine_Mac_2026-12-25`.
2. **ثبّت uv** إن لم يكن مثبتًا (القسم 3): `brew install uv`. إن كان ناقصًا، الملف التنفيذي يخبرك ويعطيك أمر التثبيت.
3. **انقر مرتين** على `Places Data Engine.command` في أعلى المجلد.
   إن منع macOS فتحه برسالة "cannot be opened because it is from an unidentified developer": انقر عليه بزر الفأرة الأيمن ← Open ← Open. مرة واحدة فقط، وبعدها يُفتح بالنقر المزدوج عادةً. البديل من Terminal:

   ```sh
   xattr -dr com.apple.quarantine ~/Downloads/Places_Data_Engine_Mac_2026-12-25
   ```

4. **ما تراه أول مرة.** في نافذة Terminal:

   ```
   التثبيت الأول: تهيئة البيئة من ملف القفل (نحو دقيقة، مرة واحدة فقط)...
   ...
   تشغيل محرك بيانات الأماكن...

   desktop window: http://127.0.0.1:PORT/?lang=ar (workspace /Users/.../Library/Application Support/PlacesDataEngine/app.sqlite)
   desktop backend: cocoa
   ```

   ثم تُفتح نافذة عنوانها `محرك بيانات الأماكن · Places Data Engine`، بعد أن تكون الصفحة قد رُسمت، وفي أعلى الشاشة شريط قوائم التطبيق: Places Data Engine (About وSettings بـ Cmd+,) وFile وView (لوحة التحكم Cmd+1، المهام Cmd+2، النتائج Cmd+3) وJob (إظهار مجلد البيانات) وHelp. القسم 17 يشرحها.، فيها لوحة تحكم عربية من اليمين إلى اليسار، و`0 مكان محفوظ · 0 المهام` لأنها قاعدة جديدة، ونموذج «مهمة جديدة» (المصدر، الفئة، النطاق)، وفي أعلى النافذة قائمة `Design · التصميم` بأربعة مداخل: الواجهة الحالية كما هي، A · Ledger، B · Control room، C · Catalogue.

   `desktop backend: cocoa` هو السطر المهم: معناه أن النافذة تستخدم WKWebView من النظام، لا متصفحًا مضمّنًا. أول تشغيل ينشئ قاعدة البيانات في `~/Library/Application Support/PlacesDataEngine/app.sqlite` وتبقى بين التشغيلات.

5. **الإغلاق**: أغلق النافذة، فينتهي أمر Terminal وحده.
6. **تطبيق في الـDock بدل Terminal**: القسم 16.

## 1. المتطلبات

- macOS 14 أو أحدث على Apple Silicon (M4).
- Xcode Command Line Tools، لبناء الـGo worker فقط: `xcode-select --install`
- اتصال إنترنت مرة واحدة: لتثبيت حزم Python ولبناء الـworker.
- لا تحتاج Python مثبتًا مسبقًا. uv ينزّل Python 3.14.11 بنفسه.
- مساحة قرص: أقل من 1 GB (الحزمة 600 KB، الـvirtualenv نحو 300 MB، ونسخة Gosom نحو 28 MB).

## 2. الخطوة 1: فك الضغط والتحقق

```sh
cd ~/Downloads
unzip Places_Data_Engine_Mac_2026-12-25.zip
cd Places_Data_Engine_Mac_2026-12-25
ls
```

المتوقع:

```
FINAL-HANDOFF.md  GOSOM-NOTICE.md  RUN-ON-MAC.md  STATE.md  src  workers
```

تحقق من سلامة كل ملف:

```sh
cd src
shasum -a 256 -c MANIFEST.sha256 | tail -5
```

المتوقع: كل سطر ينتهي بـ `OK`. أي `FAILED` يعني أن الملف تغيّر بعد التغليف: توقف وأبلغني باسم الملف.

## 3. الخطوة 2: تثبيت uv بالإصدار المحدد

المشروع يفرض `uv 0.14.0` بالضبط (`required-version = "==0.14.0"` في pyproject.toml)، وأي إصدار آخر سيرفض العمل.

```sh
curl -LsSf https://astral.sh/uv/0.14.0/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
uv --version
```

المتوقع: `uv 0.14.0 (aarch64-apple-darwin)`.

إذا ظهر إصدار آخر: `uv self update 0.14.0`، أو أعد أمر التثبيت أعلاه. أضف سطر `export PATH` إلى `~/.zshrc` إن أردته دائمًا.

## 4. الخطوة 3: تثبيت البيئة من ملف القفل

```sh
cd ~/Downloads/Places_Data_Engine_Mac_2026-12-25/src
uv sync --frozen
```

`--frozen` يعني: ثبّت من uv.lock كما هو، دون إعادة حل الاعتماديات. هذا ما يجعل البيئة مطابقة للبيئة التي اجتازت الاختبارات.

المتوقع: سطور تبدأ بـ `+`، بلا سطر خطأ، وحجم البيئة نحو 32 MB. التثبيت الافتراضي يشمل تبعيات التشغيل الحقيقية فقط: مكتبة Python القياسية و`httpx`. لا يشمل متصفحًا ولا أدوات أتمتة.

**الـextras الاختيارية.** هناك حزمان خارج التثبيت الافتراضي، ولا يحتاجهما تشغيل المحرك:

| extra | ماذا يضيف | من يحتاجه |
|---|---|---|
| `spikes` | `msgspec` و`pydantic` | اختبارات مقارنة الـdecoders في `tests/test_s02_fixtures.py` |
| `browser` | `scrapling[fetchers]==0.5.4` ومعه playwright وpatchright وcurl_cffi (نحو 344 MB) | `tests/test_environment.py::test_scrapling_api_surface`، وسكربت `scripts/env_inventory.py`، ومشغّل أدلة S02 |
| `desktop` | `pywebview` (نحو 6 MB، مقاس: 28,663,272 بايت ← 34,791,524 بايت) | من يريد نافذة تطبيق بدل تبويب متصفح. على macOS يستخدم WKWebView المدمج في النظام فلا يحمل متصفحًا. التفاصيل في القسم 15 |

لتثبيتهما: `uv sync --frozen --extra spikes --extra browser`. بدونهما لا يفشل شيء: الاختبارات التي تحتاجهما تُتخطّى برسالة صريحة، والباقي يعمل.

```sh
ls .venv/bin/python && .venv/bin/python -V
```

المتوقع: مسار الملف، ثم `Python 3.14.11`.

إذا اشتكى من `requires-python`: نفّذ `uv python install 3.14.11` ثم أعد `uv sync --frozen`.

## 5. الخطوة 4: تشغيل الاختبارات

```sh
uv run pytest -q
```

المتوقع على تثبيت افتراضي (بلا extras): `103 passed, 2 skipped` مع مدة بالثواني. السطران المتخطّيان يمثّلان 12 اختبارًا: 11 في `tests/test_s02_fixtures.py` (تحتاج `spikes`) وواحد في `tests/test_environment.py` (يحتاج `browser`). هذا سلوك مقصود، لا خلل.

المتوقع بعد `uv sync --frozen --extra spikes --extra browser`: `115 passed` بلا أي تخطٍّ. أضفت ستة اختبارات لسطح المكتب (`tests/test_desktop.py`) تعمل بلا `desktop` extra وبلا شاشة، لأنها تختبر نصف الخادم فقط.

الرقم الكامل 115 = 86 من خط الأساس + 12 لحالة Partial + 11 للتصاميم الثلاثة + 6 لسطح المكتب.

إذا فشل اختبار: لا تكمل. `uv run pytest -x -q` يوقفك عند أول فشل مع نصه.

## 6. الخطوة 5: تهيئة مساحة العمل

```sh
uv run places-data-engine init
```

المتوقع بالضبط:

```
workspace ready: places_data/app.sqlite pragmas={'journal_mode': 'wal', 'synchronous': 2, 'foreign_keys': 1}
```

هذا ينشئ قاعدة SQLite واحدة. `journal_mode=wal` و`synchronous=2` (أي FULL) مقصودان: الحسم (ACK) يقع بعد الـcommit، لا قبله.

## 7. الخطوة 6: بناء الـGo worker على arm64

الـworker هو جسر Gosom، مصدره `workers/gosom/main.go`. اعتماديته `github.com/gosom/google-maps-scraper` مثبتة على commit محدد، وgo.mod يشير إليها بمسار نسبي `./third_party/google-maps-scraper`، فانسخها أولاً:

```sh
cd ~/Downloads/Places_Data_Engine_Mac_2026-12-25/workers/gosom
git clone https://github.com/gosom/google-maps-scraper third_party/google-maps-scraper
cd third_party/google-maps-scraper
git checkout 0c97c9234ead3cbd1f4d7c7326916129fae9a95f
cd ../..
go version
```

المتوقع: `go version go1.27.5 darwin/arm64`. إن لم يكن Go مثبتًا: `brew install go`. المشروع يعلن `go 1.27.5` في go.mod، وإذا كان إصدارك أقدم سينزّل أداة Go المطلوبة تلقائيًا.

```sh
CGO_ENABLED=0 go build -o gosom-worker .
ls -l gosom-worker
file gosom-worker
```

المتوقع: ملف بنحو 33 MB، و`file` يقول `Mach-O 64-bit arm64 executable`.

تحققت من هذا البناء هنا ببناء متقاطع (cross-compile) إلى `darwin/arm64`: نجح، الحجم 33,023,554 بايت، وSHA-256 هو `e54c888160a0a8fc093da44ff99eab39b2f1451951d08a84079d6604d6e85715`. لا تقارن البصمة: Go يُضمّن مسار البناء داخل الملف، فالبصمة تتغير بتغير المجلد وإصدار الأدوات (بنيتان لنفس المصدر في مجلدين مختلفين أعطتا بصمتين مختلفتين). المهم أن `file` يقول arm64 وأن الحجم في حدود 33 MB. تشغيله على arm64 نفسه غير مُثبت من هنا.

**مهم:** بناء الـworker آمن ولا يلمس الشبكة. تشغيله على Google Maps هو بالضبط العملية الممنوعة حتى تحسم مسألة التصريح (S01)، فلا تشغّله على مصدر حي. الواجهة والـCLI يجمعان عبر محوّل OpenStreetMap المكتوب بـPython، لا عبر هذا الـworker.

## 8. الخطوة 7: تشغيل التطبيق

```sh
cd ~/Downloads/Places_Data_Engine_Mac_2026-12-25/src
uv run places-data-engine serve
```

المتوقع:

```
Places Data Engine workbench: http://127.0.0.1:8765/ (loopback only)
```

ثم يبقى الأمر معلقًا، وهذا طبيعي: هو الخادم. افتح `http://127.0.0.1:8765/` في Chrome. الصفحة عربية RTL افتراضيًا وفيها مفتاح إلى English. للإيقاف: Ctrl+C.

**أو بنافذة تطبيق بدل المتصفح** (بعد `uv sync --frozen --extra desktop`، انظر القسم 15):

```sh
uv run places-data-engine desktop
```

نفس الخادم يعمل داخل العملية نفسها، والنافذة تعرضه. تُطبع عند الإقلاع سطور مثل `desktop window: http://127.0.0.1:PORT/?lang=ar` ثم `desktop backend: cocoa`. لا تفتح تبويب متصفح.

## 9. الخطوة 8: أول مهمة

من الواجهة: المصدر `osm_overpass`، الفئة `cafe`، والنطاق `30.04,31.23,30.05,31.24`، ثم ابدأ.

أو من نافذة طرفية أخرى:

```sh
cd ~/Downloads/Places_Data_Engine_Mac_2026-12-25/src
uv run places-data-engine run --source osm_overpass --category cafe --bbox 30.04,31.23,30.05,31.24
```

هذا يخرج إلى الإنترنت ويستعلم Overpass. لم أشغّله من بيئة البناء، لأن قاعدة العمل تمنع أي اتصال شبكي لجمع المصادر. الشكل المتوقع من الكود: سطر `job <id> created (N tiles), running…`، ثم JSON للمهمة فيه `"status": "completed"`، ورمز خروج 0. عدد الأماكن يعتمد على المنطقة، ولا أعطي رقمًا لم أقسه.

```sh
uv run places-data-engine jobs
uv run places-data-engine status <job_id>
uv run places-data-engine search "مقهى"
```

## 10. المصادر والتصريح

```sh
uv run places-data-engine sources
```

المتوقع بالضبط:

```
osm_overpass: OpenStreetMap (Overpass, targeted) — enabled
overture_places: Overture Maps Places — disabled (stub: pinned-release GeoParquet reader not implemented in v1)
google_maps: Google Maps (non-Places-API adapter contract) — disabled (disabled: live operation blocked pending verifiable permission evidence (S01; owner attestation unverified))
```

وماذا يحدث إذا طلبت مصدرًا غير مصرح به:

```sh
uv run places-data-engine run --source google_maps --category cafe --bbox 30.04,31.23,30.05,31.24
```

المتوقع:

```
error: source google_maps unavailable: disabled: live operation blocked pending verifiable permission evidence (S01; owner attestation unverified)
```

ورمز خروج 2، ولا تُنشأ مهمة ولا يُكتب أي شيء في القاعدة. هذا سلوك fail-closed: البوابة تُفحص عند قبول المهمة، وعند الـcommit، وعند التصدير.

## 11. كيف تفرّق تشغيلًا ناجحًا من تشغيل يبدو ناجحًا

علامات النجاح الحقيقي، وكلها معًا:

1. `status <job_id>` يُظهر `"status": "completed"` و`"status_display": "completed"`.
2. يوجد صف ختم في `seed_completions`:
   ```sh
   sqlite3 places_data/app.sqlite "SELECT COUNT(*) FROM seed_completions;"
   ```
   المتوقع: رقم أكبر من صفر.
3. عدد الـreceipts النهائية يساوي عدد الـordinals في الخطة:
   ```sh
   sqlite3 places_data/app.sqlite "SELECT (SELECT COUNT(*) FROM chunk_receipts_v3 WHERE terminal=1), (SELECT COUNT(*) FROM job_plan);"
   ```
   المتوقع: رقمان متساويان.
4. الأماكن المحفوظة لها إحداثيات داخل النطاق و`attribution` غير فارغ:
   ```sh
   sqlite3 places_data/app.sqlite "SELECT COUNT(*) FROM places;"
   sqlite3 places_data/app.sqlite "SELECT COUNT(*) FROM places WHERE attribution IS NULL OR attribution='';"
   ```
   المتوقع: الأول أكبر من صفر، والثاني صفر.

أشكال تبدو نجاحًا وليست كذلك:

- مهمة `completed` بلا صف في `seed_completions`: ليست مكتملة فعليًا.
- أماكن بلا `attribution`: مخالفة لترخيص ODbL.
- إحداثيات خارج النطاق المطلوب: خلل في الـmapping.
- حالة `partial`: بعض الأجزاء حُسمت والـseed لم يُختم. ليست فشلًا وليست نجاحًا؛ استأنف المهمة.
- `memberships` تزيد بلا زيادة في `places`: تكرارات، لا أماكن جديدة.

## 12. عندما لا يعمل

| ما تراه | السبب | الحل |
|---|---|---|
| uv يرفض `required-version` | إصدار uv مختلف | `uv self update 0.14.0` |
| فشل حل Python 3.14 | لا يوجد 3.14.11 | `uv python install 3.14.11` |
| `uv sync` يفشل على الشبكة | حجب أو proxy | `HTTPS_PROXY=<proxy> uv sync --frozen` |
| `ModuleNotFoundError: msgspec` أو `scrapling` | التثبيت بلا extras | `uv sync --frozen --extra spikes --extra browser` |
| `go: command not found` | لا Go | `brew install go` |
| فشل البناء: `missing go.sum entry` | نسخة Gosom مختلفة | تأكد أن `git checkout` على الـcommit المذكور |
| `Address already in use` | المنفذ 8765 مشغول | `uv run places-data-engine serve --port 8766` |
| مهمة `failed` فورًا | الشبكة أو المصدر | `status <job_id>` واقرأ حقل `error` |
| الواجهة لا تفتح | عنوان غير loopback | استخدم `127.0.0.1` لا عنوان الشبكة |

## 13. ملاحظة على مسار المتصفح (browser leg)

مسار المتصفح في Gosom (scrapemate مع Chromium) لم نتمكن من إثباته في بيئة البناء: Chromium رفض شهادة الـfixture المحلية بـ`ERR_CERT_AUTHORITY_INVALID`، والـrunner المدمج يفرض fetcher متصفح ولا يعرض hook لتمرير launch args. على جهازك يختلف الأمر: Chrome لديك يشمل جهات إصدار شهادات حقيقية، فسبب الفشل هذا غير موجود. هذا توقع مبني على السبب، وليس إثباتًا. إن فشل عندك، احتفظ بنص الخطأ وصنّفه قبل أي محاولة أخرى.

## 14. الترخيص

Gosom بترخيص MIT، مثبت على `0c97c9234ead3cbd1f4d7c7326916129fae9a95f` (v1.33.0). التفاصيل في `GOSOM-NOTICE.md`.

## 15. سطح المكتب: نافذة بدل المتصفح (اختياري)

هذه نافذة تطبيق حقيقية، لا تبويب متصفح: الخادم نفسه يعمل داخل عملية التطبيق على `127.0.0.1` بمنفذ عشوائي، والنافذة تعرض صفحاته عبر webview النظام.

### 15.1 التثبيت

```sh
cd ~/Downloads/Places_Data_Engine_Mac_2026-12-25/src
uv sync --frozen --extra desktop
```

المتوقع: حجم البيئة من 28,663,272 بايت إلى 34,791,524 بايت، أي زيادة نحو 6 MB. الـextra يضيف `pywebview` وحده ولا يجرّ PyQt ولا أي متصفح مضمّن.

### 15.2 التشغيل

```sh
uv run places-data-engine desktop                       # الواجهة الحالية
uv run places-data-engine desktop --design a            # Design A
uv run places-data-engine desktop --design b --lang en  # Design B بالإنجليزية
uv run places-data-engine desktop --db places_data/app.sqlite --width 1280 --height 800
uv run places-data-engine desktop --check               # بلا نافذة: يطبع العنوان ويخرج
```

داخل النافذة شريط قوائم فيه `Design · التصميم` بأربعة مداخل: الواجهة الحالية كما هي، وA · Ledger، وB · Control room، وC · Catalogue. لا اتجاه محدَّد سلفًا ولا شيء يُختار عنك.

### 15.3 كيف تعرف أي webview استُخدم فعلًا

هذا مهم، لأن الفرق في الحجم بين مسار ومسار كبير. عند فتح النافذة يُطبع سطر واحد:

```
desktop backend: cocoa
```

- `cocoa` هو المطلوب على macOS: WKWebView من النظام، بلا متصفح مضمّن، وهذا سبب صغر الحزمة.
- `qt` على macOS يعني أن PyObjC لم يُستورد، فانتقل pywebview إلى Qt بهدوء. عندها تُضاف مئات الميغابايت. الحل: أعد تثبيت PyObjC ثم أعد التشغيل:

```sh
uv pip install pyobjc-core pyobjc-framework-Cocoa
uv run places-data-engine desktop
```

لا تثبّت PyQt6 على macOS لعلاج هذه الحالة؛ ذلك يثبّت المتصفح المضمّن بدل أن يزيله.

للتشخيص التفصيلي عند الفشل:

```sh
PYWEBVIEW_LOG=DEBUG uv run places-data-engine desktop 2>&1 | head -30
```

ولفرض مسار بعينه: `PYWEBVIEW_GUI=cocoa` (القيم المقبولة: cocoa، qt، gtk، winforms، cef، android).

ترتيب المحاولة في pywebview 6.2.1، من كوده: على macOS يجرّب cocoa ثم qt؛ وعلى Linux يجرّب gtk ثم qt؛ وعلى Windows يستخدم winforms (WebView2) وحده.

### 15.4 فخّ Linux

على Linux لا يوجد webview في النظام بالمعنى نفسه: إما GTK/WebKit (حزمة `python3-gi` مع WebKit2GTK) أو Qt WebEngine. من دون GTK/WebKit يجرّ pywebview مسار Qt، وQt WebEngine يحمل Chromium كاملًا. مقاس على جهاز بناء Linux بلا GTK:

| البناء | الحجم |
|---|---|
| CLI وحده (onedir) | 38,363,303 بايت، 53 ملفًا |
| مع سطح المكتب، مسار Qt | 583,655,036 بايت، 2,706 ملفًا |
| مع سطح المكتب، مسار pywebview وحده بلا Qt | نحو 38 MB، لكن النافذة لا تُفتح بلا backend |

لذلك: على macOS وWindows الرقم الصغير هو المتوقع، وعلى Linux إما تُثبّت GTK/WebKit أو تدفع ثمن Chromium. ما قِسته بنفسي هو مسار Linux فقط؛ رقم macOS لم أقِسه لأن قاعدة العمل تمنع بناء نسخة Mac من هنا.

### 15.5 ما لم يُختبر

فتح النافذة وتبديل التصاميم الثلاثة داخلها اختُبر على Linux من بناء onedir مجمّد. مسار cocoa على macOS لم يُشغَّل هنا. إن ظهر `desktop backend: qt` على جهازك، فذلك هو الفرق الذي يجب أن تراه، لا خطأ في التثبيت.

## 16. تطبيق Mac حقيقي: الحزمة .app

الملف التنفيذي `.command` يفتح Terminal. هذه الحزمة تجعل التطبيق أيقونة في الـDock تُفتح بالنقر المزدوج بلا Terminal.

### 16.1 لماذا PyInstaller

- المحرك جُمّد بـPyInstaller فعلاً ونجح على Linux (onedir للـCLI: 38,363,303 بايت)، فالأداة نفسها تحمل مدخل سطح المكتب بلا خط تعبئة ثانٍ يجب مزامنته.
- خطوة BUNDLE في PyInstaller تكتب `.app` حقيقية فيها Info.plist ومعرّف حزمة ومكان للأيقونة، وهذا معنى «يفتح كتطبيق» على macOS.
- pywebview يوفّر hook جاهزًا لـPyInstaller (entry point `pyinstaller40`، وملفه `webview/__pyinstaller/hook-webview.py`)، فملفات JS الخاصة به تُجمع تلقائيًا.
- البديل Briefcase يعني تخطيط مشروع ثانيًا وقالبًا خاصًا لصالح تطبيق واحد؛ والغلاف النصي حول شجرة المصدر يعطي نافذة Terminal لا تطبيق Dock.

### 16.2 البناء على جهازك

```sh
cd ~/Downloads/Places_Data_Engine_Mac_2026-12-25/src
./packaging/build_macos_app.sh
```

المتوقع: `arch: arm64`، ثم سطور uv، ثم PyInstaller، وينتهي بـ:

```
built: dist/Places Data Engine.app
size:  ...
```

الحجم لم أقِسه على macOS؛ لا أعطي رقمًا لم أقِسه. المتوقع عشرات الميغابايت لا مئات، لأن WKWebView من النظام وليس مضمّنًا.

### 16.3 التشغيل

انقر مرتين على `src/dist/Places Data Engine.app`، أو:

```sh
open "src/dist/Places Data Engine.app"
```

النافذة نفسها والقاعدة نفسها في `~/Library/Application Support/PlacesDataEngine/`. الحزمة تحمل ما تحتاجه، فيمكن نقلها إلى `/Applications`.

### 16.4 التوقيع وGatekeeper

التطبيق غير موقّع: لا حساب Apple Developer ولا شهادة، لأن ذلك شراء، وقاعدة العمل تمنعه. السكربت يوقّعه توقيعًا مخصصًا (`codesign --force --deep --sign -`) لأن نواة arm64 ترفض تنفيذ ملف غير موقّع أصلًا؛ هذا ليس notarization ولا يمنع تحذير Gatekeeper.

أول فتح: زر الفأرة الأيمن ← Open ← Open. أو:

```sh
xattr -cr "dist/Places Data Engine.app"
```

لا تعطّل Gatekeeper على الجهاز كله؛ لا حاجة لذلك.

### 16.5 المعمارية

البناء native على الجهاز: على M4 ينتج arm64. `target_arch=None` في الـspec تعني معمارية الجهاز نفسها، فلا شيء يفترض Intel ولا حاجة إلى Rosetta. universal2 لا يضيف شيئًا هنا ويزيد الحجم.

### 16.6 ما لم أتحقق منه على macOS

لم أبنِ الـ`.app` ولم أفتحه: بيئة البناء Linux، وبناء نسخة Mac من هنا ممنوع بقاعدة العمل. تحققت مما يمكن تحقيقه بلا Mac:

- ملف الـspec يُصرَّف كـPython بلا خطأ.
- كل وسائط `Analysis` موجودة في توقيع PyInstaller 6.22.3 المثبّت، والأصناف `EXE` و`COLLECT` و`PYZ` و`BUNDLE` موجودة في تلك النسخة.
- `collect_submodules('places_data_engine')` يعيد 21 وحدة بينها `desktop`، وهو ما يعتمد عليه سطر الـhidden imports.
- `webview/platforms/cocoa.py` موجود في pywebview 6.2.1، وهو المسار الذي يطلبه الـspec صراحةً.
- سكربت البناء يرفض العمل خارج macOS برمز خروج 2 ورسالة واضحة.
- منطق `Places Data Engine.command` اختُبر بمحاكاة `uv`: ينتقل إلى `src`، ويشغّل `sync --frozen --extra desktop` عند غياب `.venv`، ثم `run --frozen --extra desktop places-data-engine desktop`.

ما يبقى غير مُتحقَّق حتى أول تشغيل عندك: نجاح البناء فعلًا، فتح الـ`.app`، ظهور `desktop backend: cocoa`، وحجم الحزمة النهائي.

## 17. ما يفعله التطبيق كتطبيق Mac

هذه هي السلوكيات التي تفصله عن «صفحة داخل إطار». كلها مبنية، وما لم يُختبر على macOS مذكور في القسم 16.6.

### 17.1 شريط القوائم

| القائمة | العناصر |
|---|---|
| Places Data Engine | About (لوحة خاصة بالتطبيق لا تقول Python) · Settings… (⌘,) · Services · Hide · Hide Others · Quit (⌘Q) |
| File | New Job… · Export Results… · Close Window (⌘W) |
| View | Dashboard (⌘1) · Jobs (⌘2) · Results (⌘3) · Enter Full Screen (⌃⌘F) · Switch Language (⌘L) · Reload (⌘R) |
| Job | Reveal Data Folder in Finder |
| Help | Places Data Engine Help |

قائمة **Design ليست في التطبيق**. تُبنى فقط عند تشغيل `desktop --design-switcher`، وهي أداة تطوير لمقارنة الاتجاهات الثلاثة قبل أن يُختار واحد.

### 17.2 النافذة والحياة

- تُنشأ مخفية وتُعرض بعد أن ترسم الصفحة، فلا يظهر إطار نصف مرسوم.
- تتذكر حجمها وموضعها بين التشغيلات، وحدها الأدنى 880×560.
- إغلاق النافذة يوقف الخادم ويحرر المنفذ. لا عملية تبقى معلقة.
- نسخة واحدة لكل مستخدم: تشغيل ثانٍ يقدّم النافذة القائمة ويخرج برمز 0 بدل أن يبدأ خادمًا ثانيًا.
- إغلاق النافذة أثناء مهمة قيد التشغيل يسأل أولًا، و«لا» تلغي الإغلاق.

### 17.3 البيانات والسجلات

| المسار | ما فيه |
|---|---|
| `~/Library/Application Support/PlacesDataEngine/app.sqlite` | قاعدة البيانات |
| `~/Library/Application Support/PlacesDataEngine/window.json` | حجم النافذة وموضعها |
| `~/Library/Logs/PlacesDataEngine/desktop.log` | سجل التطبيق، وهو السجل الوحيد عندما لا توجد نافذة Terminal |

`Job ← Reveal Data Folder in Finder` يفتح هذا المجلد. الصفحة تستطيع أن تطلب من التطبيق إظهار المجلد نفسه فقط: أي مسار آخر يُرفض ويُسجَّل الرفض.

### 17.4 المهام والجدول

- تقدم صادق: خلايا مكتملة من المخطط، أماكن مجموعة، صفوف في الثانية أثناء التشغيل، ووقت منقضٍ. لا نسبة من إجمالي مجهول، ولا وقت متبقٍّ متوقع.
- الأخطاء حالات في صف المهمة مع زر استئناف، لا نوافذ منبثقة.
- عند الانتهاء: إشعار بعدد الأماكن، وشارة على أيقونة الـDock. الشارة تعرض `n/m` أثناء التشغيل. لا إشعار إذا كان التطبيق أمامك.
- الجدول: ترتيب بالنقر على العنوان وعكس الاتجاه بالنقرة الثانية، أعمدة تُغيَّر بالسحب، تحديد بالنقر و⌘-نقر وShift، تنقل بالأسهم، `⌘C` نسخ و`⌘⌥C` مع العناوين، قائمة سياق (نسخ، نسخ مع العناوين، تحديد الكل، إلغاء التحديد، تصدير المحدد، إظهار مجلد البيانات)، و`⌘F` للبحث و`Esc` للعودة إلى الجدول.
- تصدير المحدد يمر عبر `/export?format=csv&ids=…`، والمعاملات القديمة (`format` و`job`) تعمل كما كانت.

### 17.5 حدّ صريح

المحرك يعمل داخل العملية نفسها مع الخادم. فانهيار في المحرك يُسقط النافذة معه، ولا توجد نافذة تعتذر وتعيد التشغيل. هذا اختيار مقصود، لا سهو.
