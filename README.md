# Power BI Direct `.pbix` MCP Server (`powerbi-pbix-mcp`)

سيرفر **MCP (Model Context Protocol)** متكامل بيتوصل **مباشرةً بملف `.pbix` في Power BI Desktop** (بدون الحاجة لـ PBIP نهائياً) وبيقدر يبني:
- **Calculated Tables** (مثل `DimDate` و `_Measures`)
- **Calculated Columns & Relationships**
- **DAX Measures** (منظمة في Display Folders وبـ Format Strings وتعريفات واضحة)
- **Dashboards & Reports كاملة متكاملة بالـ Charts والـ KPI Cards والـ Slicers والـ Theme** مباشرة جوه نفس ملف الـ `.pbix` (بيدعم تلقائياً **PBIR-inside-PBIX** الحديث في Power BI Desktop 2026 وكمان **Legacy `Report/Layout`** القديم!)

---

## المعمارية: نظام الـ 4 مراحل الإجباري (Strict 4-Stage Workflow)

السيرفر فيه **State Machine** بتمنع القفز بين المراحل أو التنفيذ بدون موافقتك الصريحة:

| المرحلة | الأداة (MCP Tool) | بيعمل إيه بالظبط؟ |
|---|---|---|
| **المرحلة 1: الفحص الأولي والأسئلة** | `stage1_discover_and_ask` → `stage1_submit_answers` | بيشوف الجداول والأعمدة والتواريخ والأرقام في ملف الـ `.pbix` لأول مرة، وبيطلعلك أسئلة ذكية ومحددة عن التفاصيل اللي مستحيل تتعرف من الداتا لوحدها (الهدف، الجمهور، عمود التاريخ الرسمي، العملة/الضريبة، استبعاد المرتجعات/الملغي، الـ Targets، لغة وشكل الداشبورد). |
| **المرحلة 2: الفهم العميق للداتا** | `stage2_deep_understand` | بيشغل استعلامات DAX حقيقية على كل جدول وعمود (عدد الصفوف، القيم الفريدة، نسبة الـ Nulls، Min/Max/Sum/Avg، أكتر القيم تكراراً، صحة الـ Star Schema) وبيدمجها مع إجاباتك عشان يحدد مجال البيزنس بدقة ويقترح التعديلات المطلوبة. |
| **المرحلة 3: التخطيط + صور المعاينة بالأرقام الحقيقية + بوابة الموافقة** | `stage3_plan_and_preview` → `stage3_get_preview_image` → `stage3_approve_plan` | بيخطط كل جدول وـ Relationship وـ Measure (بالمعادلة الـ DAX وشرح سبب وجودها) وكل صفحة وكل Chart، وبيحسب **الأرقام الحقيقية من الداتا بدون تعديل الملف** عن طريق `DEFINE MEASURE ... EVALUATE ...`، وبيرسم **صور PNG عالية الدقة لكل صفحة داشبورد بالأرقام الحقيقية** + ملف Blueprint كامل، ومبيسمحش بالتنفيذ إلا بعد موافقتك الصريحة. |
| **المرحلة 4: التنفيذ الكامل داخل الـ `.pbix`** | `stage4_apply_model` → `stage4_apply_report` | 1️⃣ بينفذ الـ Tables والـ Relationships والـ Measures **Live جوه Power BI Desktop عبر TOM** ويتأكد إن كل Measure شغال بدون أخطاء.<br>2️⃣ بعد ما تضغط `Ctrl+S` وتقفل Power BI Desktop، بيعمل **Backup تلقائي** للملف وبيحقن الـ Theme والصفحات والـ Charts (باستخدام Native Power BI Visuals فقط، بدون تداخل، وبدون أي Visuals معقدة أو غير مدعومة) مباشرة جوه الـ `.pbix`، وبيشيل `SecurityBindings` عشان يفتح في Power BI Desktop بنظافة تامة! |

---

## أسهل طريقتين للتثبيت على Claude Desktop (بدون أي تعديل JSON!)

### الطريقة 1 (الأسهل على الإطلاق — كإضافة جاهزة `.mcpb` بضغطة واحدة ⚡)
1. حمّل ملف الإضافة **`powerbi-pbix-mcp.mcpb`** مباشرة (حجمه 72 KB فقط):
   👉 [تحميل `powerbi-pbix-mcp.mcpb` (أحدث نسخة)](https://github.com/Mbasha36/powerbi-pbix-mcp/raw/main/releases/powerbi-pbix-mcp.mcpb)
2. **اضغط دبل كليك على الملف** (أو اسحبه وأفلته جوه **Claude Desktop**، أو من `Settings → Extensions → Advanced settings → Install Extension…`).
3. اضغط **Install** — الإضافة بتجهز نفسها تلقائياً في أول تشغيل (بتعمل `.venv` وتثبت المكتبات وتحمّل مكتبات Microsoft TOM & ADOMD.NET لوحدها بدون أي خطوات يدوية!).

### الطريقة 2 (سطر واحد في PowerShell على Windows — تثبيت وربط تلقائي)

- **لـ Claude Desktop**:
  ```powershell
  irm https://raw.githubusercontent.com/Mbasha36/powerbi-pbix-mcp/main/scripts/install_for_claude.ps1 | iex
  ```
- **لـ Antigravity (Desktop App / IDE / CLI)**:
  ```powershell
  irm https://raw.githubusercontent.com/Mbasha36/powerbi-pbix-mcp/main/scripts/install_for_antigravity.ps1 | iex
  ```
- **لـ ChatGPT Desktop App و OpenAI Codex (CLI & IDE)**:
  ```powershell
  irm https://raw.githubusercontent.com/Mbasha36/powerbi-pbix-mcp/main/scripts/install_for_codex_chatgpt.ps1 | iex
  ```

كل سكربت بيحمل أحدث نسخة، ويثبت المكتبات ومكتبات Microsoft TOM & ADOMD.NET، ويسجّل الإضافة والـ Skill تلقائياً، ويختبر الاتصال الحي بـ Power BI Desktop قدامك!

---

## التشغيل اليدوي / للمطورين (Manual Setup)

### المتطلبات
- **Windows 10/11** مع **Power BI Desktop** (سواء نسخة Microsoft Store أو EXE العادية)
- **Python 3.11+**

### التثبيت
افتح PowerShell داخل مجلد المشروع وشغّل:
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup_windows.ps1
```
السكربت بيعمل تلقائياً:
1. إنشاء `.venv` وتثبيت `powerbi-pbix-mcp` وكل المكتبات المطلوبة (`mcp`, `pydantic`, `matplotlib`, `pillow`, `arabic-reshaper`, `python-bidi`).
2. تحميل مكتبات مايكروسوفت الرسمية (`Microsoft.AnalysisServices.Tabular` و `Microsoft.AnalysisServices.AdomdClient`) في مجلد `lib/`.
3. طباعة إعداد الـ JSON الجاهز للنسخ في **Claude Desktop / Antigravity / Cursor / VS Code**.

---

## ربط الـ MCP يدوياً مع Antigravity أو Cursor أو VS Code

أضف البلوك ده في ملف إعدادات الـ MCP Client بتاعك (مع تعديل المسار لمكان المشروع على جهازك):

```json
{
  "mcpServers": {
    "powerbi-pbix": {
      "command": "C:\\path\\to\\powerbi-pbix-mcp\\.venv\\Scripts\\python.exe",
      "args": ["-m", "powerbi_pbix_mcp"]
    }
  }
}
```

> تقدر كمان تنسخ ملف [`SKILL.md`](./SKILL.md) داخل مجلد الـ Skills في Antigravity أو Claude Code عشان الـ Agent يلتزم بنظام الـ 4 مراحل تلقائياً.

---

## إزاي تستخدمه خطوة بخطوة؟

1. افتح ملف الـ `.pbix` بتاعك في **Power BI Desktop**.
2. في الشات (Claude Desktop / Antigravity / Cursor) اكتب:
   > "استخدم powerbi-pbix MCP وابنيلي داشبورد كاملة لملف `C:\Data\Sales.pbix` بنظام الـ 4 مراحل."
3. **المرحلة 1**: الـ Agent هيتوصل بالملف المفتوح ويسألك أسئلة سريعة عن تفاصيل البيزنس → جاوبه عليها.
4. **المرحلة 2**: هيفحص الداتا بالكامل ويقولك فهمه الكامل للداتا وجودتها.
5. **المرحلة 3**: هيوريك **صور الداشبورد بالأرقام الحقيقية** وكل الـ Measures ومعادلاتها وتفاصيلها → راجعها ولو عايز تعديل قله، ولما توافق قله "موافق، نفّذ".
6. **المرحلة 4**:
   - هينشئ كل الـ Tables و الـ Relationships و الـ Measures Live جوه Power BI Desktop ويختبرهم واحد واحد.
   - هيطلب منك تضغط `Ctrl+S` وتقفل Power BI Desktop.
   - هيحقن الداشبورد والـ Charts والـ Theme مباشرة جوه ملف الـ `.pbix` (بعد أخذ نسخة Backup تلقائية) ويفتحهولك جاهز!

---

## الأمان وضمان الجودة داخل `.pbix`

- **Backup تلقائي قبل أي تعديل**: بيحفظ نسخة `<name>.backup_YYYYMMDD_HHMMSS.pbix` جنب الملف الأصلي.
- **حماية الـ `DataModel`**: بيحافظ على الـ `DataModel` و `DataMashup` و `Metadata` و `Connections` بايت-ببايت بدون أي لمس.
- **Native Core Visuals فقط**: بيستخدم فقط الـ Visuals الأساسية المضمونة في Power BI (`card`, `multiRowCard`, `clusteredColumnChart`, `clusteredBarChart`, `stackedColumnChart`, `stackedBarChart`, `lineChart`, `areaChart`, `lineClusteredColumnComboChart`, `donutChart`, `pieChart`, `treemap`, `tableEx`, `pivotTable`, `slicer`, `textbox`, `shape`).
- **فحص التداخل (Zero Overlap Check)** + **فحص الـ DAX** + **فحص ربط الأعمدة (Binding Validation)** قبل الموافقة وقبل التنفيذ.
- **دعم PBIR و Legacy Layout تلقائياً**: بيكتشف فورمات ملف الـ `.pbix` الداخلي ويكتب بنفس الفورمات بالظبط.

---

## تشغيل الاختبارات (Development / CI)

```bash
python -m venv .venv
source .venv/bin/activate   # أو .venv\Scripts\activate على Windows
pip install -e ".[dev]"
pytest -v
```
