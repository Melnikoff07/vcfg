<!-- Banner: uncomment when docs/img/banner.png is added (see docs/img/README.md).
<p align="center"><img src="../img/banner.png" alt="VCFG" width="800"></p>
-->

<h1 align="center">VCFG</h1>

<p align="center" dir="rtl"><b>توليد الإطارات لألعاب PS4: من &lrm;30 fps إلى 60، كإضافة لـ GoldHEN.</b></p>

<div align="center">

[English](../../README.md) ·
[简体中文](README.zh-CN.md) ·
[हिन्दी](README.hi.md) ·
[Español](README.es.md) ·
**العربية** ·
[Français](README.fr.md) ·
[বাংলা](README.bn.md) ·
[Português (Brasil)](README.pt-BR.md) ·
[Русский](../../README_RU.md) ·
[Bahasa Indonesia](README.id.md)

</div>

<div align="center">

[![أحدث إصدار](https://img.shields.io/github/v/release/Melnikoff07/vcfg)](https://github.com/Melnikoff07/vcfg/releases/latest)
[![الرخصة: MIT](https://img.shields.io/github/license/Melnikoff07/vcfg)](../../LICENSE)
[![Discord](https://img.shields.io/badge/Discord-join-5865F2?logo=discord&logoColor=white)](https://discord.gg/ARjeXpZAk)
[![Beta](https://img.shields.io/badge/beta-on%20Discord-orange?logo=discord&logoColor=white)](https://discord.gg/ARjeXpZAk)
[![التنزيلات](https://img.shields.io/github/downloads/Melnikoff07/vcfg/total)](https://github.com/Melnikoff07/vcfg/releases)

</div>

<!-- Sponsor buttons: uncomment when GitHub Sponsors and Buy Me a Coffee are set up; replace <handle>.
<p align="center">
  <a href="https://github.com/sponsors/Melnikoff07"><img src="https://img.shields.io/badge/Sponsor-GitHub-ea4aaa?logo=githubsponsors&logoColor=white" alt="Sponsor on GitHub"></a>
  <a href="https://buymeacoffee.com/<handle>"><img src="https://img.shields.io/badge/Buy%20me%20a%20coffee-FFDD00?logo=buymeacoffee&logoColor=black" alt="Buy me a coffee"></a>
</p>
-->

> [!WARNING]
> إضافة VCFG مجانية. لا يوجد موقع رسمي ولا نسخة مدفوعة. لا تدفع لأي شخص مقابلها.
> إضافة VCFG تجريبية. استخدمها على مسؤوليتك. ننصح باللعب دون اتصال وفي الطور الفردي.

<div dir="rtl">

<!-- FG off / FG on grid: uncomment when docs/img/compare-1..4.jpg are added (see docs/img/README.md).
<table align="center">
  <tr>
    <td align="center"><img src="../img/compare-1.jpg" width="400" alt="FG متوقف وFG يعمل، مثال 1"><br><sub>CUSAxxxxx — FG متوقف / FG يعمل</sub></td>
    <td align="center"><img src="../img/compare-2.jpg" width="400" alt="FG متوقف وFG يعمل، مثال 2"><br><sub>CUSAxxxxx — FG متوقف / FG يعمل</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="../img/compare-3.jpg" width="400" alt="FG متوقف وFG يعمل، مثال 3"><br><sub>CUSAxxxxx — FG متوقف / FG يعمل</sub></td>
    <td align="center"><img src="../img/compare-4.jpg" width="400" alt="FG متوقف وFG يعمل، مثال 4"><br><sub>CUSAxxxxx — FG متوقف / FG يعمل</sub></td>
  </tr>
</table>
-->

هذه ترجمة. النسخة المرجعية هي [ملف README بالإنجليزية](../../README.md). نرحب بالتصحيحات.

**الإصدار الحالي: [v2.37](https://github.com/Melnikoff07/vcfg/releases/tag/v2.37).** لمعرفة طريقة التثبيت والتحديث، اقرأ ملاحظات الإصدار الذي ستثبّته.

## ماذا يفعل VCFG

يضيف VCFG إطارات مولَّدة إلى ألعاب PS4. اللعبة التي تعمل بمعدل &lrm;30 fps تُعرض بتردد &lrm;60 Hz.

هو إضافة (plugin) لـ GoldHEN ومعها تطبيق. يثبّت التطبيق الإضافة ويضبطها لكل لعبة.
يمكنك تشغيل توليد الإطارات (FG) أو إيقافه لكل لعبة على حدة.

ما زال VCFG تجريبيًا. بعض الألعاب تعمل جيدًا، وبعضها تظهر فيه تشوهات في الصورة، وبعضها ينهار.

## المتطلبات

- جهاز PS4: Base (Phat) أو Slim أو Pro.
- تشغيل GoldHEN على الجهاز مع تفعيل الإضافات (&lrm;**GoldHEN → Settings → Plugins**).
- وسيلة لتثبيت ملف PKG: أداة GoldHEN Package Installer.

## التثبيت

1. نزّل `VCFG_vX.pkg` من صفحة [Releases](https://github.com/Melnikoff07/vcfg/releases). ثبّته باستخدام GoldHEN Package Installer، مثلًا من &lrm;`/data/pkg`.
2. فعّل &lrm;**GoldHEN → Settings → Plugins**.
3. شغّل **VCFG** من الشاشة الرئيسية. عند التشغيل يقوم التطبيق بما يلي:
   - ينسخ الإضافات إلى &lrm;`/data/GoldHEN/plugins/`&lrm;؛
   - يحفظ نسخة احتياطية من `plugins.ini`؛
   - يضيف الألعاب المدعومة إلى `plugins.ini`. إضافاتك الأخرى تبقى كما هي.
4. اختر لعبة في التطبيق:
   - زر الإكس يشغّل FG أو يوقفه؛
   - زر المثلث يفتح إعدادات اللعبة؛
   - زر المربع يشغّل اللعبة.
5. شغّل اللعبة وانتظر نحو 20 ثانية. ثم اضغط مطولًا على &lrm;**L3+R3 لمدة 3 ثوانٍ** لفتح القائمة داخل اللعبة.

الألعاب التي تحمل علامة **EXPERIMENTAL** تبقى متوقفة حتى تشغّلها بنفسك.

يمكنك تغيير أزرار القائمة من التطبيق: تبويب &lrm;**03 OVERLAY**، ثم **Menu hotkey**. يسري التغيير عند تشغيل اللعبة في المرة التالية.

لإزالة VCFG، راجع [إيقاف VCFG أو إزالته](#إيقاف-vcfg-أو-إزالته).

### ما الذي تعرضه القائمة

- الخيارات التي لا يمكن أن تعمل مع إعداداتك الأخرى تكون مخفية، في القائمة وفي التطبيق. مثلًا، يحتاج **Below 30 FPS** إلى Quality أو Sharp.
- بعض الخيارات تعرض ما تفعله الآن: **ACTIVE** أو **READY** أو **INERT** أو **LIMITED**. ويظهر سبب حالة السطر المحدد في أعلى القائمة.
- يُكتب في `probe.log` سطر `options effective:`&lrm; عند البدء، ومع كل تغيير، وعندما تتغير حالة ما.

## الجديد في v2.37

- **محركان.** المحرك الجديد موجود إلى جانب CLASSIC، وهو محرك الإصدار 2.36. يحدد `FG PATH` في التطبيق الخيار AUTO أو NEW أو CLASSIC لكل لعبة.
- **خيار Force FG** يُبقي التوليد عاملًا في الألعاب التي تعمل أصلًا بمعدل &lrm;60 FPS: تعمل اللعبة بمعدل 30 ويرفعها FG إلى 60.
- **التعافي بعد الانهيار بسبب نفاد الذاكرة.** يستخدم التشغيل التالي وضع ذاكرة أخف.
- **تحديث الإضافات من التطبيق.** لا تُثبَّت إلا بعد موافقتك. ويمكنك استعادة الإصدار السابق.

للتحديث، ثبّت **VCFG_v2.37.pkg** من [صفحة الإصدار](https://github.com/Melnikoff07/vcfg/releases/tag/v2.37)، وشغّل VCFG من الشاشة الرئيسية، ثم أغلق اللعبة تمامًا وشغّلها من جديد.
أبقِ إضافة VCFG واحدة فقط مفعّلة.

يبقى FG متوقفًا في **CUSA10237** و**CUSA19035**. هما غير مدعومتين حاليًا.

القائمة الكاملة للتغييرات والقيود موجودة في ملاحظات الإصدار. الإصدارات الأقدم: [CHANGELOG.md](../../CHANGELOG.md) (بالإنجليزية).

## هل تعمل لعبتي؟

راجع [جدول التوافق](../COMPATIBILITY_PLAYERS.md) (بالإنجليزية). يعرض حالة كل لعبة مجرَّبة ومعدل FPS فيها.
تجد التفاصيل والمشكلات المعروفة في [تقرير التوافق الكامل](../COMPATIBILITY.md) (بالإنجليزية).

تعتمد النتيجة على CUSA ID وتحديث اللعبة وطراز الجهاز ووضع الإخراج.

لعبتك ليست في القائمة؟ جرّبها وأخبرنا في Discord أو عبر [نموذج تقرير اللعبة](https://github.com/Melnikoff07/vcfg/issues/new?template=game_report.yml).

## جرّب النسخة التجريبية (beta)

تُنشر النسخ التجريبية أولًا في [Discord](https://discord.gg/ARjeXpZAk). انضم للحصول على النسخ المبكرة والتحدث مع المختبرين.

شارك نتيجتك عبر [نموذج تقرير اللعبة](https://github.com/Melnikoff07/vcfg/issues/new?template=game_report.yml):
اسم اللعبة أو CUSA ID، والجهاز، ومعدل FPS قبل وبعد، وأي مشكلات.

## المساعدة والمجتمع

اطرح أسئلتك وشارك نتائج تجاربك في [Discord](https://discord.gg/ARjeXpZAk).

## الإبلاغ عن خطأ

1. في التطبيق، افتح تبويب &lrm;**04 PLUGIN** واضغط المثلث (**DEBUG LOG**) لتشغيل سجل التصحيح.
2. شغّل اللعبة واجعل المشكلة تحدث مرة أخرى.
3. ارجع إلى التطبيق واضغط الدائرة (**REPORT**) لحفظ تقرير. إذا عرض التطبيق معرّف التقرير (`ID: #...`&lrm;)، فدوّنه. ودوّن أيضًا **VCFG ID** الظاهر في أعلى التطبيق.
4. افتح [نموذج الإبلاغ عن خطأ](https://github.com/Melnikoff07/vcfg/issues/new?template=bug.yml) وأرفق `vcfg_report.txt`. ستجده على ذاكرة USB، أو في &lrm;`/data/vcfg_report.txt` عبر FTP. وإن أمكن، أرفق أيضًا &lrm;`/data/bb_probe/probe.log`.

</div>

> [!IMPORTANT]
> لا تنشر PSN ID أو أسماء الحسابات أو عناوين IP في الـ issues.

<div dir="rtl">

محتويات التقرير:

- إصدار التطبيق وإصدار نظام الجهاز (firmware) وإصدارات الألعاب؛
- ملف `plugins.ini` وإعداداتك وقائمة ملفات الإضافة؛
- ملخص تلقائي لكل لعبة؛
- سجلات الإضافة لآخر مرتين شُغّلت فيهما الألعاب.

يوجد «صندوق أسود» صغير يعمل دائمًا. يحفظ أول 80 سطرًا وآخر 80 سطرًا من سجل كل تشغيل للعبة في &lrm;`/data/bb_probe/trace-<TITLE>.txt`.
لذلك يُظهر التقرير أين توقف تشغيل اللعبة حتى لو كان سجل التصحيح متوقفًا.

## الأسئلة الشائعة وحل المشكلات

### اللعبة تنهار عند التشغيل

أوقف VCFG لهذه اللعبة: حدد اللعبة في التطبيق واضغط زر الإكس لإيقاف FG. ثم شغّل اللعبة من جديد.

إذا استمر الانهيار مع إيقاف FG، فقد يكون السبب إضافة أخرى أو باتش. أبقِ إضافة VCFG واحدة فقط مفعّلة.

أبقِ VCFG متوقفًا في **CUSA10237** و**CUSA19035**. هما غير مدعومتين حاليًا.

### القائمة داخل اللعبة لا تفتح

انتظر نحو 20 ثانية بعد تشغيل اللعبة. ثم اضغط مطولًا على &lrm;**L3+R3 لمدة 3 ثوانٍ**.

إذا غيّرت **Menu hotkey** في التطبيق (تبويب &lrm;**03 OVERLAY**)، فاستخدم الأزرار التي اخترتها. يسري التغيير عند تشغيل اللعبة في المرة التالية.

### التطبيق يعرض «NEEDS UPDATE»

الإضافة الموجودة على الجهاز أقدم من التطبيق. يثبّت التطبيق الإضافة ويحدّثها عند تشغيله.

لتكرار ذلك، اضغط زر الإكس (**INSTALL**) في &lrm;**04 PLUGIN**. ثم أغلق اللعبة تمامًا وشغّلها من جديد.

### أين توجد السجلات؟

- التقرير: &lrm;`/data/vcfg_report.txt`، أو ذاكرة USB.
- سجل الإضافة: &lrm;`/data/bb_probe/probe.log`.
- الصندوق الأسود: &lrm;`/data/bb_probe/trace-<TITLE>.txt`.

تبقى هذه السجلات على الجهاز عندما توقف VCFG أو تمسحه من التطبيق.

### هل ستعمل لعبة &lrm;30 fps بمعدل 60 ثابت؟

يضاعف VCFG معدل إطارات اللعبة. تحصل على 60 ثابتة فقط إذا حافظت اللعبة على 30 ثابتة.
إذا هبطت اللعبة إلى 25، فسترى نحو 50. لا يضيف VCFG عددًا متغيرًا من الإطارات للوصول إلى 60.

### هل يعمل مع باتشات &lrm;60 fps؟

ليس افتراضيًا: عندما تعمل اللعبة أصلًا بمعدل &lrm;60 fps، لا يولّد VCFG إطارات في العادة.
لاستخدام FG رغم ذلك، فعّل **Force FG** من القائمة داخل اللعبة. عندها تُضبط اللعبة على &lrm;30 fps ويولّد FG الإطارات للوصول إلى 60 كحد أقصى. وقد توقف فحوص الأمان FG مع ذلك.

### أريد عدّاد FPS فقط

لا يوجد بعد وضع لعدّاد FPS وحده. وهو ضمن خططنا.

عندما توقف FG للعبة في التطبيق، لا يُحمَّل VCFG في تلك اللعبة، ولذلك لا تظهر الطبقة المعروضة فوق اللعبة (overlay) أيضًا.
في اللعبة التي تعمل مع VCFG، يمكنك إيقاف FG من القائمة داخل اللعبة (&lrm;**L3+R3**) وإبقاء الـ overlay ظاهرًا.

إذا أردت عدّاد FPS بسيطًا دون توليد إطارات، فاستخدم العدّاد الموجود في GoldHEN 2.3 أو أحدث: &lrm;**Settings → ★ GoldHEN ★ → Game Overlay**. يعمل دون VCFG.

### أرى تلطخًا حول الأجسام السريعة

ظهور بعض التلطخ عند حواف الحركة السريعة من القيود المعروفة للإطارات المولَّدة.

جرّب وضعًا آخر: Quality أو Fast أو Sharp. إذا بقيت الصورة سيئة، فأرسل [تقريرًا](#الإبلاغ-عن-خطأ) ومقطع فيديو قصيرًا.

### الـ overlay يقول إن FG يعمل، لكن اللعبة لا تبدو أكثر سلاسة

في بعض الألعاب يتوقف توليد الإطارات بعد مشهد سينمائي أو شاشة تحميل، مثلًا عندما ترسل اللعبة في كل إطار عملًا أكثر مما يستطيع VCFG معالجته.

أرسل ملف `probe.log` من تلك الجلسة. يخبرنا السجل لماذا توقف FG.

### التطبيق يُبقي VCFG متوقفًا في لعبتي

تستهلك بعض الألعاب ذاكرة العرض كلها قبل تحميل VCFG. عندها لا يمكن أن يبدأ توليد الإطارات، ويُبقي التطبيق VCFG متوقفًا لحماية اللعبة.

في [جدول التوافق](../COMPATIBILITY_PLAYERS.md) (بالإنجليزية)، تحمل هذه الألعاب الملاحظة «FG off (low memory)».

## إيقاف VCFG أو إزالته

في التطبيق، افتح تبويب &lrm;**04 PLUGIN**. اضغط المربع (**TURN OFF**)، أو اضغط R2 مرتين (**WIPE ALL**).

كلا الزرين يحذف:

- ملفات إضافة VCFG؛
- إدخالات VCFG في `plugins.ini` والنسخ الاحتياطية من هذا الملف؛
- إعدادات VCFG وبيانات التكييف وملفات التعريف (profiles).

كلا الزرين يُبقي السجلات في &lrm;`/data/bb_probe/`&lrm; وإضافاتك الأخرى.

هل تحتاج إلى تقرير لمشاركته؟ احفظه قبل التنظيف.

بعد إيقاف VCFG أو تشغيله، أغلق اللعبة تمامًا وشغّلها من جديد. يعرض التطبيق شريطًا أحمر **VCFG IS TURNED OFF** حتى تضغط زر الإكس (**INSTALL**) في &lrm;**04 PLUGIN**.

## للمطورين

هذه المستندات متوفرة بالإنجليزية فقط.

- [دليل المطورين](../DEVELOPMENT.md): كيف يعمل VCFG، وبنية الشيفرة المصدرية، والبناء والتثبيت والاختبار.
- [كيفية المساهمة](../CONTRIBUTING.md) و[خارطة الطريق](../ROADMAP.md).
- [سياسة الأمان](../../SECURITY.md): كيفية الإبلاغ عن مشكلة أمنية.

## إخلاء المسؤولية

مشروع VCFG مشروع هواية مستقل. لا يتبع Sony Interactive Entertainment ولا أي ناشر ألعاب، ولا يحظى بتأييدهم أو رعايتهم.

اسم "PS4" علامة تجارية لمالكها. ويُستخدم هنا فقط لتوضيح العتاد الذي تعمل عليه الشيفرة.
جميع أسماء الألعاب والعلامات التجارية ملك لأصحابها. يُشار إلى الألعاب بمعرّفاتها (Title ID). ولا يتضمن المشروع أي شيفرة أو محتوى من الألعاب.

</div>
