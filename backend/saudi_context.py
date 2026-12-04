"""Saudi context shared by every LLM prompt: how the broadcaster should sound, and how its audience talks.

- writing_voice(tone): a Saudi media voice for post suggestions. "تفاعلي" uses the light,
  widely understood Saudi white dialect (لهجة بيضاء); "رسمي"/"إخباري" stay in Saudi
  broadcast Modern Standard Arabic. Never Egyptian/Levantine expressions.
- local_moment(now): Riyadh date (Gregorian and Hijri), the Saudi weekend (Fri-Sat), Friday
  prayer, the season we are in (Ramadan, Eid, Hajj) and any national or religious occasion close
  enough to be relevant, each with how to mention it - so suggestions fit the calendar.
- AUDIENCE_GUIDE: Saudi dialect cues for reading audience comments (praise, criticism,
  requests, sarcasm, club banter, patriotic prayers, regional dialects, intensifiers, bullying,
  spam) and the hard cases between them, so classification doesn't misread them. Adapted from
  the saudi-culture skill (github.com/ShahadBusaleh/Saudi-Culture, references/audience-*.md).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from math import ceil

RIYADH = timezone(timedelta(hours=3))
DAYS_AR = ["الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"]
MONTHS_AR = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"]
HIJRI_MONTHS_AR = ["محرم", "صفر", "ربيع الأول", "ربيع الآخر", "جمادى الأولى", "جمادى الآخرة",
                   "رجب", "شعبان", "رمضان", "شوال", "ذو القعدة", "ذو الحجة"]
# Fixed-date (Gregorian) national occasions, with how the broadcaster's content usually marks them.
OCCASIONS = [
    ((2, 22), "يوم التأسيس", "ذكرى تأسيس الدولة السعودية الأولى عام 1727م؛ يُحتفى بالتاريخ والموروث والأزياء التراثية."),
    ((3, 11), "يوم العلم", "اعتزاز بالعلم ورمزيته؛ العلم يحمل الشهادة فلا يُستخدم في سياق يمتهنه ولا يُنكّس."),
    ((9, 23), "اليوم الوطني السعودي", "فخر وطني وإنجازات المملكة؛ تهنئة لائقة بالوطن والقيادة والشعب دون مبالغة."),
]
# Hijri occasions as (month, day). Their Gregorian dates come from the arithmetic Hijri calendar,
# which can differ from Umm al-Qura and the official moon sighting by a day - so they are always
# presented as approximate.
HIJRI_OCCASIONS = [
    ((1, 1), "رأس السنة الهجرية", "تهنئة هادئة بالعام الهجري الجديد."),
    ((9, 1), "شهر رمضان", "«مبارك عليكم الشهر»، «رمضان كريم»؛ محتوى روحاني وعائلي ومسلسلات وبرامج رمضان."),
    ((10, 1), "عيد الفطر", "«عيدكم مبارك»، «كل عام وأنتم بخير»، «عساكم من عواده»."),
    ((12, 9), "يوم عرفة", "يوم عبادة ودعاء؛ محتوى الحج ونقل المشاعر المقدسة بنبرة خاشعة دون مزاح."),
    ((12, 10), "عيد الأضحى", "«عيدكم مبارك»، «كل عام وأنتم بخير»، وتهنئة الحجاج بسلامة الحج."),
]
OCCASION_WINDOW_DAYS = 21

# Who the voice belongs to is filled in per tenant (_voice_base): the broadcaster, or another tenant's own account.
_VOICE_RULES = (
    "استخدم المفردات المتداولة في السعودية، وتجنّب تماماً التعابير المصرية والشامية (مثل: إزيكم، دلوقتي، عايز، هلأ، شو، بدي، منيح). "
    "احترم الثوابت الدينية والوطنية، واجعل الإشارة للوطن والقيادة بصيغة لائقة ومن دون مبالغة. "
    "الأرقام بالأرقام العربية المعتادة (1، 2، 3)، وإن ذُكر وقت فبتوقيت الرياض. "
    # No literal tags or initiative names here: models paste examples into every post (a fatwa got
    # national-day and Riyadh-season tags).
    "الوسوم (الهاشتاقات) اختيارية: وسم أو اثنان على الأكثر، بالعربية وبشرطة سفلية بين الكلمات، وكل وسم عن موضوع المنشور نفسه "
    "(اسم البرنامج أو الحدث أو الجهة المذكورة فيه). لا تضف وسوماً عامة أو وطنية أو موسمية أو وسوم مبادرات لمنشور لا يتناولها، "
    "وانسخ الوسم الموجود في النص الأصلي كما هو دون تعديل إملائه. "
    "إن ذكر المنشور جهة أو حدثاً فاستخدم اسمه السعودي المعتمد، ولا تُقحم مبادرات أو مواسم أو مناسبات لم يذكرها. "
    "لا تخترع ولا تضف معلومة غير موجودة في النص الأصلي أو المصادر المعطاة: لا وقت ولا تاريخ ولا قناة أو منصة بث "
    "ولا «بث مباشر» ولا اسم ضيف أو مقدم أو جهة ولا رقماً ولا تصريحاً. "
    "لا تنسب قولاً أو رأياً أو نصيحة إلى شخص أو جهة إلا إن ورد عنه في المصادر نفسها، ولا تخترع اسم برنامج أو حلقة أو حملة: "
    "إن لم يُذكر الاسم فصِف المحتوى دون تسمية. "
    "الفتاوى والأحكام الشرعية تُنسب إلى أهل العلم (فضيلة الشيخ، العلماء) لا إلى «خبراء». "
    "لا تقدّم نصيحة طبية، ولا تربط خبراً صحياً بعلاج أو وقاية أو فحص لم يذكره المصدر. "
    "لا تتناول قضايا سياسية أو دينية خلافية، ولا تسخر من منطقة أو قبيلة أو جنسية. "
)
_VOICE_BY_TONE = {
    "تفاعلي": (
        "النبرة تفاعلية: لهجة سعودية بيضاء خفيفة يفهمها الجميع، مثل: «وش رأيكم؟»، «لا يفوتكم»، «تابعونا»، «شاركونا»، «كفو»، «يا هلا». "
        "سؤال أو دعوة للتفاعل في النهاية، وإيموجي واحد أو اثنان على الأكثر عند الحاجة."
    ),
    "رسمي": "النبرة رسمية: فصحى إعلامية سعودية رصينة كما في البيانات الرسمية، دون لهجة عامية ولا إيموجي.",
    "إخباري": "النبرة إخبارية: فصحى مختصرة ومباشرة بأسلوب نشرات الأخبار، تبدأ بالمعلومة الأهم، دون عامية ولا مبالغة.",
}
_VOICE_DEFAULT = "استخدم فصحى إعلامية سعودية سهلة، مع لمسة سعودية خفيفة عند المناسب."


def _voice_base() -> str:
    from backend import accounts

    owner = accounts.owner_ar()
    who = f"بصوت إعلامي سعودي يناسب {owner}" if owner == accounts.OWNER_NAME_AR else f"بصوت سعودي يناسب حساب {owner}"
    return f"اكتب {who}: قريب من الجمهور السعودي، محترم، وواثق. " + _VOICE_RULES


def writing_voice(tone: str | None = None) -> str:
    """The writing voice for the current tenant's posts, in the requested tone."""
    tone = (tone or "").strip()
    if tone and tone not in _VOICE_BY_TONE:
        # A custom one-word tone typed by the user (OptimizerView "أخرى").
        word = tone.split()[0][:20]
        return _voice_base() + f"النبرة المطلوبة: «{word}» - اكتب بهذه النبرة. " + _VOICE_DEFAULT
    return _voice_base() + _VOICE_BY_TONE.get(tone, _VOICE_DEFAULT)


def _hijri_to_ordinal(year: int, month: int, day: int) -> int:
    return day + ceil(29.5 * (month - 1)) + (year - 1) * 354 + (3 + 11 * year) // 30 + 227014


def to_hijri(d: date) -> tuple[int, int, int]:
    """(year, month, day) in the arithmetic Hijri calendar - within a day of Umm al-Qura."""
    o = d.toordinal()
    year = (30 * (o - 227014) + 10646) // 10631
    month = min(12, ceil((o - 29 - _hijri_to_ordinal(year, 1, 1)) / 29.5) + 1)
    return year, month, o - _hijri_to_ordinal(year, month, 1) + 1


def from_hijri(year: int, month: int, day: int) -> date:
    return date.fromordinal(_hijri_to_ordinal(year, month, day))


def upcoming_occasions(today: date, window_days: int = OCCASION_WINDOW_DAYS) -> list[tuple[str, int]]:
    """(name, days until it) for national and Hijri occasions within the window (0 = today)."""
    return [(name, delta) for name, delta, _, _ in _upcoming(today, window_days)]


def _upcoming(today: date, window_days: int) -> list[tuple[str, int, str, bool]]:
    """(name, days until it, how to mark it, approximate date?) within the window, soonest first."""
    out = []
    for (month, day), name, note in OCCASIONS:
        for year in (today.year, today.year + 1):
            delta = (date(year, month, day) - today).days
            if 0 <= delta <= window_days:
                out.append((name, delta, note, False))
                break
    hijri_year = to_hijri(today)[0]
    for (month, day), name, note in HIJRI_OCCASIONS:
        for year in (hijri_year, hijri_year + 1):
            delta = (from_hijri(year, month, day) - today).days
            if 0 <= delta <= window_days:
                out.append((name, delta, note, True))
                break
    return sorted(out, key=lambda x: x[1])


def current_season(today: date) -> str | None:
    """What the audience is living through right now, if it changes when and how they engage."""
    _, month, day = to_hijri(today)
    if month == 9:
        late = " نحن في العشر الأواخر: ذروة العبادة وليلة القدر." if day >= 21 else ""
        return (f"نحن في شهر رمضان (اليوم {day} تقريباً).{late} يرتفع تفاعل الجمهور بعد الإفطار وبعد التراويح وحتى السحور، "
                "ويقل وقت الصيام نهاراً. نبرة رمضانية دافئة ومحترمة، وتجنّب ما لا يناسب الشهر.")
    if month == 10 and day <= 3:
        return "أيام عيد الفطر: نبرة احتفالية عائلية وتهاني العيد («عيدكم مبارك»، «عساكم من عواده»)."
    if month == 12 and 8 <= day <= 13:
        eid = " وأيام عيد الأضحى والتشريق" if day >= 10 else ""
        return (f"موسم الحج{eid}: المحتوى عن الحجاج والمشاعر المقدسة وخدمات الحج يتصدّر، والنبرة خاشعة ولائقة. "
                "تهاني العيد مناسبة («عيدكم مبارك»، «حج مبرور»).")
    return None


def _in_days(n: int) -> str:
    if n <= 2:
        return ("اليوم", "غداً", "بعد يومين")[n]
    return f"بعد {n} أيام" if n <= 10 else f"بعد {n} يوماً"


def local_moment(now: datetime | None = None) -> str:
    now = (now or datetime.now(timezone.utc)).astimezone(RIYADH)
    today = now.date()
    day = DAYS_AR[today.weekday()]
    weekend = today.weekday() in (4, 5)  # Friday, Saturday
    h_year, h_month, h_day = to_hijri(today)
    parts = [f"اليوم {day} {today.day} {MONTHS_AR[today.month - 1]} {today.year}م "
             f"(نحو {h_day} {HIJRI_MONTHS_AR[h_month - 1]} {h_year}هـ) بتوقيت الرياض"
             + (" (عطلة نهاية الأسبوع في السعودية)." if weekend else ".")]
    if today.weekday() == 4:
        parts.append("يوم الجمعة: تجنّب النشر وقت صلاة الجمعة (قرابة 11:30 ص - 1:00 م)، وتحية «جمعة مباركة» مناسبة صباحاً.")
    season = current_season(today)
    if season:
        parts.append(season)
    for name, delta, note, approx in _upcoming(today, OCCASION_WINDOW_DAYS):
        when = _in_days(delta)
        if approx:
            when += " تقريباً (حسب إعلان الرؤية الرسمي)"
        parts.append(f"{name} {when}: {note} اربط به المحتوى فقط إن كان الموضوع مناسباً.")
    return " ".join(parts)


AUDIENCE_GUIDE = (
    "إرشادات لفهم تعليقات الجمهور السعودي (لهجة سعودية وخليجية):\n"
    "- إشادة: «كفو»، «يعطيكم العافية»، «الله يعطيكم العافية»، «ما شاء الله»، «جزاكم الله خير»، «ما قصرتوا»، «مبدعين»، "
    "«ابدعتوا»، «فخر»، «تستاهلون»، «يهبل»، «خرافي»، «أسطوري»، «قوية»، «👏🔥❤️» عند مدح القناة أو البرنامج أو المذيع.\n"
    "- انتقاد: «ما له لزوم»، «وش ذا»، «خربتوا»، «مستوى ضعيف»، «تحيز»، «فشلتونا»، «فشلة»، «ليش ما تنقلون»، «ملل»، «بايخ»، "
    "«خايس»، «ما فيه جديد»، «تكرار»، «نصابين». وتعليقات «ههه» أو «طقطقة» المصحوبة بلوم للقناة = سخرية أي انتقاد، "
    "وكذلك كلمات المدح مع لوم أو 😂 («عاد ابدعتوا 😂»).\n"
    "- طلب: «يا ليت»، «ياليت»، «نبي»، «نبغى»، «ودنا»، «عسى»، «تكفون»، «حطوا لنا»، «رجعوا البرنامج».\n"
    "- سؤال: «متى بيعرض؟»، «متى تنزل الحلقة؟»، «وين أقدر أشوف؟»، «وش اسم...؟»، «كم السعر؟»، «فيه توصيل لـ...؟».\n"
    "- حالات صعبة:\n"
    "  · سؤال هو في الحقيقة شكوى («متى يوصل طلبي؟ لي أسبوعين») = انتقاد لا سؤال.\n"
    "  · طلب هو في الحقيقة شكوى («رجعوا التصميم القديم، الجديد خايس») = انتقاد؛ «ياليت تضيفون...» = طلب.\n"
    "  · مدح منافس على حسابنا («فلان أحسن منكم بمراحل») = انتقاد.\n"
    "  · تعليق مختلط («حلو بس غالي»): انتقاد إذا كانت الشكوى هي الأساس، وإلا إشادة.\n"
    "  · العبارات الدينية ليست إيجابية أو سلبية تلقائياً: «ما شاء الله» و«جزاكم الله خير» غالباً إشادة، "
    "و«الله المستعان» بعد شكوى = انتقاد (تذمّر).\n"
    "  · «الله يهديكم» موجّهة للقناة = عتاب خفيف أي انتقاد، و«حسبي الله عليكم» موجّهة للقناة = انتقاد شديد، "
    "وكلتاهما إن كانت لطرف في الخبر = reaction.\n"
    "- تفاعل مع الحدث وليس مع القناة: الأدعية الوطنية مثل «الله يحفظ بلادنا»، «حفظ الله المملكة وقيادتها»، «🇸🇦💚»، "
    "والمناكفات بين جماهير الأندية (هلالي، نصراوي، اتحادي، أهلاوي) والآراء في الحكام واللاعبين، "
    "والتعليق على أطراف الخبر. هذه مشاعر وطنية أو رياضية وليست مدحاً أو انتقاداً للشبكة.\n"
    "- تنمر وإساءة (منفصلة عن الانتقاد): شتائم وألفاظ نابية، تشبيه بحيوانات، «يا فاشل» و«يا غبي» وما شابهها، "
    "السخرية من الشكل أو الوزن أو اللون أو الصوت أو اللهجة أو المنطقة أو القبيلة أو الجنسية، الطعن في العائلة أو العِرض، "
    "التهديد، والدعاء بالشر على شخص بعينه. انتقاد العمل ولو بقسوة («برنامجكم خايس») = انتقاد، "
    "أما الهجوم على الشخص نفسه = تنمر وإساءة. إن جمع التعليق نقداً وإساءة شخصية فهو إساءة.\n"
    "- مفردات اللهجات السعودية: «مرة» و«حيل» = جداً (مثل «مرة حلو» = مدح؛ و«مرة» قد تعني أيضاً «مرة واحدة»)، "
    "«مو» و«ما هو» و«مب» = ليس، «زين» = جيد (وقد تعني «طيب» محايدة كرد)، «إيش» و«وش» = ماذا، «أبغى» و«أبي» = أريد، "
    "«الحين» و«دحين» = الآن، «ودّي» = أتمنى (طلب لا شكوى)، «تكفى» = رجاء، «أبشر» = قبول، «طال عمرك» = احترام، "
    "«سم» = تلبية مهذبة، «عاد» للتوكيد (ومع «ابدعتوا» أو 😂 ولوم = سخرية)، «خلاص» قد تعني نفاد الصبر. "
    "نجدية وحجازية وجنوبية وشرقية وشمالية كلها لهجات سعودية؛ وكلمات حجازية مثل «ليه»، «كويس»، «كتير»، «كدا» سعودية وليست دليلاً على غير ذلك. "
    "إن لم تعرف معنى كلمة فلا تخمّن.\n"
    "- الإيموجي: «😂🤣» مع لوم للقناة أو مع «وش ذا» = سخرية وانتقاد، ومع موقف طريف في المحتوى = تفاعل إيجابي؛ "
    "«😒🙄👎» = استياء، «🤍💚🇸🇦» = محبة أو فخر وطني، «🐐» = الأفضل (مدح).\n"
    "- الإنجليزية والعربيزي شائعة عند الشباب: «W» و«GOAT» و«🐐» = مدح، «L» و«cringe» و«mid» = انتقاد؛ "
    "والعربيزي مثل «7lw» (حلو) و«ya3ni» (يعني) يُقرأ كعربي.\n"
    "- إعلانات وروابط ودعوات للتواصل («للتواصل واتساب»، «متابعة متبادلة»، أرقام جوال، تسويق) = spam.\n"
    "- لا تستنتج منطقة الكاتب أو قبيلته أو مذهبه أو جنسيته أو جنسه من لهجته أو اسمه، ولا تصنّف تعليقاً بناءً على ذلك.\n"
    "- «صدى الإخبارية»، «صدى الرياضية»، «صدى الأولى»، «صدى المنوعات»، «صدى الذكريات»، «صدى القرآن» أسماء قنوات الشبكة؛ ذِكرها مع مدح أو نقد يعني أن الكلام موجّه للشبكة.\n"
)


def audience_guide() -> str:
    """AUDIENCE_GUIDE for the current tenant: the broadcaster's names its channels; another tenant's speaks of its account."""
    from backend import tenancy
    from backend.channel_registry import DEMO_TENANT_ID

    if tenancy.current() == DEMO_TENANT_ID:
        return AUDIENCE_GUIDE
    lines = [line for line in AUDIENCE_GUIDE.split("\n") if "أسماء قنوات الشبكة" not in line]
    return "\n".join(lines).replace("للشبكة", "لصاحب الحساب").replace("القناة", "الحساب")
